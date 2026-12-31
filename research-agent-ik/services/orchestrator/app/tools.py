"""Tool client used by the act node: retrieval, live Jira, web search (Stages 4 and 6).

Each call: per-tenant circuit breaker (shared in Redis) -> timeout -> typed error -> obs.tool_calls row.
"""
from __future__ import annotations

import time
import uuid

import httpx
from common.breaker import RedisBreaker
from common.context import current_ctx
from common.errors import (
    CircuitOpen,
    SourceAuth,
    SourceDown,
    SourceTimeout,
    UpstreamError,
)
from common.obs.tracer import Tracer
from common.settings import settings

ROUTES = {  # tool -> (base url setting, path, source name used in friendly errors, timeout s)
    "search": ("retrieval_url", "/search", "retrieval", 8.0),
    "jira_search": ("tools_url", "/tools/jira_search", "jira", 6.0),
    "jira_get": ("tools_url", "/tools/jira_get", "jira", 6.0),
    "web_search": ("websearch_url", "/search", "web", 12.0),
}


class ToolClient:
    def __init__(self, redis, tracer: Tracer, http: httpx.AsyncClient | None = None):
        self.r, self.tracer = redis, tracer
        self.http = http or httpx.AsyncClient()

    def breaker(self, tnt: str, source: str) -> RedisBreaker:
        return RedisBreaker(self.r, f"{tnt}:{source}")

    async def state(self, tnt: str, source: str) -> str:
        return await self.breaker(tnt, source).state()

    async def call(self, tool: str, args: dict) -> dict:
        ctx = current_ctx.get()
        base, path, source, timeout = ROUTES[tool]
        br = self.breaker(ctx.tnt_id, source)
        t0, status, err_code, count = time.perf_counter(), "ok", None, 0
        async with self.tracer.span(f"tool.{tool}", kind="client", source=source) as sp:
            try:
                await br.before()
                headers = ctx.to_headers() | {"X-Parent-Span-Id": sp.span_id}
                try:
                    r = await self.http.post(getattr(settings, base) + path, json=args, headers=headers, timeout=timeout)
                except httpx.TimeoutException:
                    raise SourceTimeout(source)
                except httpx.HTTPError as e:
                    raise SourceDown(source, str(e))
                if r.status_code in (401, 403):
                    raise SourceAuth(source)
                if r.status_code == 400:                         # bad arguments are our fault, not the source's
                    status, err_code = "bad_request", "bad_request"
                    return {"items": [], "hits": [], "error": r.json()}
                if r.status_code >= 500:
                    raise SourceDown(source, f"HTTP {r.status_code}")
                r.raise_for_status()
                data = r.json()
                count = len(data.get("items") or data.get("hits") or [])
                await br.success()
                return data
            except CircuitOpen as e:
                status, err_code = "skipped", e.code
                raise
            except UpstreamError as e:
                status, err_code = "error", e.code
                await br.failure()
                raise
            finally:
                await self.tracer.emit("tool_calls", {
                    "call_id": str(uuid.uuid4()), "span_id": sp.span_id, "run_id": ctx.run_id, "tnt_id": ctx.tnt_id, "tool": tool,
                    "args": args, "status": status, "error_code": err_code, "result_count": count,
                    "latency_ms": int((time.perf_counter() - t0) * 1000), "created_at": time.time()})