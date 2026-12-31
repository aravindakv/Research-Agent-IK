"""Tracer: spans and observability rows pushed to a Redis Stream, written to Postgres by obs-writer (Stage 9).

The write path never blocks or fails a request: if Redis is down, events are dropped and counted.
"""
import contextlib
import json
import time
import uuid
from contextvars import ContextVar

from ..context import current_ctx

_span: ContextVar[str | None] = ContextVar("span", default=None)
STREAM = "obs:events"


class Tracer:
    def __init__(self, redis, service: str):
        self.r, self.service, self.dropped = redis, service, 0

    async def emit(self, table: str, row: dict):
        try:
            await self.r.xadd(STREAM, {"t": table, "row": json.dumps(row, default=str)}, maxlen=500_000)
        except Exception:
            self.dropped += 1

    @contextlib.asynccontextmanager
    async def span(self, name: str, kind: str = "internal", **attrs):
        ctx = current_ctx.get()
        sid = uuid.uuid4().hex[:16]
        parent = _span.get() or (ctx.parent_span_id if ctx else None)
        tok = _span.set(sid)
        t0, status = time.time(), "ok"
        holder = type("Span", (), {"span_id": sid, "attrs": attrs})
        try:
            yield holder
        except Exception as e:
            status = "error"
            attrs["error"] = f"{type(e).__name__}: {e}"[:500]
            raise
        finally:
            _span.reset(tok)
            t1 = time.time()
            await self.emit("spans", {
                "span_id": sid, "tnt_id": ctx.tnt_id if ctx else None, "trace_id": ctx.trace_id if ctx else None, "parent_span_id": parent,
                "run_id": ctx.run_id if ctx else None, "service": self.service, "name": name, "kind": kind, "status": status,
                "attrs": attrs, "started_at": t0, "ended_at": t1, "duration_ms": int((t1 - t0) * 1000)})

    @staticmethod
    def current_span() -> str | None:
        return _span.get()