# Step 4: Ingestion API and worker

**Goal:** every file of the corpus becomes chunks with embeddings and access rights in `vec.chunks`, idempotently, and adding content is one call (requirement 11).

**Check:** `python build-guide/check.py 4`: parser unit tests, the whole corpus ingested by the worker, a new file ingested with its ACL, an unchanged file skipped.

## How it works

- `parsers.py`: one parser per source, registered in `PARSERS`. Markdown sources split on headings; meetings keep decisions and action items together; Jira gets a header line repeated on every chunk; products split commercial fields into a finance-only chunk; reports split safety findings into a restricted chunk. A new source is one parser plus one row in `core.source_registry`.
- `pipeline.py`: hash the file; skip it if `content_sha256` is unchanged; otherwise embed the chunks (cached in Redis by content hash), delete the old chunks and insert the new ones with the chunk's own ACL, in one transaction under the tenant's RLS context.
- `main.py`: the API on 8400. `POST /admin/ingest/scan` queues files onto the Redis stream `ingest:jobs`; `/admin/ingest/file` queues one; `/admin/ingest/status` shows progress. Admin calls need `X-Admin-Token`.
- `worker.py`: consumes the stream in a consumer group, so you can run several workers. A bad file is counted and acknowledged, never retried forever. `--once` ingests the folder directly; `--watch` also queues changed files.

## Do it

```bash
pip install -r services/ingestion/requirements.txt
scripts/run_local.sh start ingestion ingestion-worker
curl -s -X POST localhost:8400/admin/ingest/scan -H 'X-Admin-Token: dev-admin' -H 'content-type: application/json' -d '{}'
curl -s localhost:8400/admin/ingest/status -H 'X-Admin-Token: dev-admin'
```

## Files

