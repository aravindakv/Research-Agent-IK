"""ingestion API (port 8400): enqueue scans and single files onto the ingest:jobs Redis stream (Stage 2)."""
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as aioredis
from common.db import close_pool, init_pool
from common.settings import settings
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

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