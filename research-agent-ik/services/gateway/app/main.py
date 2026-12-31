"""gateway (port 8000): the only public entry point (Stage 5, requirements 2, 3, 7, 8).

JWT login/refresh, sessions per release, per-tenant and per-user rate limits, circuit breaker and timeout to
the orchestrator, context headers (tnt_id, user_id, release_id, query_id, session_id, trace_id) on every hop,
SSE progress, feedback, human-review proxy and the admin observability API.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager

import bcrypt
import httpx
import redis.asyncio as aioredis
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from common.breaker import RedisBreaker
from common.context import RequestContext, service_ctx
from common.db import close_pool, init_pool, tenant_conn
from common.errors import CircuitOpen
from common.settings import settings

from .security import RateLimiter, current_user, decode, issue

DOWN = "The research service is temporarily unavailable. Please try again in a minute."


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True,
                                       socket_timeout=None)   # waits for Claude take longer than the 5 s default of redis-py 8
    app.state.rl = RateLimiter(app.state.redis)
    app.state.http = httpx.AsyncClient(base_url=settings.orchestrator_url)
    await init_pool(settings.database_url)
    yield
    await app.state.http.aclose()
    await close_pool()
    await app.state.redis.aclose()

app = FastAPI(title="research-agent-ik gateway", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8501"], allow_methods=["*"], allow_headers=["*"])


def ctx_of(u: dict, release_id: str, session_id: str, thread_id: str | None = None, query_id: str | None = None):
    return RequestContext(tnt_id=u["tnt"], user_id=u["sub"], release_id=release_id, session_id=session_id,
                          thread_id=thread_id or session_id, query_id=query_id or str(uuid.uuid4()),
                          roles=u["roles"], clearance=u.get("clearance", "internal"), programs=u.get("programs", []))


def require(u: dict, role: str):
    if role not in u["roles"]:
        raise HTTPException(403, f"{role} role required")


async def orch(method: str, path: str, ctx: RequestContext, body: dict | None = None, timeout: float = 10):
    br = RedisBreaker(app.state.redis, "gateway:orchestrator")
    try:
        await br.before()
    except CircuitOpen:
        raise HTTPException(503, DOWN)
    try:
        r = await app.state.http.request(method, path, json=body, headers=ctx.to_headers(), timeout=timeout)
    except (httpx.TimeoutException, httpx.TransportError):
        await br.failure()
        raise HTTPException(503, DOWN)
    if r.status_code >= 500:
        await br.failure()
        raise HTTPException(503, DOWN)
    await br.success()
    if r.status_code >= 400:
        raise HTTPException(r.status_code, r.json().get("detail", "request failed"))
    return r.json()


# ------------------------------------------------------------------ auth
class Login(BaseModel):
    tnt_id: str
    user_id: str | None = None
    email: str | None = None
    password: str
    release_id: str | None = None


@app.post("/v1/auth/login")
async def login(req: Login):
    sctx = service_ctx(req.tnt_id, "gateway")
    async with tenant_conn(sctx) as con:
        u = await con.fetchrow("SELECT tnt_id, user_id, email, password_hash, roles, clearance, programs FROM core.users "
                               "WHERE tnt_id=$1 AND (user_id=$2 OR email=$3)", req.tnt_id, req.user_id, req.email)
        rels = [r["release_id"] for r in await con.fetch(
            "SELECT release_id FROM core.releases WHERE tnt_id=$1 AND status='active' ORDER BY released_at DESC", req.tnt_id)]
    if not u or not bcrypt.checkpw(req.password.encode(), u["password_hash"].encode()):
        raise HTTPException(401, "invalid credentials")
    user = dict(u)
    access, _ = issue(user)
    refresh, jti = issue(user, "refresh")
    await app.state.redis.set(f"refresh:{jti}", user["user_id"], ex=7 * 86400)
    return {"access_token": access, "refresh_token": refresh, "user_id": user["user_id"], "roles": user["roles"],
            "releases": rels}


class Refresh(BaseModel):
    refresh_token: str


@app.post("/v1/auth/refresh")
async def refresh(req: Refresh):
    c = decode(req.refresh_token, "refresh")
    if not await app.state.redis.delete(f"refresh:{c['jti']}"):        # one-time use: rotation
        raise HTTPException(401, "refresh token already used")
    user = {"user_id": c["sub"], "tnt_id": c["tnt"], "roles": c["roles"], "clearance": c["clearance"],
            "programs": c["programs"]}
    access, _ = issue(user)
    new, jti = issue(user, "refresh")
    await app.state.redis.set(f"refresh:{jti}", user["user_id"], ex=7 * 86400)
    return {"access_token": access, "refresh_token": new}


@app.get("/v1/releases")
async def releases(u=Depends(current_user)):
    async with tenant_conn(service_ctx(u["tnt"], "gateway")) as con:
        rows = await con.fetch("SELECT release_id, name, status, released_at FROM core.releases WHERE tnt_id=$1 "
                               "ORDER BY released_at DESC", u["tnt"])
    return {"releases": [dict(r) | {"released_at": str(r["released_at"])} for r in rows]}


# ------------------------------------------------------------------ sessions and queries
class NewSession(BaseModel):
    release_id: str


@app.post("/v1/sessions")
async def new_session(req: NewSession, u=Depends(current_user)):
    sid = uuid.uuid4()
    ctx = ctx_of(u, req.release_id, str(sid))
    async with tenant_conn(ctx) as con:
        ok = await con.fetchval("SELECT 1 FROM core.releases WHERE tnt_id=$1 AND release_id=$2", u["tnt"], req.release_id)
        if not ok:
            raise HTTPException(404, "unknown release for this tenant")
        await con.execute("INSERT INTO core.sessions (session_id, tnt_id, user_id, release_id, thread_id, last_seen_at) "
                          "VALUES ($1,$2,$3,$4,$5, now())", sid, u["tnt"], u["sub"], req.release_id, f"th-{sid.hex[:12]}")
    return {"session_id": str(sid), "thread_id": f"th-{sid.hex[:12]}", "release_id": req.release_id}


class Query(BaseModel):
    session_id: str
    query: str


async def limits(u: dict) -> tuple[int, int]:
    key = f"tenant_rpm:{u['tnt']}"
    v = await app.state.redis.get(key)
    if v is None:
        async with tenant_conn(service_ctx(u["tnt"], "gateway")) as con:
            v = await con.fetchval("SELECT rate_limit_rpm FROM core.tenants WHERE tnt_id=$1", u["tnt"]) or 60
        await app.state.redis.set(key, v, ex=300)
    return int(v), 10                      # tenant rpm, per-user rpm


@app.post("/v1/query")
async def query(req: Query, u=Depends(current_user)):
    if not req.query.strip() or len(req.query) > 4000:
        raise HTTPException(422, "query must be 1-4000 characters")
    tenant_rpm, user_rpm = await limits(u)
    for key, rpm in ((f"t:{u['tnt']}", tenant_rpm), (f"u:{u['tnt']}:{u['sub']}", user_rpm)):
        wait = await app.state.rl.check(key, rpm)
        if wait:
            return JSONResponse({"detail": "You're sending questions faster than allowed. Please wait a moment."},
                                status_code=429, headers={"Retry-After": str(max(1, wait // 1000))})
    async with tenant_conn(ctx_of(u, "_", req.session_id)) as con:
        s = await con.fetchrow("SELECT release_id, thread_id FROM core.sessions WHERE session_id=$1 AND user_id=$2",
                               uuid.UUID(req.session_id), u["sub"])
        if not s:
            raise HTTPException(404, "session not found")
        ctx = ctx_of(u, s["release_id"], req.session_id, s["thread_id"])
        await con.execute("INSERT INTO core.queries (query_id, tnt_id, user_id, release_id, session_id, query, status) "
                          "VALUES ($1,$2,$3,$4,$5,$6,'running')", uuid.UUID(ctx.query_id), ctx.tnt_id, ctx.user_id,
                          ctx.release_id, uuid.UUID(req.session_id), req.query)
        await con.execute("UPDATE core.sessions SET last_seen_at=now() WHERE session_id=$1", uuid.UUID(req.session_id))
    try:
        out = await orch("POST", "/run", ctx, {"query": req.query}, timeout=settings.deadline() + 20)
    except HTTPException as e:
        async with tenant_conn(ctx) as con:
            await con.execute("UPDATE core.queries SET status='failed', completed_at=now() WHERE query_id=$1",
                              uuid.UUID(ctx.query_id))
        if e.status_code == 503:
            return JSONResponse({"query_id": ctx.query_id, "status": "failed", "answer_md": DOWN, "citations": [],
                                 "notes": ["orchestrator_unavailable"]}, status_code=503)
        raise
    return out | {"session_id": req.session_id, "release_id": ctx.release_id}


@app.get("/v1/queries/{query_id}")
async def get_query(query_id: str, u=Depends(current_user)):
    async with tenant_conn(ctx_of(u, "_", "_")) as con:
        q = await con.fetchrow("SELECT * FROM core.queries WHERE query_id=$1", uuid.UUID(query_id))
        if not q:
            raise HTTPException(404, "not found")
        a = await con.fetchrow("SELECT * FROM core.answers WHERE query_id=$1", uuid.UUID(query_id))
        cits = await con.fetch("SELECT marker, doc_id, source, title, snippet, url, release_id FROM core.citations "
                               "WHERE answer_id=$1 ORDER BY marker", a["answer_id"]) if a else []
    return {"query_id": query_id, "query": q["query"], "status": q["status"], "release_id": q["release_id"],
            "answer_md": a["body_md"] if a else None, "confidence": a["confidence"] if a else None,
            "citations": [dict(c) for c in cits]}


@app.get("/v1/queries/{query_id}/events")
async def events(query_id: str, request: Request, u=Depends(current_user)):
    async with tenant_conn(ctx_of(u, "_", "_")) as con:
        if not await con.fetchval("SELECT 1 FROM core.queries WHERE query_id=$1", uuid.UUID(query_id)):
            raise HTTPException(404, "not found")
    key = f"progress:{query_id}"

    async def gen():
        sent = 0
        for _ in range(240):                                   # up to two minutes
            if await request.is_disconnected():
                return
            items = await app.state.redis.lrange(key, sent, -1)
            for it in items:
                sent += 1
                yield {"event": "progress", "data": it}
                if json.loads(it)["node"] in ("done", "failed", "awaiting_review"):
                    return
            await asyncio.sleep(0.5)
    return EventSourceResponse(gen())


class FeedbackReq(BaseModel):
    query_id: str
    rating: int
    reason: str | None = None
    comment: str | None = None


@app.post("/v1/feedback")
async def feedback(req: FeedbackReq, u=Depends(current_user)):
    if req.rating not in (-1, 1):
        raise HTTPException(422, "rating must be 1 or -1")
    ctx = ctx_of(u, "_", "_")
    async with tenant_conn(ctx) as con:
        q = await con.fetchrow("SELECT release_id, session_id FROM core.queries WHERE query_id=$1", uuid.UUID(req.query_id))
        if not q:
            raise HTTPException(404, "not found")
        await con.execute("INSERT INTO core.feedback (query_id, user_id, rating, reason, comment) VALUES ($1,$2,$3,$4,$5)",
                          uuid.UUID(req.query_id), u["sub"], req.rating, req.reason, req.comment)
    ctx = ctx_of(u, q["release_id"], str(q["session_id"]))
    await orch("POST", "/feedback", ctx, {"query_id": req.query_id, "rating": req.rating, "reason": req.reason})
    return {"ok": True}


# ------------------------------------------------------------------ human review
@app.get("/v1/reviews")
async def reviews(u=Depends(current_user)):
    require(u, "reviewer")
    return await orch("GET", "/reviews", ctx_of(u, "_", "_"))


class DecisionReq(BaseModel):
    decision: str
    edited_md: str | None = None


@app.post("/v1/reviews/{review_id}/decision")
async def decide(review_id: str, req: DecisionReq, u=Depends(current_user)):
    require(u, "reviewer")
    return await orch("POST", f"/reviews/{review_id}/decide", ctx_of(u, "_", "_"), req.model_dump(), timeout=settings.deadline() + 20)


# ------------------------------------------------------------------ Claude subscription bridge
# The host program bridge/claude_bridge.py fetches questions here and brings replies back. It opens no port
# itself and needs BRIDGE_KEY; it never sees user tokens, and the services never see the Claude login.
BRIDGE_WAITING, BRIDGE_PRESENT, BRIDGE_REPLY = "claude:waiting", "claude:present", "claude:reply:"


def bridge_auth(request: Request):
    import hmac
    got = request.headers.get("authorization", "")
    if settings.llm_provider != "claude-plan" or len(settings.bridge_key) < 24 or \
            not hmac.compare_digest(got.encode(), f"Bearer {settings.bridge_key}".encode()):
        raise HTTPException(401, "wrong bridge key")


@app.post("/v1/bridge/next", dependencies=[Depends(bridge_auth)])
async def bridge_next(wait: int = 20):
    r = app.state.redis
    await r.set(BRIDGE_PRESENT, 1, ex=min(wait, 25) + 5)          # "connected" while the bridge keeps asking
    deadline = asyncio.get_running_loop().time() + min(wait, 25)
    while (left := deadline - asyncio.get_running_loop().time()) > 0:
        got = await r.blpop([BRIDGE_WAITING], timeout=max(1, int(left)))
        if not got:
            continue
        q = json.loads(got[1])
        if q["expires"] > __import__("time").time() + 1:   # nobody waits for an expired question
            return {"question": q}
    return {"question": None}


@app.post("/v1/bridge/replies/{question_id}", dependencies=[Depends(bridge_auth)])
async def bridge_reply(question_id: str, reply: dict):
    uuid.UUID(question_id)
    key = BRIDGE_REPLY + question_id
    p = app.state.redis.pipeline()
    p.rpush(key, json.dumps(reply))
    p.expire(key, 120)
    await p.execute()
    return {"accepted": True}


# ------------------------------------------------------------------ health and admin observability
@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/v1/health")
async def health(u=Depends(current_user)):
    try:
        return {"gateway": "ok", "sources": await orch("GET", "/health/sources", ctx_of(u, "_", "_"))}
    except HTTPException:
        return {"gateway": "ok", "sources": {"the research service": "down"}}


def jsonable(rows):
    out = []
    for r in rows:
        d = {}
        for k, v in dict(r).items():
            d[k] = str(v) if isinstance(v, uuid.UUID) else (v.isoformat() if hasattr(v, "isoformat") else
                                                            (float(v) if v.__class__.__name__ == "Decimal" else v))
        out.append(d)
    return out


@app.get("/v1/admin/obs/runs")
async def runs(limit: int = 50, status: str | None = None, u=Depends(current_user)):
    require(u, "admin")
    async with tenant_conn(ctx_of(u, "_", "_")) as con:
        rows = await con.fetch("SELECT * FROM obs.v_run_summary WHERE ($1::text IS NULL OR status=$1) "
                               "ORDER BY started_at DESC LIMIT $2", status, min(limit, 500))
    return {"runs": jsonable(rows)}


@app.get("/v1/admin/obs/runs/{run_id}")
async def run_detail(run_id: str, u=Depends(current_user)):
    require(u, "admin")
    rid = uuid.UUID(run_id)
    async with tenant_conn(ctx_of(u, "_", "_")) as con:
        run = await con.fetchrow("SELECT * FROM obs.runs WHERE run_id=$1", rid)
        if not run:
            raise HTTPException(404, "not found")
        out = {"run": jsonable([run])[0]}
        for name, sql in {
            "spans": "SELECT span_id, parent_span_id, service, name, kind, status, duration_ms, attrs FROM obs.spans "
                     "WHERE trace_id=$1 ORDER BY started_at",
            "llm_calls": "SELECT node, model, prompt_tokens, completion_tokens, cost_usd, latency_ms FROM obs.llm_calls "
                         "WHERE run_id=$1 ORDER BY created_at",
            "tool_calls": "SELECT tool, status, error_code, result_count, latency_ms, args FROM obs.tool_calls "
                          "WHERE run_id=$1 ORDER BY created_at",
            "evaluations": "SELECT evaluator, overall, faithfulness, relevance, completeness, citation_precision, verdict "
                           "FROM obs.evaluations WHERE run_id=$1",
            "guardrails": "SELECT stage, rule, action, detail FROM obs.guardrail_events WHERE run_id=$1 ORDER BY created_at",
            "checkpoints": "SELECT checkpoint_id, node, step, state_digest FROM obs.checkpoints WHERE run_id=$1 ORDER BY step",
        }.items():
            args = (run["trace_id"],) if name == "spans" else (rid,)
            out[name] = jsonable(await con.fetch(sql, *args))
    for k in ("spans", "tool_calls", "guardrails", "checkpoints"):
        for r in out[k]:
            for f in ("attrs", "args", "detail", "state_digest"):
                if isinstance(r.get(f), str):
                    r[f] = json.loads(r[f])
    return out


@app.get("/v1/admin/obs/summary")
async def summary(u=Depends(current_user)):
    require(u, "admin")
    async with tenant_conn(ctx_of(u, "_", "_")) as con:
        daily = await con.fetch("SELECT * FROM obs.v_tenant_daily ORDER BY day DESC LIMIT 14")
        tools = await con.fetch("SELECT * FROM obs.v_tool_health ORDER BY hour DESC LIMIT 50")
        alerts = await con.fetch("SELECT rule, detail, status, created_at FROM obs.alerts WHERE status='open' "
                                 "ORDER BY created_at DESC LIMIT 20")
    return {"daily": jsonable(daily), "tools": jsonable(tools), "alerts": jsonable(alerts)}