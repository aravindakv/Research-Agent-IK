"""The single choke point for every LLM call (doc section 2, "One wrapper for every call").

Routing/downgrade -> budget check -> provider call with retries -> JSON parse (one repair retry)
-> record cost and latency -> hand the record to an observer (obs.llm_calls in the services).
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Awaitable, Callable

from .budget import Budget, CallRecord
from .prompts import EFFORT, SCHEMAS
from .providers import Provider, ProviderError

# Node -> (model, max_tokens). Mirrors the "Which model does what" table.
ROUTES = {
    "input_guard": ("gpt-4o-mini", 80),
    "plan": ("gpt-4o-mini", 500),
    "observe": ("gpt-4o-mini", 200),
    "synthesize": ("gpt-4o", 1200),
    "ground": ("gpt-4o-mini", 60),        # per claim; multiplied by claim count
    "judge": ("gpt-4o", 400),
    "web_gate": ("gpt-4o-mini", 40),
}
# Claude (subscription through Claude Code, or API key): Haiku for the small jobs, Sonnet to write and judge.
CLAUDE_ROUTES = {
    "input_guard": ("claude-haiku-5-5", 200),
    "plan": ("claude-haiku-5-5", 800),
    "observe": ("claude-haiku-5-5", 400),
    "synthesize": ("claude-sonnet-5-6", 2000),
    "ground": ("claude-haiku-5-5", 120),
    "judge": ("claude-sonnet-5-6", 800),
    "web_gate": ("claude-haiku-5-5", 100),
}
ROUTE_SETS = {"openai": ROUTES, "claude": CLAUDE_ROUTES}


class LLMError(Exception):
    pass


class LLM:
    def __init__(self, provider: Provider, budget: Budget, *, timeout: float = 20.0, retries: int = 2,
                 on_call: Callable[[CallRecord], Awaitable[None]] | None = None,
                 model_override: dict[str, str] | None = None, routes: dict | None = None):
        self.p, self.budget, self.timeout, self.retries = provider, budget, timeout, retries
        self.routes = routes or ROUTES
        self.on_call = on_call
        self.model_override = model_override or {}     # e.g. {"*": "llama3.1:8b"} for the offline profile

    def route(self, node: str) -> tuple[str, int]:
        model, max_tokens = self.routes.get(node, next(iter(self.routes.values())))
        model = self.model_override.get(node, self.model_override.get("*", model))
        return model, max_tokens

    async def json(self, node: str, system: str, user: str, *, max_tokens: int | None = None) -> dict:
        model, default_max = self.route(node)
        model = self.budget.pick_model(node, model)                      # 1 routing / downgrade
        max_tokens = max_tokens or default_max
        await self.budget.check(node, est_tokens=len(system + user) // 4 + max_tokens)   # 2 refuse early
        timeout = min(self.timeout, max(1.0, self.budget.remaining_s() - 1))

        last_err: Exception | None = None
        for attempt in range(self.retries + 1):                           # 3 retries with jitter
            t0 = time.perf_counter()
            try:
                r = await asyncio.wait_for(self.p.chat(
                    model=model, system=system, user=user, max_tokens=max_tokens,
                    temperature=0.0, timeout=timeout, json_mode=True, schema=SCHEMAS.get(node),
                    effort=EFFORT.get(node, "low")), timeout + 1)
            except (ProviderError, asyncio.TimeoutError) as e:
                last_err = e
                if attempt < self.retries:
                    await asyncio.sleep(0.05 * 2 ** attempt + random.random() * 0.05)
                continue
            rec = await self.budget.record(node, r.model or model, r.prompt_tokens, r.completion_tokens,
                                           (time.perf_counter() - t0) * 1000, r.finish_reason)  # 4 record
            if self.on_call:
                await self.on_call(rec)
            try:
                return json.loads(r.text)                                  # 5 structured output only
            except json.JSONDecodeError:
                if attempt < self.retries:
                    user = user + "\n\nYour last reply was not valid JSON. Reply with JSON only."
                    continue
                raise LLMError(f"{node}: invalid JSON from model")
        raise LLMError(f"{node}: provider unavailable ({last_err})")

    async def embed(self, texts: list[str], model: str = "text-embedding-3-small") -> list[list[float]]:
        return await self.p.embed(texts, model=model)