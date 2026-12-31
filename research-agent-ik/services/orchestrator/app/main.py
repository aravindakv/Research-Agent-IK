"""orchestrator (port 8100): runs the LangGraph research graph with a Postgres checkpointer (Stage 6),
human review resume (Stage 8), feedback loop (Stage 10) and the source health aggregate.
"""
from __future__ import annotations

import json
import time
import uuid
from contextlib import asynccontextmanager

import httpx
import redis.asyncio as aioredis
from common.acl import allowed_levels
from common.context import RequestContext, current_ctx
from common.db import close_pool, init_pool, tenant_conn
from common.errors import DISPLAY
from common.llm import get_provider
from common.middleware import ContextMiddleware
from common.obs.tracer import Tracer
from common.settings import settings
from fastapi import FastAPI, HTTPException
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from llmcore.budget import BudgetExceeded
from llmcore.llm import LLMError
from llmcore.prompts import PROMPT_VERSION
from llmcore.providers import ModelNotAvailable
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from . import graph as G
from .harness import HARNESS, Harness
from .tools import ToolClient

BUDGET_MSG = {
    "latency": "I ran out of time researching this, so I stopped early. Try a narrower question.",
    "tokens": "This question needed more reading than one answer allows. Try a narrower question.",
    "query_cost": "This question needed more reading than one answer allows. Try a narrower question.",
    "iterations": "I couldn't find enough evidence after several searches. Try naming the program, release or ticket.",
    "tenant_daily": "Your team has used today's research budget. Please try again tomorrow or contact an admin.",
}


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True,
                                       socket_timeout=None)   # waits for Claude take longer than the 5 s default of redis-py 8
    app.state.provider = get_provider(app.state.redis)
    app.state.tracer = Tracer(app.state.redis, "orchestrator")
    app.state.http = httpx.AsyncClient()
    app.state.tools = ToolClient(app.state.redis, app.state.tracer, app.state.http)
    await init_pool(settings.database_url)
    app.state.lg_pool = AsyncConnectionPool(settings.database_url, max_size=10, open=False, kwargs={
        "autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "options": "-c search_path=lg"})
    await app.state.lg_pool.open()
    saver = AsyncPostgresSaver(app.state.lg_pool)
    await saver.setup()
    app.state.graph = G.build(saver)
    yield
    await app.state.lg_pool.close()
    await app.state.http.aclose()
    await close_pool()
    await app.state.redis.aclose()

app = FastAPI(title="orchestrator", lifespan=lifespan)
app.add_middleware(ContextMiddleware)


class RunReq(BaseModel):
    query: str


def harness_for(ctx: RequestContext) -> Harness:
    h = Harness(ctx, app.state.redis, app.state.provider, app.state.tracer, app.state.tools)
    HARNESS[ctx.run_id] = h
    return h


async def emit_run(h: Harness, status: str, extra: dict | None = None):
    c = h.ctx
    await h.tracer.emit("runs", dict(
        run_id=c.run_id, thread_id=f"{c.thread_id}:{c.query_id}", session_id=c.session_id, query_id=c.query_id,
        trace_id=c.trace_id, tnt_id=c.tnt_id, user_id=c.user_id, release_id=c.release_id, graph_version=f"{G.GRAPH_VERSION}/{PROMPT_VERSION}",
        status=status, started_at=h.t0, ended_at=time.time() if status != "running" else None,
        latency_ms=int((time.time() - h.t0) * 1000) if status != "running" else None, total_tokens=h.budget.tokens,
        cost_usd=h.budget.cost, iterations=h.budget.iterations, **(extra or {})))


async def emit_checkpoints(h: Harness, config: dict):
    try:
        async for snap in app.state.graph.aget_state_history(config, limit=60):
            md = snap.metadata or {}
            await h.tracer.emit("checkpoints", dict(
                thread_id=config["configurable"]["thread_id"], checkpoint_id=snap.config["configurable"]["checkpoint_id"],
                run_id=h.ctx.run_id, node=",".join(snap.next) or "END", step=md.get("step"),
                state_digest={"keys": sorted(snap.values.keys()), "status": snap.values.get("status"),
                              "evidence": len(snap.values.get("evidence") or []), "draft_chars": len(snap.values.get("draft") or "")},
                created_at=snap.created_at))
    except Exception:
        pass


def response(h: Harness, values: dict, status: str) -> dict:
    out = {"query_id": h.ctx.query_id, "run_id": h.ctx.run_id, "trace_id": h.ctx.trace_id, "status": status,
           "answer_md": values.get("answer_md", ""), "confidence": values.get("confidence"),
           "grounded_ratio": values.get("grounded_ratio"), "judge_score": (values.get("judge") or {}).get("overall"),
           "notes": values.get("notes", []), "degraded_sources": values.get("degraded", []),
           "source": values.get("source"), "flags": values.get("flags", []),
           "citations": [{k: c.get(k) for k in ("marker", "doc_id", "source", "title", "release_id")} |
                         {"snippet": (c.get("text") or "")[:240], "url": (c.get("meta") or {}).get("url")}
                         for c in values.get("citations", [])]}
    if settings.debug_responses:
        out["debug"] = {"steps": values.get("steps"), "observations": values.get("observations")}
    return out


async def fail(h: Harness, message: str, code: str) -> dict:
    async with tenant_conn(h.ctx) as con:
        qid = uuid.UUID(h.ctx.query_id)
        await con.execute("""INSERT INTO core.answers (query_id, body_md, notes) VALUES ($1,$2,$3)
                             ON CONFLICT (query_id) DO UPDATE SET body_md=EXCLUDED.body_md""", qid, message, [code])
        await con.execute("UPDATE core.queries SET status='failed', completed_at=now() WHERE query_id=$1", qid)
    await emit_run(h, "failed", {"error_code": code})
    await h.progress("failed", code)
    return {"query_id": h.ctx.query_id, "run_id": h.ctx.run_id, "trace_id": h.ctx.trace_id, "status": "failed",
            "answer_md": message, "citations": [], "notes": [code], "degraded_sources": []}


async def drive(h: Harness, payload, config) -> dict:
    current_ctx.set(h.ctx)
    await emit_run(h, "running")
    try:
        values = await app.state.graph.ainvoke(payload, config)
    except BudgetExceeded as e:
        return await fail(h, BUDGET_MSG.get(e.reason, "I had to stop early."), f"budget:{e.reason}")
    except ModelNotAvailable as e:              # e.g. Claude subscription: not the owner, or bridge not running
        return await fail(h, e.message, f"model:{e.reason}")
    except LLMError:
        return await fail(h, "The language model is not responding right now. Please try again in a minute.", "llm_down")
    finally:
        await emit_checkpoints(h, config)
    if values.get("__interrupt__"):
        intr = values["__interrupt__"][0].value
        await emit_run(h, "awaiting_review")
        await h.progress("awaiting_review")
        return {"query_id": h.ctx.query_id, "run_id": h.ctx.run_id, "trace_id": h.ctx.trace_id,
                "status": "awaiting_review", "review_id": intr["review_id"],
                "answer_md": "This answer needs a quick human review before I can share it. You'll see it here once approved.",
                "citations": [], "notes": [], "degraded_sources": values.get("degraded", [])}
    status = values.get("status", "answered")
    await emit_run(h, status, {"memory_hit": values.get("source") in ("cache", "memory")})
    await h.progress("done", status)
    return response(h, values, status)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    async with app.state.lg_pool.connection() as con:
        await con.execute("SELECT 1")
    await app.state.redis.ping()
    return {"ok": True}


@app.post("/run")
async def run(req: RunReq):
    ctx = current_ctx.get()
    h = harness_for(ctx)
    config = {"configurable": {"thread_id": f"{ctx.thread_id}:{ctx.query_id}"}, "recursion_limit": 40}
    try:
        return await drive(h, {"run_id": ctx.run_id, "question": req.query}, config)
    finally:
        HARNESS.pop(ctx.run_id, None)


# ------------------------------------------------------------------ human review (Stage 8)
def reviewer_can_open(row, ctx) -> bool:
    return (row["max_classification"] or "internal") in allowed_levels(ctx.clearance) and \
        (not row["programs"] or bool(set(row["programs"]) & set(ctx.programs)))


@app.get("/reviews")
async def reviews():
    ctx = current_ctx.get()
    if "reviewer" not in ctx.roles:
        raise HTTPException(403, "reviewer role required")
    async with tenant_conn(ctx) as con:
        rows = await con.fetch(
            """SELECT r.review_id, r.query_id, r.reason, r.draft_md, r.max_classification, r.programs, r.created_at,
                      q.query, q.user_id, q.release_id
               FROM core.hitl_reviews r JOIN core.queries q USING (query_id)
               WHERE r.decision IS NULL ORDER BY r.created_at""")
    return {"reviews": [{**dict(r), "review_id": str(r["review_id"]), "query_id": str(r["query_id"]),
                         "created_at": r["created_at"].isoformat()} for r in rows if reviewer_can_open(r, ctx)]}


class Decision(BaseModel):
    decision: str            # approve | edit | reject
    edited_md: str | None = None


@app.post("/reviews/{review_id}/decide")
async def decide(review_id: str, d: Decision):
    rctx = current_ctx.get()
    if "reviewer" not in rctx.roles:
        raise HTTPException(403, "reviewer role required")
    if d.decision not in ("approve", "edit", "reject"):
        raise HTTPException(400, "decision must be approve, edit or reject")
    async with tenant_conn(rctx) as con:
        row = await con.fetchrow(
            """SELECT r.*, q.user_id AS asker, q.release_id, q.session_id, q.query FROM core.hitl_reviews r
               JOIN core.queries q USING (query_id) WHERE r.review_id=$1""", uuid.UUID(review_id))
        if not row:
            raise HTTPException(404, "review not found")
        if row["decision"]:
            raise HTTPException(409, "already decided")
        if not reviewer_can_open(row, rctx):
            raise HTTPException(403, "this draft cites material above your clearance")
        asker = await con.fetchrow("SELECT roles, clearance, programs FROM core.users WHERE tnt_id=$1 AND user_id=$2",
                                   rctx.tnt_id, row["asker"])
        await con.execute("UPDATE core.hitl_reviews SET decision=$2, edited_md=$3, reviewer_id=$4, decided_at=now() "
                          "WHERE review_id=$1", uuid.UUID(review_id), d.decision, d.edited_md, rctx.user_id)
    thread_id, query_id = row["thread_id"].rsplit(":", 1)
    ctx = RequestContext(tnt_id=rctx.tnt_id, user_id=row["asker"], release_id=row["release_id"],
                         session_id=str(row["session_id"]), query_id=query_id, thread_id=thread_id,
                         trace_id=rctx.trace_id, roles=list(asker["roles"]), clearance=asker["clearance"],
                         programs=list(asker["programs"] or []))
    config = {"configurable": {"thread_id": row["thread_id"]}, "recursion_limit": 40}
    snap = await app.state.graph.aget_state(config)
    old_run = snap.values.get("run_id")
    h = harness_for(ctx)
    HARNESS[old_run] = h                     # nodes look the harness up by the run id stored in state
    try:
        return await drive(h, Command(resume={"decision": d.decision, "edited_md": d.edited_md,
                                              "reviewer_id": rctx.user_id}), config)
    finally:
        HARNESS.pop(old_run, None)
        HARNESS.pop(ctx.run_id, None)


# ------------------------------------------------------------------ feedback loop (Stage 10)
class Feedback(BaseModel):
    query_id: str
    rating: int
    reason: str | None = None


@app.post("/feedback")
async def feedback(f: Feedback):
    ctx = current_ctx.get()
    r = app.state.redis
    if f.rating < 0:
        key = await r.get(f"cache:byq:{f.query_id}")
        if key:
            await r.delete(key)
    async with tenant_conn(ctx) as con:
        q = await con.fetchval("SELECT query FROM core.queries WHERE query_id=$1", uuid.UUID(f.query_id))
        if q:
            await con.execute("UPDATE vec.memory_long SET feedback=$3 WHERE tnt_id=$1 AND query=$2",
                              ctx.tnt_id, q, -1 if f.rating < 0 else 1)
    await app.state.tracer.emit("evaluations", {
        "eval_id": str(uuid.uuid4()), "query_id": f.query_id, "run_id": None, "evaluator": "user",
        "overall": 1.0 if f.rating > 0 else 0.0, "verdict": "pass" if f.rating > 0 else "fail", "rationale": f.reason,
        "created_at": time.time()})
    return {"ok": True}


@app.get("/health/sources")
async def sources():
    ctx = current_ctx.get()
    out = {}
    for s in ("retrieval", "jira", "web"):
        out[DISPLAY.get(s, s)] = await app.state.tools.state(ctx.tnt_id, s)
    if settings.llm_provider == "claude-plan":
        out["Claude subscription"] = "closed" if await app.state.redis.exists("claude:present") else "not connected"
    return out