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