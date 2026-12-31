"""websearch (port 8500): web search ingestion for automotive / SDV / AAOS topics only (Stage 12).

topic gate -> egress guard (no internal ids leave) -> provider -> domain allowlist -> size limits ->
injection scan -> chunk + embed -> store as PUBLIC chunks in release "_web" with a TTL -> return as evidence.
"""
import datetime as dt
import hashlib
import json
import re
import time
import uuid
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from common.context import current_ctx, service_ctx
from common.db import close_pool, init_pool, tenant_conn
from common.llm import AUTOMOTIVE, OFF_TOPIC, embed_batch, get_provider, llm_options
from common.middleware import ContextMiddleware
from common.obs.tracer import Tracer
from common.settings import settings
from llmcore.budget import Budget, Limits, RedisStore
from llmcore.guards import looks_like_injection
from llmcore.llm import LLM
from llmcore.providers import ModelNotAvailable
from llmcore.rag.chunking import count_tokens, split_tokens
from llmcore.rag.retrieval import ID_RE

from .providers import get_web_provider

WEB_GATE = """NODE: web_gate
Is this question about automotive technology (vehicles, SDV, AAOS, ADAS, EV, vehicle software, automotive standards)?
Return JSON {"automotive": bool, "topic": str}."""
INTERNAL = re.compile(r"\b(?:[A-Z]{2,}-\d+|PERSO-1|RECO-2|EV-RANGE|OTA-NEXT|DMS-L2|SDV-[A-Z]+|R\d\d\.\d|Z\d\.\d|"
                      r"acme|zenith|HU-\d+|ECU-\d+)\b", re.I)
MAX_BYTES, MAX_RESULTS = 200_000, 5


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True,
                                       socket_timeout=None)   # waits for Claude take longer than the 5 s default of redis-py 8
    app.state.provider = get_provider(app.state.redis)
    app.state.web = get_web_provider()
    app.state.tracer = Tracer(app.state.redis, "websearch")
    await init_pool(settings.database_url)
    yield
    await close_pool()
    await app.state.redis.aclose()

app = FastAPI(title="websearch", lifespan=lifespan)
app.add_middleware(ContextMiddleware)


def egress_clean(q: str) -> str:
    """Remove internal identifiers, emails and program names before a query leaves the network."""
    q = ID_RE.sub("", q)
    q = INTERNAL.sub("", q)
    q = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "", q)
    return re.sub(r"\s{2,}", " ", q).strip()


def domain_of(url: str) -> str:
    host = re.sub(r"^https?://", "", url).split("/")[0].lower()
    return host[4:] if host.startswith("www.") else host


def allowed(domain: str, rules: dict[str, str], mode: str) -> bool:
    for d, policy in rules.items():
        if domain == d or domain.endswith("." + d):
            return policy == "allow"
    return mode == "open_with_denylist"


class WebReq(BaseModel):
    query: str
    max_results: int = MAX_RESULTS


@app.get("/healthz")
async def healthz():
    return {"ok": True}


async def gate(question: str) -> dict:
    if OFF_TOPIC.search(question):
        return {"automotive": False, "reason": "off_topic_keyword"}
    if AUTOMOTIVE.search(question):
        return {"automotive": True, "reason": "keyword"}
    ctx = current_ctx.get()
    llm = LLM(app.state.provider, Budget(ctx.tnt_id, RedisStore(app.state.redis),
                                         Limits(deadline_s=min(settings.deadline(), 100))), **llm_options())
    try:
        r = await llm.json("web_gate", WEB_GATE, question)
    except ModelNotAvailable:                    # no model for this asker: keywords alone decide
        return {"automotive": False, "reason": "no_model"}
    return {"automotive": bool(r.get("automotive")), "reason": "classifier"}


