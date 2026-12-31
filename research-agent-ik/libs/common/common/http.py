"""HTTP client that forwards the request context to the next service."""
import httpx

from .context import current_ctx


class ServiceClient:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self._c = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def post(self, path: str, json: dict, span_id: str | None = None, timeout: float | None = None):
        ctx = current_ctx.get()
        headers = ctx.to_headers() if ctx else {}
        if span_id:
            headers["X-Parent-Span-Id"] = span_id
        r = await self._c.post(path, json=json, headers=headers, timeout=timeout or self._c.timeout)
        r.raise_for_status()
        return r.json()

    async def aclose(self):
        await self._c.aclose()