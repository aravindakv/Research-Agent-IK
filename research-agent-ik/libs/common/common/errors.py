"""Typed upstream errors and the plain-language messages users see (requirement 7)."""


class UpstreamError(Exception):
    code = "upstream_error"

    def __init__(self, source: str, detail: str = ""):
        self.source, self.detail = source, detail
        super().__init__(f"{source}: {self.code} {detail}")


class SourceDown(UpstreamError):
    code = "source_down"


class SourceTimeout(UpstreamError):
    code = "source_timeout"


class SourceAuth(UpstreamError):
    code = "source_auth"


class CircuitOpen(UpstreamError):
    code = "circuit_open"


class RateLimited(UpstreamError):
    code = "rate_limited"


DISPLAY = {"jira": "Jira", "wiki": "the wiki", "meetings": "meeting notes", "products": "the product catalog",
           "retrieval": "the document index", "llm": "the language model", "web": "web search",
           "orchestrator": "the research service"}

OVERRIDES: dict[str, str] = {}   # per-tenant text from core.source_registry.friendly_down_msg, loaded at start-up


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def friendly(err: Exception) -> str:
    if isinstance(err, UpstreamError):
        if err.code in ("source_down", "circuit_open") and err.source in OVERRIDES:
            return OVERRIDES[err.source]
        name = DISPLAY.get(err.source, err.source)
        if err.source == "web" and err.code in ("source_down", "source_timeout", "circuit_open"):
            return "Web search is unavailable right now, so this answer uses internal sources only."
        return {
            "source_down": f"{_cap(name)} is down right now, so I couldn't check it.",
            "source_timeout": f"{_cap(name)} is not responding (timed out).",
            "circuit_open": f"{_cap(name)} has been failing repeatedly, so I'm skipping it for a minute.",
            "source_auth": f"I don't have access to {name} at the moment (authorisation failed).",
            "rate_limited": f"{_cap(name)} is rate-limiting us; try again shortly.",
        }.get(err.code, f"{_cap(name)} returned an error.")
    return "Something went wrong on our side."