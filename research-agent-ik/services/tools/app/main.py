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