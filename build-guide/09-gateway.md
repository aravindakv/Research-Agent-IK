# Step 9: Gateway: JWT, sessions, rate limits, breaker and id propagation

**Goal:** the only public entry point, built and tested against a stand-in orchestrator before the real one exists (requirements 2 and 3).

**Check:** `python build-guide/check.py 9`: login and refresh rotation, sessions per release, every id reaching the orchestrator, per-user rate limit, breaker giving a friendly 503.

## How it works

- **Login** (`/v1/auth/login`): bcrypt against `core.users`, then a 15-minute access JWT with tenant, roles, clearance and programs, and a 7-day refresh token. **Refresh** is one-time: the old token's id is deleted in Redis, so a stolen refresh token works at most once.
- **Session** (`/v1/sessions`): binds the conversation to one release and gives it a `thread_id`.
- **Query** (`/v1/query`): validates the length, applies two token buckets in a Redis Lua script (tenant: `core.tenants.rate_limit_rpm`, user: 10 a minute), creates `query_id` and the `core.queries` row, then calls the orchestrator with all context headers. Every query is tied to `tnt_id`, `user_id`, `release_id`, `query_id` and the query itself.
- **Fault tolerance:** a circuit breaker in Redis (`cb:gateway:orchestrator`) and a timeout around the orchestrator call. Failures return 503 with "The research service is temporarily unavailable…", and the query is marked failed.
- Also here, used in later steps: SSE progress (`/v1/queries/{id}/events`), feedback, the review proxy, the admin observability API and the Claude bridge endpoints (step 14).
- **Orchestrator stub** (port 8100): answers every question with a fixed text and echoes the headers it received, so the id propagation is visible.

## Do it

```bash
pip install -r services/gateway/requirements.txt
scripts/run_local.sh start gateway orchestrator-stub
TOKEN=$(curl -s localhost:8000/v1/auth/login -H 'content-type: application/json' \
  -d '{"tnt_id":"acme-motors","user_id":"alice","password":"pass"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
SID=$(curl -s localhost:8000/v1/sessions -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"release_id":"R25.2"}' | python -c 'import sys,json;print(json.load(sys.stdin)["session_id"])')
curl -s localhost:8000/v1/query -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d "{\"session_id\":\"$SID\",\"query\":\"status of RECO-2?\"}" | python -m json.tool
```

## Files

