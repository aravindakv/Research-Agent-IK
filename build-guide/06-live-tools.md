# Step 6: Tools service: live Jira and fault injection

**Goal:** live sources the orchestrator can call for current status, and a way to make them fail on purpose, so the friendly error replies (requirement 7) can be tested.

**Check:** `python build-guide/check.py 6`: JQL unit tests, live search with ACL fields, a 400 for bad JQL, injected outages.

## How it works

- `jira.py`: a mock Jira over the generated `jira/*.json` files with a JQL subset: `=`, `!=`, `in`, `not in`, `~`, `text ~ "words"`, `AND` (binds tighter) and `OR`, `ORDER BY updated DESC`. Without a `release` condition it searches the user's release.
- `main.py` on 8300: `/tools/jira_search`, `/tools/jira_get`, `/tools/wiki_get`, `/tools/meetings_get`, `/tools/products_get`. Every item carries `acl_roles`, `classification` and `programs`; the orchestrator filters them again with `can_see`, because a tool is never trusted to have filtered.
- **Fault injection:** `SET fault:jira down` (or `slow`, `auth`) in Redis, or `POST /admin/faults`. `down` gives 503, `auth` 401, `slow` sleeps 15 s so timeouts trigger. In step 10 these become "Jira is down right now, so I couldn't check it." plus a fallback to the indexed copy, and after repeated failures the circuit breaker opens.

## Do it

```bash
scripts/run_local.sh start tools
curl -s localhost:8300/tools/jira_search -H 'content-type: application/json' -H 'X-Tenant-Id: acme-motors' \
  -H 'X-User-Id: alice' -H 'X-Release-Id: R25.2' -H 'X-Session-Id: s1' \
  -d '{"jql": "initiative = RECO-2 AND status != Done ORDER BY updated DESC"}' | python -m json.tool | head -30
redis-cli set fault:jira down      # then the same call returns 503; redis-cli del fault:jira
```

## Files

