"""Per-run harness: the LLM wrapper with budget, tracer, tool client, notes and progress (Stage 6).

Nodes look the harness up by run id (HARNESS registry) so nothing unserialisable goes into the checkpoint.
"""
from __future__ import annotations

import json
import time
import uuid

from common.context import RequestContext
from common.llm import llm_options
from common.obs.tracer import Tracer
from common.settings import settings
from llmcore.acl import User
from llmcore.budget import Budget, Limits, RedisStore
from llmcore.llm import LLM

from .tools import ToolClient

HARNESS: dict[str, "Harness"] = {}


class Harness:
    def __init__(self, ctx: RequestContext, redis, provider, tracer: Tracer, tools: ToolClient,
                 limits: Limits | None = None):
        self.ctx, self.redis, self.provider, self.tracer, self.tools = ctx, redis, provider, tracer, tools
        self.user = User(ctx.tnt_id, ctx.user_id, ctx.release_id, tuple(ctx.roles), ctx.clearance, tuple(ctx.programs))
        self.budget = Budget(ctx.tnt_id, RedisStore(redis), limits or Limits(
            max_tokens=settings.max_tokens(), deadline_s=settings.deadline()))
        self.llm = LLM(provider, self.budget, on_call=self._on_llm_call, **llm_options())
        self.t0 = time.time()
        self.step = 0

    async def _on_llm_call(self, rec):
        await self.tracer.emit("llm_calls", {
            "call_id": str(uuid.uuid4()), "span_id": self.tracer.current_span(), "run_id": self.ctx.run_id,
            "tnt_id": self.ctx.tnt_id, "node": rec.node, "model": rec.model, "prompt_tokens": rec.prompt_tokens,
            "completion_tokens": rec.completion_tokens, "cost_usd": rec.cost_usd, "latency_ms": rec.latency_ms,
            "cache_hit": False, "finish_reason": rec.finish_reason, "created_at": time.time()})

    async def progress(self, node: str, detail: str = ""):
        self.step += 1
        ev = json.dumps({"node": node, "detail": detail, "step": self.step, "t": round(time.time() - self.t0, 2)})
        key = f"progress:{self.ctx.query_id}"
        p = self.redis.pipeline()
        p.rpush(key, ev)
        p.expire(key, 3600)
        p.publish(key, ev)
        await p.execute()

    async def guardrail(self, stage: str, rule: str, action: str, detail: dict | None = None):
        await self.tracer.emit("guardrail_events", {
            "event_id": str(uuid.uuid4()), "run_id": self.ctx.run_id, "stage": stage, "rule": rule, "action": action,
            "detail": detail or {}, "created_at": time.time()})