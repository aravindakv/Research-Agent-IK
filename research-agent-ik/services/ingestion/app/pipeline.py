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