@app.post("/search")
async def search(req: WebReq):
    ctx = current_ctx.get()
    async with tenant_conn(ctx) as con:
        t = await con.fetchrow("SELECT web_search_enabled, web_mode, web_ttl_days FROM core.tenants WHERE tnt_id=$1", ctx.tnt_id)
        rules = {r["domain"]: r["policy"] for r in await con.fetch(
            "SELECT domain, policy FROM core.web_sources WHERE tnt_id=$1", ctx.tnt_id)}
    if not t or not t["web_search_enabled"]:
        return {"hits": [], "skipped": "disabled_for_tenant"}
    g = await gate(req.query)
    if not g["automotive"]:
        return {"hits": [], "skipped": "off_topic"}
    q = egress_clean(req.query)
    if len(q) < 4:
        return {"hits": [], "skipped": "nothing_left_after_egress_guard"}
    async with app.state.tracer.span("websearch.search", kind="client", query_sent=q) as sp:
        results = await app.state.web.search(q, max_results=req.max_results)
        sp.attrs["results"] = len(results)
    hits, ttl = [], dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=t["web_ttl_days"] or 14)
    for r in results:
        dom = domain_of(r["url"])
        status = "ok"
        content = (r.get("content") or "")[:MAX_BYTES]
        if not allowed(dom, rules, t["web_mode"]):
            status = "blocked_domain"
        elif looks_like_injection(content):
            status = "injection"
        await app.state.tracer.emit("web_fetches", dict(
            fetch_id=str(uuid.uuid4()), run_id=ctx.run_id, tnt_id=ctx.tnt_id, url=r["url"], domain=dom,
            query_sent=q, status=status, bytes=len(content), chunks=0, created_at=time.time()))
        if status != "ok":
            await app.state.tracer.emit("guardrail_events", dict(
                event_id=str(uuid.uuid4()), run_id=ctx.run_id, stage="web", rule=status, action="dropped",
                detail={"url": r["url"]}, created_at=time.time()))
            continue
        hits += await store(ctx, r, dom, content, ttl)
    return {"hits": hits, "query_sent": q}


async def store(ctx, r: dict, dom: str, content: str, expires_at) -> list[dict]:
    doc_id = "web-" + hashlib.sha256(r["url"].encode()).hexdigest()[:16]
    title = r.get("title") or dom
    pieces = split_tokens(content, 400, 40)[:12]
    texts = [f"{title} ({dom})\n{p}" for p in pieces]
    vecs = await embed_batch(texts, app.state.provider, app.state.redis) if texts else []
    meta = {"url": r["url"], "domain": dom, "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    wctx = service_ctx(ctx.tnt_id, "websearch", "_web")
    out = []
    async with tenant_conn(wctx) as con:
        await con.execute("DELETE FROM vec.chunks WHERE tnt_id=$1 AND doc_id=$2 AND release_id='_web'", ctx.tnt_id, doc_id)
        await con.execute(
            """INSERT INTO vec.documents (tnt_id, doc_id, release_id, source, title, path, content_sha256, acl_roles,
                 classification, programs, updated_at, meta, expires_at)
               VALUES ($1,$2,'_web','web',$3,$4,$5,'{all}','public','{}',now(),$6::jsonb,$7)
               ON CONFLICT (tnt_id, doc_id, release_id) DO UPDATE SET title=EXCLUDED.title, meta=EXCLUDED.meta,
                 expires_at=EXCLUDED.expires_at, updated_at=now(), content_sha256=EXCLUDED.content_sha256""",
            ctx.tnt_id, doc_id, title, r["url"], hashlib.sha256(content.encode()).hexdigest(), json.dumps(meta), expires_at)
        for i, (t, v) in enumerate(zip(texts, vecs)):
            cid = uuid.uuid4()
            await con.execute(
                """INSERT INTO vec.chunks (chunk_id, tnt_id, release_id, doc_id, source, ord, text, tokens, embedding,
                     acl_roles, classification, programs, doc_updated_at, meta)
                   VALUES ($1,$2,'_web',$3,'web',$4,$5,$6,$7,'{all}','public','{}',now(),$8::jsonb)""",
                cid, ctx.tnt_id, doc_id, i, t, count_tokens(t), v, json.dumps(meta))
            out.append({"chunk_id": str(cid), "doc_id": doc_id, "source": "web", "title": title, "text": t,
                        "release_id": "_web", "acl_roles": ["all"], "classification": "public", "programs": [],
                        "meta": meta, "score": 1.0 / (60 + i + 1)})
    return out


@app.post("/admin/web/purge")
async def purge(x_admin_token: str | None = Header(None)):
    if x_admin_token != settings.admin_token:
        raise HTTPException(401, "admin token required")
    n = 0
    for tnt in ("acme-motors", "zenith-auto"):
        async with tenant_conn(service_ctx(tnt, "websearch", "_web")) as con:
            ids = [r["doc_id"] for r in await con.fetch(
                "SELECT doc_id FROM vec.documents WHERE tnt_id=$1 AND source='web' AND expires_at < now()", tnt)]
            if ids:
                await con.execute("DELETE FROM vec.chunks WHERE tnt_id=$1 AND doc_id = ANY($2)", tnt, ids)
                await con.execute("DELETE FROM vec.documents WHERE tnt_id=$1 AND doc_id = ANY($2)", tnt, ids)
            n += len(ids)
    return {"purged": n}