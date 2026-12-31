"""Provider selection and cached embeddings for the services (doc: LLM control, section 2).

The wrapper, budget and providers themselves live in the llmcore package (libs/llmcore). This module
picks the provider from settings and adds a Redis-backed embedding cache and the scripted fake used
for offline runs and tests.
"""
from __future__ import annotations

import hashlib
import json
import re

from llmcore.llm import CLAUDE_ROUTES
from llmcore.providers import (AnthropicProvider, ClaudeBridgeProvider, Composite, FakeProvider,
                               FastEmbedProvider, HashEmbedder, OllamaProvider, OpenAIProvider, pad)

from .settings import settings

AUTOMOTIVE = re.compile(r"\b(automotive|vehicle|car|oem|ecu|adas|autosar|aaos|android automotive|infotainment|"
                        r"head unit|sdv|software[- ]defined|zonal|vss|covesa|some/ip|dds|ota|v2x|telematics|"
                        r"iso 26262|iso 21434|soafee|kuksa|velocitas|ev|battery|charging|lidar|radar)\b", re.I)
OFF_TOPIC = re.compile(r"\b(poem|biryani|pizza|joke|recipe|weather|horoscope|lyrics)\b", re.I)


def _question(user: str) -> str:
    m = re.search(r"QUESTION:\s*(.+)", user)
    return (m.group(1) if m else user.split("\n")[0]).strip()


def _evidence(user: str):
    return re.findall(r"^\[(\d+)\] \(([\w-]+)\) ([^:\n]+): (.*)$", user, flags=re.M)


def _fake_input_guard(system, user):
    if OFF_TOPIC.search(user):
        return {"in_scope": False, "category": "other", "reason": "not engineering research"}
    return {"in_scope": True, "category": "org_knowledge", "reason": ""}


def _fake_plan(system, user):
    q = _question(user)
    steps = [{"id": "s1", "tool": "search", "args": {"query": q, "k": 12}, "purpose": "indexed documents"}]
    if re.search(r"\b(status|open|bug|bugs|ticket|blocked|P0)\b", q, re.I):
        keys = re.findall(r"\b(?:PERSO-1|RECO-2|EV-RANGE|OTA-NEXT|DMS-L2|SDV-[A-Z]+)\b", q)
        jql = f"initiative = {keys[0]}" if keys else "status != Done"
        steps.append({"id": "s2", "tool": "jira_search", "args": {"jql": jql}, "purpose": q})
    if "web_search" in system and re.search(r"\b(COVESA|SOAFEE|standard|AAOS 1\d|latest|UNECE)\b", q, re.I):
        steps.append({"id": "s3", "tool": "web_search", "args": {"query": q}, "purpose": "public sources"})
    return {"steps": steps, "done": False}


def _fake_writer(system, user):
    lines = _evidence(user)[:8]
    body = "\n".join(f"- {t.strip()} says: {' '.join(x.split()[:10]).rstrip('.;,')} [{n}]."
                     for n, _, t, x in lines)
    if not body:
        body = "- The evidence does not cover this question."
    return {"answer_md": f"## Summary\nFindings from {len(lines)} sources.\n\n## Findings\n{body}\n\n"
                         f"## Gaps and caveats\n- Based only on the cited sources.",
            "used_markers": [int(n) for n, *_ in lines]}


def _fake_ground(system, user):
    return {"results": [{"i": c["i"], "supported": True} for c in json.loads(user)]}


def _fake_web_gate(system, user):
    return {"automotive": bool(AUTOMOTIVE.search(user)) and not OFF_TOPIC.search(user), "topic": "automotive"}


DEFAULT_SCRIPT = {
    "input_guard": _fake_input_guard,
    "plan": _fake_plan,
    "observe": {"coverage": 0.9, "gaps": [], "next": "synthesize"},
    "synthesize": _fake_writer,
    "ground": _fake_ground,
    "judge": {"faithfulness": 0.95, "relevance": 0.9, "completeness": 0.85, "citation_precision": 0.9,
              "verdict": "pass", "issues": [], "source_usefulness": {}},
    "web_gate": _fake_web_gate,
}


