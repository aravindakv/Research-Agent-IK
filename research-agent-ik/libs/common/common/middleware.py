"""Reads the context headers into a ContextVar; rejects internal calls without tenant or session."""
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .context import RequestContext, current_ctx

OPEN_PATHS = ("/healthz", "/readyz", "/admin/", "/docs", "/openapi.json")


class ContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path.startswith(OPEN_PATHS):
            return await call_next(request)
        try:
            ctx = RequestContext.from_headers(request.headers)
        except Exception:
            return JSONResponse({"error": "missing context headers"}, status_code=400)
        token = current_ctx.set(ctx)
        try:
            return await call_next(request)
        finally:
            current_ctx.reset(token)