9 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 4 --write`.

| File | What it is |
|---|---|
| `services/ingestion/requirements.txt` | pyyaml>=6 |
| `services/ingestion/app/__init__.py` |  |
| `services/ingestion/app/main.py` | ingestion API (port 8400): enqueue scans and single files onto the ingest:jobs Redis stream (Stage 2). |
| `services/ingestion/app/parsers.py` | Parsers and chunkers per source (Stage 2 sections 3 and 5). Adding a source = add one parser here and |
| `services/ingestion/app/pipeline.py` | Idempotent ingestion of one file: parse -> skip if unchanged -> embed -> replace chunks (Stage 2 section 7). |
| `services/ingestion/app/worker.py` | ingestion-worker: consumes ingest:jobs with a consumer group, so you can run N replicas (Stage 2). |
| `tests/unit/svcload.py` | Unit tests: no services, database or Redis needed. Service modules are loaded by file path because every |
| `tests/unit/test_parsers.py` | Step 4: ingestion parsers and their ACL splits. |
| `tests/integration/test_s04_ingestion.py` | Step 4: ingestion API + worker. A new file becomes chunks; an unchanged file is skipped. |

#### `services/ingestion/requirements.txt`

````text
uvicorn[standard]>=0.30
pyyaml>=6
watchdog>=4
````

#### `services/ingestion/app/__init__.py`

````python

````

#### `services/ingestion/app/main.py`

````python
"""ingestion API (port 8400): enqueue scans and single files onto the ingest:jobs Redis stream (Stage 2)."""
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as aioredis
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from common.db import close_pool, init_pool
from common.settings import settings

from .pipeline import iter_files

STREAM = "ingest:jobs"


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    await init_pool(settings.database_url)
    yield
    await close_pool()
    await app.state.redis.aclose()

app = FastAPI(title="ingestion", lifespan=lifespan)


class ScanReq(BaseModel):
    tnt_id: str | None = None
    release_id: str | None = None
    source: str | None = None
    force: bool = False


def _admin(tok: str | None):
    if tok != settings.admin_token:
        raise HTTPException(401, "admin token required")


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.post("/admin/ingest/scan")
async def scan(req: ScanReq, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    root = Path(settings.corpus_root)
    n = 0
    for p in iter_files(root, req.tnt_id, req.release_id, req.source):
        await app.state.redis.xadd(STREAM, {"path": str(p), "force": int(req.force)})
        n += 1
    return {"queued": n}


class FileReq(BaseModel):
    path: str
    force: bool = False


@app.post("/admin/ingest/file")
async def one(req: FileReq, x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    p = Path(req.path)
    if not p.is_absolute():
        p = Path(settings.corpus_root) / p
    if not p.exists():
        raise HTTPException(404, "file not found")
    await app.state.redis.xadd(STREAM, {"path": str(p), "force": int(req.force)})
    return {"queued": 1}


@app.get("/admin/ingest/status")
async def status(x_admin_token: str | None = Header(None)):
    _admin(x_admin_token)
    r = app.state.redis
    info = {"length": await r.xlen(STREAM)}
    try:
        groups = await r.xinfo_groups(STREAM)
        info["groups"] = [{k: g[k] for k in ("name", "pending", "lag") if k in g} for g in groups]
    except Exception:
        info["groups"] = []
    info["done"] = int(await r.get("ingest:done") or 0)
    info["failed"] = int(await r.get("ingest:failed") or 0)
    return info
````

#### `services/ingestion/app/parsers.py`

````python
"""Parsers and chunkers per source (Stage 2 sections 3 and 5). Adding a source = add one parser here and
one row in core.source_registry (requirement 11).

Each parser returns a ParsedDoc: document fields plus a list of chunk dicts. A chunk may carry its own ACL
(products: pricing split into a finance-only chunk; reports: safety findings split into a restricted chunk).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from llmcore.rag.chunking import chunk_markdown, chunk_meeting, count_tokens, split_tokens

ACL_KEYS = ("acl_roles", "classification", "programs")
DEFAULT_ACL = {"acl_roles": ["engineering"], "classification": "internal", "programs": []}


@dataclass
class ParsedDoc:
    doc_id: str
    source: str
    title: str
    acl: dict
    created_at: dt.datetime | None = None
    updated_at: dt.datetime | None = None
    meta: dict = field(default_factory=dict)
    chunks: list[dict] = field(default_factory=list)      # {"text", "acl"?, "meta"?}


def _ts(v) -> dt.datetime | None:
    if not v:
        return None
    if isinstance(v, dt.datetime):
        return v if v.tzinfo else v.replace(tzinfo=dt.timezone.utc)
    try:
        d = dt.datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _acl(d: dict) -> dict:
    out = {k: d.get(k, DEFAULT_ACL[k]) for k in ACL_KEYS}
    out["acl_roles"] = list(out["acl_roles"] or ["engineering"])
    out["programs"] = list(out["programs"] or [])
    return out


def split_front_matter(text: str) -> tuple[dict, str]:
    if text.startswith("---\n"):
        _, fm, body = text.split("---\n", 2)
        return yaml.safe_load(fm) or {}, body
    return {}, text


def parse_markdown(path: Path, source: str) -> ParsedDoc:
    fm, body = split_front_matter(path.read_text(errors="ignore"))
    title = fm.get("title") or path.stem
    doc = ParsedDoc(fm.get("doc_id") or f"{source}-{path.stem}", source, title, _acl(fm),
                    _ts(fm.get("created_at")), _ts(fm.get("updated_at")),
                    {k: fm[k] for k in ("tags", "related_ids", "author") if k in fm})
    if source == "meetings":
        doc.chunks = [{"text": t} for t in chunk_meeting(title, body)]
    elif source == "reports":
        m = re.search(r"^## Safety findings\s*\n(.*?)(?=^##\s|\Z)", body, flags=re.M | re.S)
        if m:                                             # safety findings are restricted to safety/legal
            body = body.replace(m.group(0), "")
            doc.chunks.append({"text": f"{title} > Safety findings\n{m.group(1).strip()}",
                               "acl": {"acl_roles": ["safety", "legal"], "classification": "restricted",
                                       "programs": doc.acl["programs"]}})
        doc.chunks = [{"text": t} for t in chunk_markdown(title, body)] + doc.chunks
    else:
        doc.chunks = [{"text": t} for t in chunk_markdown(title, body)]
    return doc


def parse_jira(path: Path, source: str = "jira") -> ParsedDoc:
    d = json.loads(path.read_text())
    return jira_to_doc(d)


def jira_to_doc(d: dict) -> ParsedDoc:
    head = (f"{d['key']} [{d.get('type')}] {d.get('title')}\nStatus: {d.get('status')} | Priority: {d.get('priority')} | "
            f"Component: {d.get('component')} | Initiative: {d.get('initiative')} | Assignee: {d.get('assignee')} | "
            f"Release: {d.get('release_id')}")
    doc = ParsedDoc(d["key"], "jira", f"{d['key']} {d.get('title', '')}", _acl(d), _ts(d.get("created_at")),
                    _ts(d.get("updated_at")),
                    {k: d.get(k) for k in ("status", "priority", "component", "initiative", "assignee", "type")})
    doc.chunks = [{"text": f"{head}\n{piece}"} for piece in split_tokens(d.get("description", ""), 400, 40)] or [{"text": head}]
    comments = d.get("comments") or []
    for i in range(0, len(comments), 5):                  # comment threads in groups of five
        body = "\n".join(f"{c['author']}: {c['body']}" for c in comments[i:i + 5])
        doc.chunks.append({"text": f"{d['key']} comments\n{body}"})
    return doc


def parse_product(path: Path, source: str = "products") -> ParsedDoc:
    d = json.loads(path.read_text())
    acl = _acl(d)
    spec = {k: v for k, v in d.items() if k not in ("supplier_unit_price_eur", "bom_cost_eur", *ACL_KEYS)}
    doc = ParsedDoc(d["doc_id"], "products", d.get("title", d["doc_id"]), acl, None, _ts(d.get("updated_at")),
                    {"ecu": d.get("ecu"), "part_number": d.get("part_number")})
    doc.chunks = [{"text": f"{doc.title}\n" + "\n".join(f"{k}: {v}" for k, v in spec.items()
                                                        if k not in ("doc_id", "source", "title"))}]
    if "supplier_unit_price_eur" in d:                    # commercial fields: finance / program management only
        doc.chunks.append({"text": f"{doc.title} pricing\npart_number: {d.get('part_number')}\n"
                                   f"supplier_unit_price_eur: {d['supplier_unit_price_eur']}\nbom_cost_eur: {d.get('bom_cost_eur')}",
                           "acl": {"acl_roles": ["finance", "program-mgmt"], "classification": "confidential",
                                   "programs": acl["programs"]}})
    return doc


def parse_single_json(path: Path, source: str) -> ParsedDoc:
    """signals, sdv-services, pipelines: one chunk per record, rendered as readable key/value text."""
    d = json.loads(path.read_text())
    lines = []
    for k, v in d.items():
        if k in ("doc_id", "source", *ACL_KEYS):
            continue
        lines.append(f"{k}: {json.dumps(v) if isinstance(v, (dict, list)) else v}")
    doc = ParsedDoc(d.get("doc_id") or path.stem, source, d.get("title") or path.stem, _acl(d), None,
                    _ts(d.get("updated_at")), {k: d[k] for k in ("initiative", "related_ids", "vss_path") if k in d})
    text = f"{doc.title} ({source})\n" + "\n".join(lines)
    doc.chunks = [{"text": t} for t in (split_tokens(text, 500, 40) if count_tokens(text) > 600 else [text])]
    return doc


PARSERS = {
    "wiki": parse_markdown, "wiki-public": parse_markdown, "meetings": parse_markdown,
    "roadmaps": parse_markdown, "reports": parse_markdown,
    "jira": parse_jira, "products": parse_product,
    "signals": parse_single_json, "sdv-services": parse_single_json, "pipelines": parse_single_json,
}


def parse(path: Path, source: str) -> ParsedDoc:
    if source not in PARSERS:
        raise ValueError(f"no parser for source {source}")
    return PARSERS[source](path, source)
````

#### `services/ingestion/app/pipeline.py`

````python
"""Idempotent ingestion of one file: parse -> skip if unchanged -> embed -> replace chunks (Stage 2 section 7)."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from common.context import service_ctx
from common.db import tenant_conn
from common.llm import embed_batch
from llmcore.rag.chunking import count_tokens

from .parsers import ParsedDoc, parse


def locate(root: Path, path: Path) -> tuple[str, str, str]:
    """<root>/<tnt>/<release>/<source>/<file> -> (tnt, release, source)."""
    rel = path.resolve().relative_to(root.resolve()).parts
    if len(rel) < 4:
        raise ValueError(f"unexpected path layout: {path}")
    return rel[0], rel[1], rel[2]


async def ingest_file(path: Path, root: Path, provider, redis, force: bool = False) -> dict:
    tnt, release, source = locate(root, path)
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    ctx = service_ctx(tnt, "ingestion", release)
    doc = parse(path, source)
    async with tenant_conn(ctx) as con:
        old = await con.fetchval("SELECT content_sha256 FROM vec.documents WHERE tnt_id=$1 AND doc_id=$2 AND release_id=$3",
                                 tnt, doc.doc_id, release)
    if old == sha and not force:
        return {"doc_id": doc.doc_id, "status": "unchanged"}
    n = await write_doc(ctx, doc, release, provider, redis, sha=sha, path=str(path.relative_to(root)))
    return {"doc_id": doc.doc_id, "status": "ingested", "chunks": n}


async def write_doc(ctx, doc: ParsedDoc, release: str, provider, redis, sha: str, path: str = "",
                    expires_at=None) -> int:
    texts = [c["text"] for c in doc.chunks]
    vecs = await embed_batch(texts, provider, redis) if texts else []
    async with tenant_conn(ctx) as con:
        await con.execute("DELETE FROM vec.chunks WHERE tnt_id=$1 AND doc_id=$2 AND release_id=$3",
                          ctx.tnt_id, doc.doc_id, release)
        await con.execute(
            """INSERT INTO vec.documents (tnt_id, doc_id, release_id, source, title, path, content_sha256, acl_roles,
                 classification, programs, created_at, updated_at, meta, expires_at, ingested_at)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::jsonb,$14, now())
               ON CONFLICT (tnt_id, doc_id, release_id) DO UPDATE SET source=EXCLUDED.source, title=EXCLUDED.title,
                 path=EXCLUDED.path, content_sha256=EXCLUDED.content_sha256, acl_roles=EXCLUDED.acl_roles,
                 classification=EXCLUDED.classification, programs=EXCLUDED.programs, updated_at=EXCLUDED.updated_at,
                 meta=EXCLUDED.meta, expires_at=EXCLUDED.expires_at, ingested_at=now()""",
            ctx.tnt_id, doc.doc_id, release, doc.source, doc.title, path, sha, doc.acl["acl_roles"],
            doc.acl["classification"], doc.acl["programs"], doc.created_at, doc.updated_at,
            json.dumps(doc.meta, default=str), expires_at)
        rows = []
        for i, (c, v) in enumerate(zip(doc.chunks, vecs)):
            acl = c.get("acl") or doc.acl
            rows.append((uuid.uuid4(), ctx.tnt_id, release, doc.doc_id, doc.source, i, c["text"], count_tokens(c["text"]),
                         v, acl["acl_roles"], acl["classification"], acl["programs"], doc.updated_at,
                         json.dumps({**doc.meta, **c.get("meta", {})}, default=str)))
        await con.executemany(
            """INSERT INTO vec.chunks (chunk_id, tnt_id, release_id, doc_id, source, ord, text, tokens, embedding,
                 acl_roles, classification, programs, doc_updated_at, meta)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14::jsonb)""", rows)
    return len(rows)


def iter_files(root: Path, tnt: str | None = None, release: str | None = None, source: str | None = None):
    base = root / tnt if tnt else root
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.suffix not in (".md", ".json") or p.name.startswith("_"):
            continue
        try:
            t, r, s = locate(root, p)
        except ValueError:
            continue
        if (release and r != release) or (source and s != source):
            continue
        yield p
````

#### `services/ingestion/app/worker.py`

````python
"""ingestion-worker: consumes ingest:jobs with a consumer group, so you can run N replicas (Stage 2).

    python -m app.worker            # consume the stream forever
    python -m app.worker --once     # ingest the whole corpus directly (no stream), then exit
    python -m app.worker --watch    # also watch CORPUS_ROOT and enqueue changed files
"""
import argparse
import asyncio
import logging
import os
import socket
from pathlib import Path

import redis.asyncio as aioredis

from common.db import close_pool, init_pool
from common.llm import get_provider
from common.settings import settings

from .pipeline import ingest_file, iter_files

STREAM, GROUP = "ingest:jobs", "ingestion"
log = logging.getLogger("ingestion-worker")


async def consume(redis, provider, root: Path, stop: asyncio.Event | None = None, concurrency: int = 4):
    try:
        await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception:
        pass                                              # group exists
    name = f"{socket.gethostname()}-{os.getpid()}"
    sem = asyncio.Semaphore(concurrency)

    async def handle(msg_id, fields):
        async with sem:
            try:
                await ingest_file(Path(fields["path"]), root, provider, redis, force=fields.get("force") == "1")
                await redis.incr("ingest:done")
            except Exception as e:                        # poison files are acked and counted, never retried forever
                log.warning("ingest failed %s: %s", fields.get("path"), e)
                await redis.incr("ingest:failed")
            finally:
                await redis.xack(STREAM, GROUP, msg_id)

    while not (stop and stop.is_set()):
        resp = await redis.xreadgroup(GROUP, name, {STREAM: ">"}, count=32, block=1000)
        tasks = [handle(mid, f) for _, msgs in resp or [] for mid, f in msgs]
        if tasks:
            await asyncio.gather(*tasks)


async def ingest_all(redis, provider, root: Path, **filters) -> dict:
    stats = {"ingested": 0, "unchanged": 0, "failed": 0, "chunks": 0}
    for p in iter_files(root, **filters):
        try:
            r = await ingest_file(p, root, provider, redis)
            stats[r["status"]] += 1
            stats["chunks"] += r.get("chunks", 0)
        except Exception as e:
            log.warning("ingest failed %s: %s", p, e)
            stats["failed"] += 1
    return stats


def watch(root: Path, loop, redis):
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    class H(FileSystemEventHandler):
        def on_any_event(self, ev):
            if not ev.is_directory and ev.event_type in ("created", "modified", "moved"):
                path = getattr(ev, "dest_path", None) or ev.src_path
                asyncio.run_coroutine_threadsafe(redis.xadd(STREAM, {"path": path, "force": 0}), loop)
    obs = Observer()
    obs.schedule(H(), str(root), recursive=True)
    obs.start()
    return obs


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--tnt")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    await init_pool(settings.database_url, max_size=8)
    provider = get_provider(redis)
    root = Path(settings.corpus_root)
    try:
        if a.once:
            print(await ingest_all(redis, provider, root, tnt=a.tnt))
            return
        if a.watch:
            watch(root, asyncio.get_running_loop(), redis)
        await consume(redis, provider, root)
    finally:
        await close_pool()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
````

#### `tests/unit/svcload.py`

````python
"""Unit tests: no services, database or Redis needed. Service modules are loaded by file path because every
service package is called `app`."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(service: str, module: str):
    name = f"svc_{service}_{module}"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "services" / service / "app" / f"{module}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
````

#### `tests/unit/test_parsers.py`

````python
"""Step 4: ingestion parsers and their ACL splits."""
import json

import pytest

from svcload import load

parsers = load("ingestion", "parsers")


def test_product_pricing_goes_to_finance_only_chunk(tmp_path):
    p = tmp_path / "HU-501.json"
    p.write_text(json.dumps({"doc_id": "PROD-HU-501", "title": "HU-501 spec sheet", "ecu": "HU-501", "part_number": "123.456.789",
                             "soc": "X", "supplier_unit_price_eur": 412.5, "bom_cost_eur": 500, "acl_roles": ["engineering"],
                             "classification": "internal", "programs": []}))
    d = parsers.parse(p, "products")
    assert "supplier_unit_price_eur" not in d.chunks[0]["text"]
    assert d.chunks[1]["acl"]["acl_roles"] == ["finance", "program-mgmt"]
    assert d.chunks[1]["acl"]["classification"] == "confidential"


def test_report_safety_findings_are_restricted(tmp_path):
    p = tmp_path / "r.md"
    p.write_text("---\ndoc_id: REP-1\ntitle: ADAS weekly\nacl_roles: [engineering]\nclassification: internal\n---\n\n"
                 "# ADAS weekly\n\n## KPIs\n- Velocity 30\n\n## Safety findings\n- ISO 26262 review: open item\n")
    d = parsers.parse(p, "reports")
    restricted = [c for c in d.chunks if c.get("acl")]
    assert len(restricted) == 1 and restricted[0]["acl"]["classification"] == "restricted"
    assert all("ISO 26262" not in c["text"] for c in d.chunks if not c.get("acl"))


def test_missing_acl_defaults_to_internal_engineering(tmp_path):
    p = tmp_path / "w.md"
    p.write_text("---\ndoc_id: W1\ntitle: T\n---\n\n# T\n\nbody text here\n")
    assert parsers.parse(p, "wiki").acl == {"acl_roles": ["engineering"], "classification": "internal", "programs": []}


def test_meeting_decisions_get_own_chunk(tmp_path):
    p = tmp_path / "m.md"
    p.write_text("---\ndoc_id: M1\ntitle: Sync\n---\n\n# Sync\n\n## Discussion\n**A:** hello there\n\n"
                 "## Decisions\n- Ship OTA-NEXT in R25.2\n\n## Action items\n- ACME-1: Bob\n")
    texts = [c["text"] for c in parsers.parse(p, "meetings").chunks]
    assert any("Ship OTA-NEXT" in t for t in texts)


def test_unknown_source_rejected(tmp_path):
    with pytest.raises(ValueError):
        parsers.parse(tmp_path / "x.md", "nope")
````

#### `tests/integration/test_s04_ingestion.py`

````python
"""Step 4: ingestion API + worker. A new file becomes chunks; an unchanged file is skipped."""
import time
import uuid
from pathlib import Path

import httpx

from conftest import ADMIN, CORPUS, SVC


def wait_for(db, sql, args, tries=40):
    for _ in range(tries):
        row = db.execute(sql, args).fetchone()
        if row and row[0]:
            return row
        time.sleep(0.5)
    return None


def test_admin_token_required():
    assert httpx.post(SVC["ingestion"] + "/admin/ingest/scan", json={}).status_code == 401


def test_new_file_is_ingested_with_its_acl(db):
    token = "INGESTTEST" + uuid.uuid4().hex[:6].upper()
    p = Path(CORPUS) / "acme-motors" / "R25.2" / "wiki" / f"zz-{token.lower()}.md"
    p.write_text(f"---\ndoc_id: WIKI-{token}\ntitle: {token} notes\nacl_roles: [engineering]\nclassification: confidential\n"
                 f"programs: [bmw-nx]\n---\n\n# {token}\n\nThe {token} module buffers OTA payloads.\n")
    assert httpx.post(SVC["ingestion"] + "/admin/ingest/file", json={"path": str(p)}, headers=ADMIN).status_code == 200
    row = wait_for(db, "SELECT count(*), max(classification), max(programs::text) FROM vec.chunks WHERE doc_id=%s",
                   (f"WIKI-{token}",))
    assert row and row[1] == "confidential" and "bmw-nx" in row[2]
    sha = db.execute("SELECT ingested_at FROM vec.documents WHERE doc_id=%s", (f"WIKI-{token}",)).fetchone()[0]
    httpx.post(SVC["ingestion"] + "/admin/ingest/file", json={"path": str(p)}, headers=ADMIN)   # unchanged: skipped
    time.sleep(2)
    assert db.execute("SELECT ingested_at FROM vec.documents WHERE doc_id=%s", (f"WIKI-{token}",)).fetchone()[0] == sha


def test_status_counts():
    s = httpx.get(SVC["ingestion"] + "/admin/ingest/status", headers=ADMIN).json()
    assert s["done"] >= 1 and "length" in s
````

## Check

```bash
python build-guide/check.py 4
```

```text
  ok    started ingestion, ingestion-worker
  ok    ingested the corpus (1022 files, 0 failed; unchanged files are skipped)
  ok    pytest tests/unit/test_parsers.py tests/integration/test_s04_ingestion.py: 8 passed
Step 4 passed.
```

`psql -U ra research -c "select source, classification, count(*) from vec.chunks group by 1,2 order by 1,2"` shows the restricted safety chunks and the confidential pricing chunks next to the rest.

---

[← Step 3: Synthetic automotive and SDV corpus](03-synthetic-corpus.md) · [Step 5: Retrieval service: hybrid search with ACL in SQL →](05-hybrid-retrieval.md)