class RedisScriptedFake(FakeProvider):
    """Deterministic fake LLM. Tests override a node at runtime with
    `SET fake:script:<node> '<json dict or list>'` in Redis, so every service sees the same script."""

    def __init__(self, redis=None, dims: int = 1536):
        super().__init__(dict(DEFAULT_SCRIPT))
        self.redis = redis
        self.embedder = HashEmbedder(dims)

    async def chat(self, **kw):
        node = kw["system"].split("\n", 1)[0].removeprefix("NODE:").strip()
        if self.redis is not None:
            raw = await self.redis.get(f"fake:script:{node}")
            if raw:
                override = json.loads(raw)
                if isinstance(override, list):              # one entry per call, last one repeats
                    n = int(await self.redis.incr(f"fake:script:{node}:n")) - 1
                    override = override[min(n, len(override) - 1)]
                self.script[node] = override
            else:
                self.script[node] = DEFAULT_SCRIPT.get(node, {})
        return await super().chat(**kw)


EMBED_DEFAULTS = {"openai": "text-embedding-3-small", "ollama": "nomic-embed-text",
                  "fastembed": "BAAI/bge-small-en-v1.5", "hash": "hash"}


def embed_choice() -> tuple[str, str]:
    """(embed provider, model). Claude has no embedding model, so with Claude the default is local fastembed."""
    kind = settings.embed_provider or {"openai": "openai", "ollama": "ollama", "claude-plan": "fastembed",
                                       "anthropic": "fastembed"}.get(settings.llm_provider, "hash")
    return kind, settings.embed_model or EMBED_DEFAULTS[kind]


class _Padded:
    """Zero-pads smaller embeddings (nomic 768) to the column size; cosine similarity is unchanged."""

    def __init__(self, inner, dims):
        self.inner, self.dims = inner, dims

    async def embed(self, texts, *, model=""):
        return [pad(v, self.dims) for v in await self.inner.embed(texts, model=model)]


def get_embedder():
    kind, model = embed_choice()
    if kind == "openai":
        return OpenAIProvider()
    if kind == "ollama":
        return _Padded(OllamaProvider(settings.ollama_url), settings.embed_dims)
    if kind == "fastembed":
        return FastEmbedProvider(model, settings.embed_dims)
    return HashEmbedderProvider(settings.embed_dims)


class HashEmbedderProvider:
    def __init__(self, dims):
        self.h = HashEmbedder(dims)

    async def embed(self, texts, *, model=""):
        return [self.h(t) for t in texts]


def _asker() -> str:
    from .context import current_ctx
    c = current_ctx.get(None)
    return f"{c.tnt_id}:{c.user_id}" if c else ""


def get_provider(redis=None):
    p = settings.llm_provider
    if p == "fake":
        fake = RedisScriptedFake(redis, settings.embed_dims)
        return fake if not settings.embed_provider else Composite(fake, get_embedder())
    if p == "openai":
        chat = OpenAIProvider()
    elif p == "ollama":
        chat = OllamaProvider(settings.ollama_url)
    elif p == "anthropic":
        if not settings.anthropic_api_key:
            raise RuntimeError("LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY")
        chat = AnthropicProvider(settings.anthropic_api_key)
    elif p == "claude-plan":
        chat = ClaudeBridgeProvider(redis, owner=settings.claude_plan_owner, who=_asker,
                                    models=tuple(m.strip() for m in settings.claude_models.split(",") if m.strip()))
    else:
        raise RuntimeError(f"unknown LLM_PROVIDER {p}")
    return Composite(chat, get_embedder())


def llm_options() -> dict:
    """Keyword arguments for llmcore.llm.LLM that match the configured provider."""
    if settings.llm_provider in ("claude-plan", "anthropic"):
        return {"routes": CLAUDE_ROUTES, "timeout": settings.call_timeout()}
    if settings.llm_provider == "ollama":
        return {"model_override": {"*": "llama3.1:8b"}, "timeout": settings.call_timeout()}
    if settings.llm_provider == "fake":
        return {"model_override": {"*": "fake"}}
    return {"timeout": settings.call_timeout()}


async def embed_batch(texts: list[str], provider, redis=None, model: str | None = None) -> list[list[float]]:
    """Embeddings with a Redis cache keyed by content hash (cache:emb:*, 7 days)."""
    model = model or embed_choice()[1]
    keys = ["cache:emb:" + hashlib.sha256(f"{model}|{t}".encode()).hexdigest() for t in texts]
    cached = await redis.mget(keys) if redis is not None and keys else [None] * len(texts)
    todo = [i for i, c in enumerate(cached) if c is None]
    out = [json.loads(c) if c else None for c in cached]
    for start in range(0, len(todo), 96):
        batch = todo[start:start + 96]
        vecs = await provider.embed([texts[i] for i in batch], model=model)
        for i, v in zip(batch, vecs):
            out[i] = v
            if redis is not None:
                await redis.set(keys[i], json.dumps(v), ex=7 * 86400)
    return out