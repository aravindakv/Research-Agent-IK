"""Web search providers behind one interface (Stage 12). FixtureProvider is offline and used by the tests."""
import json
import re
from pathlib import Path

import httpx

from common.settings import settings


class FixtureProvider:
    """Reads tests/fixtures/web/*.json: {"url", "title", "content", "keywords": [...]}; ranks by keyword overlap."""

    def __init__(self, folder: str):
        self.items = [json.loads(p.read_text()) for p in sorted(Path(folder).glob("*.json"))] if Path(folder).exists() else []

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        words = set(re.findall(r"[a-z0-9/.]+", query.lower()))
        scored = []
        for it in self.items:
            kws = {k.lower() for k in it.get("keywords", [])}
            s = len(words & kws) + sum(1 for w in words if len(w) > 3 and w in it["content"].lower()) * 0.1
            if s >= 1:
                scored.append((s, it))
        return [it for _, it in sorted(scored, key=lambda x: -x[0])[:max_results]]


class TavilyProvider:
    def __init__(self, key: str):
        self.key = key

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        async with httpx.AsyncClient(timeout=15) as http:
            r = await http.post("https://api.tavily.com/search", json={
                "api_key": self.key, "query": query, "max_results": max_results,
                "search_depth": "basic", "include_raw_content": True})
            r.raise_for_status()
        return [{"url": x["url"], "title": x.get("title", ""), "content": x.get("raw_content") or x.get("content", "")}
                for x in r.json().get("results", [])]


def get_web_provider():
    if settings.web_provider == "tavily" and settings.tavily_api_key:
        return TavilyProvider(settings.tavily_api_key)
    return FixtureProvider(settings.web_fixtures)