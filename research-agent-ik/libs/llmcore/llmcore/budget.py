"""Cost and latency budget (doc section 2, "Budget").

Per-query caps on tokens, cost, wall-clock deadline and iterations, plus a per-tenant daily cap.
The daily counter lives in a Store: InMemoryStore for tests, RedisStore in the services.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass, field

# USD per 1M tokens (input, output). Update from the provider's price page; these are placeholders.
# Claude prices from platform.claude.com/docs/en/about-claude/pricing (checked 30 Dec 2026; Haiku's price is for
# prompts up to 100k tokens). "plan:" models run on a Claude subscription: no per-call cost, plan limits apply.
PRICES = {"gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.00), "fake": (0.0, 0.0),
          "llama3.1:8b": (0.0, 0.0),
          "claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-6": (2.00, 10.00),
          "plan:claude-haiku-5-5": (0.0, 0.0), "plan:claude-sonnet-5-6": (0.0, 0.0)}


class BudgetExceeded(Exception):
    def __init__(self, reason: str):
        self.reason = reason              # tokens | query_cost | latency | iterations | tenant_daily
        super().__init__(reason)


class InMemoryStore:
    def __init__(self):
        self.d: dict[str, float] = {}

    async def get(self, key: str) -> float:
        return self.d.get(key, 0.0)

    async def incr(self, key: str, amount: float) -> None:
        self.d[key] = self.d.get(key, 0.0) + amount


class RedisStore:
    """budget:{tnt}:{day} hash with cost and tokens, 48 h TTL (Stage 6 key design)."""

    def __init__(self, redis):
        self.r = redis

    async def get(self, key):
        return float(await self.r.hget(key, "cost") or 0)

    async def incr(self, key, amount):
        p = self.r.pipeline()
        p.hincrbyfloat(key, "cost", amount)
        p.expire(key, 172800)
        await p.execute()


@dataclass
class Limits:
    max_tokens: int = 40_000
    max_cost_usd: float = 0.05
    deadline_s: float = 45.0
    max_iterations: int = 3
    tenant_daily_usd: float = 5.0
    downgrade_at_fraction: float = 0.7     # downgrade the writer after 70% of the query budget
    downgrade_under_s: float = 15.0        # ... or when less than 15 s remain


@dataclass
class CallRecord:
    node: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: int
    finish_reason: str


@dataclass
class Budget:
    tnt_id: str
    store: InMemoryStore | RedisStore = field(default_factory=InMemoryStore)
    limits: Limits = field(default_factory=Limits)
    tokens: int = 0
    cost: float = 0.0
    iterations: int = 0
    calls: list[CallRecord] = field(default_factory=list)
    t0: float = field(default_factory=time.monotonic)

    # ---- downgrade policy
    DOWNGRADE = {"gpt-4o": "gpt-4o-mini", "claude-sonnet-5-6": "claude-haiku-5-5"}
    NEVER_DOWNGRADE = {"judge"}            # the judge stays strong so the writer is not grading itself

    def remaining_s(self) -> float:
        return self.limits.deadline_s - (time.monotonic() - self.t0)

    def day_key(self) -> str:
        return f"budget:{self.tnt_id}:{dt.date.today().isoformat()}"

    def pick_model(self, node: str, wanted: str) -> str:
        if node in self.NEVER_DOWNGRADE or wanted not in self.DOWNGRADE:
            return wanted
        if self.cost > self.limits.downgrade_at_fraction * self.limits.max_cost_usd \
                or self.remaining_s() < self.limits.downgrade_under_s:
            return self.DOWNGRADE[wanted]
        return wanted

    async def check(self, node: str, est_tokens: int) -> None:
        if self.remaining_s() < 3:
            raise BudgetExceeded("latency")
        if self.tokens + est_tokens > self.limits.max_tokens:
            raise BudgetExceeded("tokens")
        if self.cost >= self.limits.max_cost_usd:
            raise BudgetExceeded("query_cost")
        if await self.store.get(self.day_key()) >= self.limits.tenant_daily_usd:
            raise BudgetExceeded("tenant_daily")

    def next_iteration(self) -> None:
        self.iterations += 1
        if self.iterations > self.limits.max_iterations:
            raise BudgetExceeded("iterations")

    async def record(self, node, model, pin, pout, ms, finish) -> CallRecord:
        price_in, price_out = PRICES.get(model, (0.0, 0.0))
        cost = (pin * price_in + pout * price_out) / 1e6
        self.tokens += pin + pout
        self.cost += cost
        rec = CallRecord(node, model, pin, pout, cost, int(ms), finish)
        self.calls.append(rec)
        await self.store.incr(self.day_key(), cost)
        return rec