6 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 6 --write`.

| File | What it is |
|---|---|
| `services/tools/requirements.txt` | pyyaml>=6 |
| `services/tools/app/__init__.py` |  |
| `services/tools/app/jira.py` | Mock Jira with a small JQL subset (Stage 4). Reads the generated jira/*.json files of the tenant. |
| `services/tools/app/main.py` | tools (port 8300): live source adapters — mock Jira (JQL), wiki page, meeting, product lookup — with |
| `tests/unit/test_jql.py` | Step 6: the mock Jira JQL subset. |
| `tests/integration/test_s06_tools.py` | Step 6: live tools (mock Jira) and fault injection. |

#### `services/tools/requirements.txt`

````text
uvicorn[standard]>=0.30
pyyaml>=6
````

#### `services/tools/app/__init__.py`

````python

````

#### `services/tools/app/jira.py`

````python
"""Mock Jira with a small JQL subset (Stage 4). Reads the generated jira/*.json files of the tenant.

Supported: field = value, field != value, field in (a, b), text ~ "words", AND / OR (AND binds tighter),
ORDER BY updated DESC|ASC. Fields: key, status, priority, component, initiative, assignee, type, release.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

FIELDS = {"key", "status", "priority", "component", "initiative", "assignee", "type", "release", "release_id"}
COND = re.compile(r'\s*(\w+)\s*(!=|=|~|\bin\b|\bnot in\b)\s*(\([^)]*\)|"[^"]*"|\S+)', re.I)


class JQLError(ValueError):
    pass


def _val(v: str):
    v = v.strip()
    if v.startswith("("):
        return [x.strip().strip('"') for x in v[1:-1].split(",") if x.strip()]
    return v.strip('"')


def _cond(field: str, op: str, value, issue: dict) -> bool:
    field = field.lower()
    if field == "text":
        blob = f"{issue.get('title', '')} {issue.get('description', '')}".lower()
        return all(w in blob for w in str(value).lower().split())
    if field not in FIELDS:
        raise JQLError(f"unknown field {field}")
    actual = str(issue.get("release_id" if field.startswith("release") else field, "")).lower()
    op = op.lower()
    if op == "=":
        return actual == str(value).lower()
    if op == "!=":
        return actual != str(value).lower()
    if op == "in":
        return actual in [x.lower() for x in value]
    if op == "not in":
        return actual not in [x.lower() for x in value]
    if op == "~":
        return str(value).lower() in actual
    raise JQLError(f"unsupported operator {op}")


def compile_jql(jql: str):
    order = None
    m = re.search(r"\border by\s+(\w+)(?:\s+(asc|desc))?\s*$", jql, re.I)
    if m:
        order = (m.group(1).lower(), (m.group(2) or "asc").lower())
        jql = jql[:m.start()]
    ors = []
    for part in re.split(r"\s+OR\s+", jql.strip(), flags=re.I) if jql.strip() else []:
        ands = []
        for c in re.split(r"\s+AND\s+", part, flags=re.I):
            mm = COND.fullmatch(c.strip()) or COND.match(c.strip())
            if not mm:
                raise JQLError(f"cannot parse: {c}")
            ands.append((mm.group(1), mm.group(2), _val(mm.group(3))))
        ors.append(ands)

    def pred(issue):
        return not ors or any(all(_cond(f, o, v, issue) for f, o, v in ands) for ands in ors)
    return pred, order


class JiraStore:
    """Caches the tenant's issues in memory; reloads at most every 30 s so new generated files show up."""

    def __init__(self, root: Path):
        self.root, self.cache = root, {}

    def issues(self, tnt: str) -> list[dict]:
        hit = self.cache.get(tnt)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        items = [json.loads(p.read_text()) for p in sorted((self.root / tnt).glob("*/jira/*.json"))]
        self.cache[tnt] = (time.time(), items)
        return items

    def search(self, tnt: str, jql: str, release: str | None = None, limit: int = 50) -> tuple[int, list[dict]]:
        pred, order = compile_jql(jql)
        out = [i for i in self.issues(tnt) if pred(i) and (release is None or "release" in jql.lower()
                                                           or i.get("release_id") == release)]
        if order:
            key = "updated_at" if order[0] in ("updated", "updated_at") else order[0]
            out.sort(key=lambda i: str(i.get(key, "")), reverse=order[1] == "desc")
        return len(out), out[:limit]

    def get(self, tnt: str, key: str) -> dict | None:
        return next((i for i in self.issues(tnt) if i["key"] == key), None)
````

#### `services/tools/app/main.py`

````python
"""tools (port 8300): live source adapters — mock Jira (JQL), wiki page, meeting, product lookup — with
fault injection so the friendly-error paths can be tested (Stage 4, requirement 7).

Fault injection: SET fault:<tool> down|slow|auth   (e.g. fault:jira down), or POST /admin/faults.
Every result carries acl_roles / classification / programs; the orchestrator filters them with can_see.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as aioredis
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from common.context import current_ctx
from common.middleware import ContextMiddleware
from common.obs.tracer import Tracer
from common.settings import settings

from .jira import JiraStore, JQLError

ACL = ("acl_roles", "classification", "programs")


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    app.state.jira = JiraStore(Path(settings.corpus_root))
    app.state.tracer = Tracer(app.state.redis, "tools")
    yield
    await app.state.redis.aclose()

app = FastAPI(title="tools", lifespan=lifespan)
app.add_middleware(ContextMiddleware)


async def fault(tool: str):
    f = await app.state.redis.get(f"fault:{tool}")
    if f == "down":
        raise HTTPException(503, f"{tool} unavailable")
    if f == "auth":
        raise HTTPException(401, f"{tool} rejected credentials")
    if f == "slow":
        await asyncio.sleep(15)


def jira_item(i: dict) -> dict:
    text = (f"{i['key']} [{i.get('type')}] {i.get('title')}. Status: {i.get('status')}. Priority: {i.get('priority')}. "
            f"Assignee: {i.get('assignee')}. Initiative: {i.get('initiative')}. Updated: {str(i.get('updated_at'))[:10]}. "
            f"{i.get('description', '')[:400]}")
    return {"doc_id": i["key"], "source": "jira", "title": f"{i['key']} {i.get('title', '')}", "text": text,
            "release_id": i.get("release_id"), "meta": {"status": i.get("status"), "live": True},
            **{k: i.get(k) for k in ACL}}


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/health/sources")
async def sources():
    out = {}
    for t in ("jira", "wiki", "meetings", "products"):
        out[t] = (await app.state.redis.get(f"fault:{t}")) or "ok"
    return out


class JQLReq(BaseModel):
    jql: str
    limit: int = 30


@app.post("/tools/jira_search")
async def jira_search(req: JQLReq):
    await fault("jira")
    ctx = current_ctx.get()
    async with app.state.tracer.span("tools.jira_search", kind="server", jql=req.jql):
        try:
            total, items = app.state.jira.search(ctx.tnt_id, req.jql, ctx.release_id, req.limit)
        except JQLError as e:
            return JSONResponse({"error": "bad_jql", "detail": str(e)}, status_code=400)
    return {"total": total, "items": [jira_item(i) for i in items]}


class KeyReq(BaseModel):
    key: str


@app.post("/tools/jira_get")
async def jira_get(req: KeyReq):
    await fault("jira")
    i = app.state.jira.get(current_ctx.get().tnt_id, req.key)
    if not i:
        raise HTTPException(404, "issue not found")
    return {"items": [jira_item(i)]}


def _doc_lookup(source: str, doc_id: str) -> dict | None:
    ctx = current_ctx.get()
    root = Path(settings.corpus_root) / ctx.tnt_id
    for p in root.glob(f"*/{source}/*"):
        txt = p.read_text(errors="ignore")
        if doc_id not in txt[:400]:
            continue
        if p.suffix == ".json":
            d = json.loads(txt)
        else:
            import yaml
            _, fm, body = txt.split("---\n", 2)
            d = {**(yaml.safe_load(fm) or {}), "text": body}
        return {"doc_id": d.get("doc_id", doc_id), "source": source, "title": d.get("title", doc_id),
                "text": d.get("text") or json.dumps({k: v for k, v in d.items() if k not in ACL})[:3000],
                "release_id": p.parts[-3], "meta": {"live": True}, **{k: d.get(k) for k in ACL}}
    return None


class DocReq(BaseModel):
    doc_id: str


for _src in ("wiki", "meetings", "products"):
    def _make(src):
        async def handler(req: DocReq):
            await fault(src)
            d = _doc_lookup(src, req.doc_id)
            if not d:
                raise HTTPException(404, "not found")
            return {"items": [d]}
        return handler
    app.post(f"/tools/{_src}_get")(_make(_src))


class FaultReq(BaseModel):
    tool: str
    mode: str | None = None          # down | slow | auth | None to clear


@app.post("/admin/faults")
async def set_fault(req: FaultReq, x_admin_token: str | None = Header(None)):
    if x_admin_token != settings.admin_token:
        raise HTTPException(401, "admin token required")
    if req.mode:
        await app.state.redis.set(f"fault:{req.tool}", req.mode)
    else:
        await app.state.redis.delete(f"fault:{req.tool}")
    return {"ok": True}
````

#### `tests/unit/test_jql.py`

````python
"""Step 6: the mock Jira JQL subset."""
import pytest

from svcload import load

jira = load("tools", "jira")

ISSUES = [
    {"key": "A-1", "status": "Open", "priority": "P0", "initiative": "RECO-2", "title": "crash in reco", "description": "boom",
     "release_id": "R25.2", "updated_at": "2026-01-02"},
    {"key": "A-2", "status": "Done", "priority": "P1", "initiative": "RECO-2", "title": "ui", "description": "",
     "release_id": "R25.2", "updated_at": "2026-01-03"},
    {"key": "A-3", "status": "Blocked", "priority": "P2", "initiative": "EV-RANGE", "title": "range", "description": "",
     "release_id": "R25.1", "updated_at": "2026-01-01"},
]


def run(jql):
    pred, order = jira.compile_jql(jql)
    return [i["key"] for i in ISSUES if pred(i)], order


def test_jql_and_or_in_text_order():
    assert run("initiative = RECO-2 AND status != Done")[0] == ["A-1"]
    assert run("status in (Open, Blocked)")[0] == ["A-1", "A-3"]
    assert run("priority = P0 OR initiative = EV-RANGE")[0] == ["A-1", "A-3"]
    assert run('text ~ "crash reco"')[0] == ["A-1"]
    assert run("status != Done ORDER BY updated DESC")[1] == ("updated", "desc")


def test_jql_rejects_unknown_fields():
    with pytest.raises(jira.JQLError):
        run("salary = 5")
````

#### `tests/integration/test_s06_tools.py`

````python
"""Step 6: live tools (mock Jira) and fault injection."""
import httpx

from conftest import ADMIN, SVC, ctx_headers

T = SVC["tools"]


def test_jql_search_returns_items_with_acl():
    r = httpx.post(T + "/tools/jira_search", json={"jql": "status != Done ORDER BY updated DESC"}, headers=ctx_headers())
    data = r.json()
    assert r.status_code == 200 and data["total"] > 0
    item = data["items"][0]
    assert item["source"] == "jira" and item["meta"]["live"] and {"acl_roles", "classification", "programs"} <= item.keys()
    assert all(i["release_id"] == "R25.2" for i in data["items"])            # release from the context


def test_bad_jql_is_a_400():
    assert httpx.post(T + "/tools/jira_search", json={"jql": "salary = 5"}, headers=ctx_headers()).status_code == 400


def test_fault_injection(r):
    assert httpx.post(T + "/admin/faults", json={"tool": "jira", "mode": "down"}, headers=ADMIN).status_code == 200
    assert httpx.post(T + "/tools/jira_search", json={"jql": ""}, headers=ctx_headers()).status_code == 503
    r.set("fault:jira", "auth")
    assert httpx.post(T + "/tools/jira_search", json={"jql": ""}, headers=ctx_headers()).status_code == 401
    httpx.post(T + "/admin/faults", json={"tool": "jira"}, headers=ADMIN)
    assert httpx.get(T + "/health/sources", headers=ctx_headers()).json()["jira"] == "ok"
````

## Check

```bash
python build-guide/check.py 6
```

Expected: `pytest tests/unit/test_jql.py tests/integration/test_s06_tools.py: 5 passed`.

---

[← Step 5: Retrieval service: hybrid search with ACL in SQL](05-hybrid-retrieval.md) · [Step 7: Web search ingestion for automotive topics →](07-web-search.md)