8 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 9 --write`.

| File | What it is |
|---|---|
| `services/gateway/requirements.txt` | pyjwt>=2.8 |
| `services/gateway/app/__init__.py` |  |
| `services/gateway/app/main.py` | gateway (port 8000): the only public entry point (Stage 5, requirements 2, 3, 7, 8). |
| `services/gateway/app/security.py` | JWT access/refresh tokens, Redis token-bucket rate limiting (Stage 5). |
| `services/orchestrator_stub/requirements.txt` |  |
| `services/orchestrator_stub/app/__init__.py` |  |
| `services/orchestrator_stub/app/main.py` | orchestrator-stub (port 8100): stands in for the orchestrator while you build the gateway (Stage 5). |
| `tests/integration/test_s09_gateway.py` | Step 9: gateway: JWT, refresh rotation, sessions, id propagation, rate limiting, orchestrator breaker. |

#### `services/gateway/requirements.txt`

````text
uvicorn[standard]>=0.30
pyjwt>=2.8
bcrypt>=4
sse-starlette>=2
````

#### `services/gateway/app/__init__.py`

````python

````

#### `services/gateway/app/main.py`

````python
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
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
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
````

#### `services/gateway/app/security.py`

````python
"""JWT access/refresh tokens, Redis token-bucket rate limiting (Stage 5)."""
from __future__ import annotations

import time
import uuid

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from common.settings import settings

ACCESS_TTL, REFRESH_TTL = 15 * 60, 7 * 86400
bearer = HTTPBearer(auto_error=False)


def issue(user: dict, typ: str = "access") -> tuple[str, str]:
    now = int(time.time())
    jti = uuid.uuid4().hex
    claims = {"sub": user["user_id"], "tnt": user["tnt_id"], "roles": list(user["roles"]),
              "clearance": user.get("clearance", "internal"), "programs": list(user.get("programs") or []),
              "typ": typ, "iat": now, "exp": now + (ACCESS_TTL if typ == "access" else REFRESH_TTL), "jti": jti}
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256"), jti


def decode(token: str, typ: str = "access") -> dict:
    try:
        c = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "token expired")
    except jwt.PyJWTError:
        raise HTTPException(401, "invalid token")
    if c.get("typ") != typ:
        raise HTTPException(401, "wrong token type")
    return c


async def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    if not cred:
        raise HTTPException(401, "missing bearer token")
    return decode(cred.credentials)


# Token bucket: KEYS[1]=bucket, ARGV = capacity, refill per second, now (s), cost. Returns {allowed, retry_after_ms}.
TOKEN_BUCKET = """
local cap, rate, now, cost = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
local b = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens, ts = tonumber(b[1]) or cap, tonumber(b[2]) or now
tokens = math.min(cap, tokens + (now - ts) * rate)
local allowed = 0
local retry = 0
if tokens >= cost then tokens = tokens - cost; allowed = 1 else retry = math.ceil((cost - tokens) / rate * 1000) end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) + 60)
return {allowed, retry}
"""


class RateLimiter:
    def __init__(self, redis):
        self.script = redis.register_script(TOKEN_BUCKET)

    async def check(self, key: str, per_minute: int, burst: int | None = None) -> int:
        """Returns 0 if allowed, else milliseconds to wait."""
        allowed, retry = await self.script(keys=[f"rl:{key}"],
                                           args=[burst or per_minute, per_minute / 60.0, time.time(), 1])
        return 0 if int(allowed) else int(retry)
````

#### `services/orchestrator_stub/requirements.txt`

````text
fastapi>=0.110
uvicorn[standard]>=0.30
````

#### `services/orchestrator_stub/app/__init__.py`

````python

````

#### `services/orchestrator_stub/app/main.py`

````python
"""orchestrator-stub (port 8100): stands in for the orchestrator while you build the gateway (Stage 5).

Echoes the context headers it received so you can test session_id / query_id propagation, and lets you
simulate a slow or failing orchestrator: query text "__slow__" sleeps 80 s, "__fail__" returns HTTP 500.
"""
import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

app = FastAPI(title="orchestrator-stub")


class RunReq(BaseModel):
    query: str


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.post("/run")
async def run(req: RunReq, request: Request):
    if "__fail__" in req.query:
        return JSONResponse({"detail": "boom"}, status_code=500)
    if "__slow__" in req.query:
        await asyncio.sleep(80)
    h = {k: v for k, v in request.headers.items() if k.lower().startswith("x-")}
    return {"query_id": h.get("x-query-id"), "run_id": h.get("x-run-id"), "trace_id": h.get("x-trace-id"),
            "status": "answered", "answer_md": f"stub answer to: {req.query}", "citations": [], "notes": [],
            "degraded_sources": [], "echo_headers": h}


@app.get("/health/sources")
async def sources():
    return {"Jira": "closed", "the document index": "closed", "web search": "closed"}


@app.post("/feedback")
async def feedback():
    return {"ok": True}
````

#### `tests/integration/test_s09_gateway.py`

````python
"""Step 9: gateway: JWT, refresh rotation, sessions, id propagation, rate limiting, orchestrator breaker.
Works with the orchestrator stub (step 9) and with the real orchestrator (step 10 on)."""
import time

import httpx

from conftest import GATEWAY


def test_login_and_bad_credentials():
    assert httpx.post(GATEWAY + "/v1/auth/login", json={"tnt_id": "acme-motors", "user_id": "alice",
                                                        "password": "nope"}).status_code == 401
    assert httpx.get(GATEWAY + "/v1/releases", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_refresh_rotation(client):
    c = client("alice")
    rt = c.login["refresh_token"]
    r1 = httpx.post(GATEWAY + "/v1/auth/refresh", json={"refresh_token": rt})
    assert r1.status_code == 200 and r1.json()["access_token"]
    assert httpx.post(GATEWAY + "/v1/auth/refresh", json={"refresh_token": rt}).status_code == 401   # reuse rejected


def test_session_requires_known_release(client):
    c = client("alice")
    assert c.post("/v1/sessions", {"release_id": "Z1.0"}).status_code == 404    # other tenant's release


def test_rate_limit_per_user(client, r):
    c = client("bob")
    codes = []
    for _ in range(12):
        codes.append(c.ask("What is the status of OTA-NEXT delta updates?")[0])
    assert 429 in codes and codes[0] == 200


def test_orchestrator_breaker_open_gives_friendly_503(client, r):
    c = client("alice")
    r.set("cb:gateway:orchestrator:open", time.time())
    code, out = c.ask("What is the status of RECO-2?")
    assert code == 503 and "temporarily unavailable" in out["answer_md"]


def test_ids_reach_the_orchestrator(client):
    code, out = client("alice").ask("What is the status of RECO-2?")
    assert code == 200 and out["query_id"] and out["session_id"]
    if "echo_headers" in out:                                  # the stub echoes what it received
        h = out["echo_headers"]
        assert h["x-tenant-id"] == "acme-motors" and h["x-user-id"] == "alice" and h["x-release-id"]
        assert h["x-query-id"] == out["query_id"] and h["x-session-id"] == out["session_id"]
````

## Check

```bash
python build-guide/check.py 9
```

Expected: `pytest tests/integration/test_s09_gateway.py: 6 passed`.

---

[← Step 8: Observability writer](08-observability-writer.md) · [Step 10: Orchestrator: the LangGraph research graph →](10-orchestrator.md)
