"""Request context carried across every service as HTTP headers (requirement 3)."""
import uuid
from contextvars import ContextVar

from pydantic import BaseModel, Field

HEADERS = {"tnt_id": "X-Tenant-Id", "user_id": "X-User-Id", "release_id": "X-Release-Id",
           "query_id": "X-Query-Id", "session_id": "X-Session-Id", "thread_id": "X-Thread-Id",
           "run_id": "X-Run-Id", "trace_id": "X-Trace-Id", "parent_span_id": "X-Parent-Span-Id",
           "roles": "X-Roles", "clearance": "X-Clearance", "programs": "X-Programs"}


class RequestContext(BaseModel):
    tnt_id: str
    user_id: str
    release_id: str
    session_id: str
    query_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    thread_id: str | None = None
    run_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    trace_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    parent_span_id: str | None = None
    roles: list[str] = []
    clearance: str = "internal"          # public | internal | confidential | restricted
    programs: list[str] = []            # OEM programs the user is staffed on, e.g. ["audi-q6"]

    def to_headers(self) -> dict[str, str]:
        out = {}
        for k, h in HEADERS.items():
            v = getattr(self, k)
            if v:
                out[h] = ",".join(v) if isinstance(v, list) else str(v)
        return out

    @classmethod
    def from_headers(cls, h) -> "RequestContext":
        d = {k: h.get(v) for k, v in HEADERS.items() if h.get(v)}
        for k in ("roles", "programs"):
            if k in d:
                d[k] = [x for x in d[k].split(",") if x]
        return cls(**d)


current_ctx: ContextVar[RequestContext | None] = ContextVar("current_ctx", default=None)


def service_ctx(tnt_id: str, service: str, release_id: str = "_service") -> RequestContext:
    """Context for background work done on behalf of a tenant (ingestion workers, aggregators)."""
    return RequestContext(tnt_id=tnt_id, user_id=f"svc:{service}", release_id=release_id,
                          session_id="service", roles=["service"])