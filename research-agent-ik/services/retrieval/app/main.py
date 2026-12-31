"""retrieval (port 8200): hybrid search over vec.chunks with tenant, release and ACL filters applied in SQL (Stage 3)."""
import datetime as dt
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI
from pydantic import BaseModel

from common.context import current_ctx
from common.db import close_pool, init_pool, tenant_conn
from common.llm import embed_batch, get_provider
from common.middleware import ContextMiddleware
from common.obs.tracer import Tracer
from common.settings import settings
from llmcore.acl import User
from llmcore.rag.retrieval import pg_search


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    app.state.provider = get_provider(app.state.redis)
    app.state.tracer = Tracer(app.state.redis, "retrieval")
    await init_pool(settings.database_url)
    yield
    await close_pool()
    await app.state.redis.aclose()

app = FastAPI(title="retrieval", lifespan=lifespan)
app.add_middleware(ContextMiddleware)


class SearchReq(BaseModel):
    query: str
    k: int = 12
    sources: list[str] | None = None
    since: dt.datetime | None = None


def user_from_ctx(ctx) -> User:
    return User(ctx.tnt_id, ctx.user_id, ctx.release_id, tuple(ctx.roles), ctx.clearance, tuple(ctx.programs))


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    from common.db import pool
    async with pool().acquire() as con:
        await con.fetchval("SELECT 1")
    await app.state.redis.ping()
    return {"ok": True}


@app.post("/search")
async def search(req: SearchReq):
    ctx = current_ctx.get()
    user = user_from_ctx(ctx)
    async with app.state.tracer.span("retrieval.search", kind="server", k=req.k, sources=req.sources) as sp:
        qvec = (await embed_batch([req.query], app.state.provider, app.state.redis))[0]
        async with tenant_conn(ctx) as con:
            hits = await pg_search(con, user, req.query, qvec, k=min(req.k, 50), sources=req.sources, since=req.since)
        sp.attrs["hits"] = len(hits)
    for h in hits:
        h["score"] = float(h["score"])
        if isinstance(h.get("meta"), str):
            import json
            h["meta"] = json.loads(h["meta"])
    return {"hits": hits}