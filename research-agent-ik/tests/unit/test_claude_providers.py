"""Claude providers without network or Redis: the owner rule, the bridge round trip, the API request."""
import asyncio
import json

import httpx
import pytest
from llmcore import judge as judge_mod
from llmcore.budget import Budget
from llmcore.llm import CLAUDE_ROUTES, LLM
from llmcore.prompts import SCHEMAS
from llmcore.providers import (
    AnthropicProvider,
    ClaudeBridgeProvider,
    ModelNotAvailable,
    ProviderError,
    pad,
)

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-6")


class MiniRedis:
    """Just enough of redis.asyncio for the bridge provider."""

    def __init__(self):
        self.kv, self.lists = {}, {}

    async def exists(self, k):
        return int(k in self.kv)

    async def set(self, k, v, ex=None):
        self.kv[k] = v

    async def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)

    async def blpop(self, keys, timeout=0):
        for _ in range(int(timeout * 20) or 1):
            for k in keys:
                if self.lists.get(k):
                    return k, self.lists[k].pop(0)
            await asyncio.sleep(0.05)
        return None


def provider(r, who="acme-motors:alice"):
    return ClaudeBridgeProvider(r, owner="acme-motors:alice", who=lambda: who, models=MODELS)


def call(p, model="claude-haiku-5-5", timeout=2):
    return p.chat(model=model, system="NODE: plan\nx", user="QUESTION: q", max_tokens=10, temperature=0,
                  timeout=timeout, json_mode=True, schema=SCHEMAS["plan"])


async def test_only_the_owner_is_served():
    r = MiniRedis()
    await r.set("claude:present", 1)
    with pytest.raises(ModelNotAvailable) as e:
        await call(provider(r, who="acme-motors:bob"))
    assert e.value.reason == "not_owner" and "owner" in e.value.message
    assert not r.lists                                     # nothing was queued for the bridge


async def test_absent_bridge_and_unknown_model():
    r = MiniRedis()
    with pytest.raises(ModelNotAvailable, match="bridge_absent"):
        await call(provider(r))
    await r.set("claude:present", 1)
    with pytest.raises(ModelNotAvailable, match="model_not_allowed"):
        await call(provider(r), model="claude-opus-5-6")


async def bridge_answers(r, reply):
    while not r.lists.get("claude:waiting"):
        await asyncio.sleep(0.02)
    q = json.loads(r.lists["claude:waiting"].pop(0))
    assert q["json_schema"] == SCHEMAS["plan"] and q["node"] == "plan" and q["model"] == "claude-haiku-5-5"
    await r.rpush("claude:reply:" + q["id"], json.dumps(reply))


async def test_round_trip_and_errors():
    r = MiniRedis()
    await r.set("claude:present", 1)
    p = provider(r)
    _, res = await asyncio.gather(bridge_answers(r, {"output": {"steps": [], "done": True}, "input_tokens": 9,
                                                     "output_tokens": 3}), call(p))
    assert json.loads(res.text) == {"steps": [], "done": True} and res.model == "plan:claude-haiku-5-5"
    with pytest.raises(ModelNotAvailable, match="bridge_paused"):
        await asyncio.gather(bridge_answers(r, {"error": "usage limit", "paused": True}), call(p))
    with pytest.raises(ProviderError):
        await asyncio.gather(bridge_answers(r, {"error": "bad form"}), call(p))
    with pytest.raises(ProviderError, match="in time"):
        await call(p, timeout=1)                          # nobody answers


async def test_subscription_calls_cost_nothing_but_count_tokens():
    r = MiniRedis()
    await r.set("claude:present", 1)
    b = Budget("acme-motors")
    llm = LLM(provider(r), b, routes=CLAUDE_ROUTES, retries=0)
    await asyncio.gather(bridge_answers(r, {"output": {"steps": [], "done": True}, "input_tokens": 900,
                                            "output_tokens": 100}), llm.json("plan", "NODE: plan\nx", "QUESTION: q"))
    assert b.tokens == 1000 and b.cost == 0.0 and b.calls[0].model == "plan:claude-haiku-5-5"


def test_writer_downgrades_to_haiku_but_judge_never():
    b = Budget("t")
    b.cost = 1.0
    assert b.pick_model("synthesize", "claude-sonnet-5-6") == "claude-haiku-5-5"
    assert b.pick_model("judge", "claude-sonnet-5-6") == "claude-sonnet-5-6"


async def test_anthropic_request_and_errors():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content), key=req.headers["x-api-key"])
        if seen["model"] == "busy":
            return httpx.Response(529)
        if seen["model"] == "denied":
            return httpx.Response(401)
        return httpx.Response(200, json={"content": [{"type": "text", "text": '{"done": true}'}],
                                         "usage": {"input_tokens": 5, "output_tokens": 2}, "stop_reason": "end_turn"})
    p = AnthropicProvider("sk-test", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    kw = dict(system="NODE: plan", user="u", max_tokens=50, temperature=0, timeout=5, json_mode=True,
              schema=SCHEMAS["plan"], effort="low")
    r = await p.chat(model="claude-haiku-5-5", **kw)
    assert r.text == '{"done": true}' and r.prompt_tokens == 5
    assert seen["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMAS["plan"]} and seen["key"] == "sk-test"
    with pytest.raises(ProviderError):
        await p.chat(model="busy", **kw)
    with pytest.raises(ModelNotAvailable):
        await p.chat(model="denied", **kw)


async def test_judge_accepts_source_usefulness_as_list():
    class L:
        async def json(self, *a, **k):
            return {"faithfulness": 1, "relevance": 1, "completeness": 1, "citation_precision": 1, "verdict": "pass",
                    "issues": [], "source_usefulness": [{"source": "jira", "score": 0.7}]}
    j = await judge_mod.judge("q", "a", [], L(), "R1")
    assert j["source_usefulness"] == {"jira": 0.7} and j["overall"] == 1.0


def test_padding_keeps_cosine():
    a, b = [0.6, 0.8], [1.0, 0.0]
    pa, pb = pad(a, 6), pad(b, 6)
    assert len(pa) == 6 and sum(x * y for x, y in zip(pa, pb)) == sum(x * y for x, y in zip(a, b))
    with pytest.raises(ValueError):
        pad([0.0] * 7, 6)
