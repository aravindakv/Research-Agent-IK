"""LLM provider interface (doc section 2).

Every chat and embedding call in research-agent-ik goes through a Provider. Swapping OpenAI for Ollama
or for the scripted FakeProvider (tests) changes nothing above this layer.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class ChatResult:
    text: str                 # raw model output (JSON string in JSON mode)
    prompt_tokens: int
    completion_tokens: int
    finish_reason: str = "stop"
    model: str = ""


class ProviderError(Exception):
    """Retryable provider failure (429, 5xx, timeout)."""


class ModelNotAvailable(Exception):
    """Not retryable: the model may not be used for this request at all (for example a personal Claude
    subscription asked on behalf of someone other than its owner, or the bridge to it is not running).
    `message` is safe to show to the user."""

    def __init__(self, reason: str, message: str):
        self.reason, self.message = reason, message
        super().__init__(reason)


class Provider(Protocol):
    async def chat(self, *, model: str, system: str, user: str, max_tokens: int,
                   temperature: float, timeout: float, json_mode: bool,
                   schema: dict | None = None, effort: str = "low") -> ChatResult: ...

    async def embed(self, texts: list[str], *, model: str) -> list[list[float]]: ...


# ---------------------------------------------------------------- OpenAI
class OpenAIProvider:
    """Thin adapter over the official SDK (pip install openai)."""

    def __init__(self, client=None):
        from openai import AsyncOpenAI  # imported lazily so tests need no SDK
        self.c = client or AsyncOpenAI()

    async def chat(self, *, model, system, user, max_tokens, temperature, timeout, json_mode, **_):
        import openai
        try:
            r = await self.c.chat.completions.create(
                model=model, max_tokens=max_tokens, temperature=temperature, timeout=timeout,
                response_format={"type": "json_object"} if json_mode else None,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        except (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError,
                openai.InternalServerError) as e:
            raise ProviderError(str(e)) from e
        u = r.usage
        return ChatResult(r.choices[0].message.content, u.prompt_tokens, u.completion_tokens,
                          r.choices[0].finish_reason, model)

    async def embed(self, texts, *, model="text-embedding-3-small"):
        r = await self.c.embeddings.create(model=model, input=texts)
        return [d.embedding for d in r.data]


# ---------------------------------------------------------------- Ollama (offline profile)
class OllamaProvider:
    """Local models through Ollama's HTTP API (llama3.1:8b, nomic-embed-text)."""

    def __init__(self, base="http://localhost:11434", http=None):
        import httpx
        self.base, self.http = base, http or httpx.AsyncClient()

    async def chat(self, *, model, system, user, max_tokens, temperature, timeout, json_mode, **_):
        r = await self.http.post(f"{self.base}/api/chat", timeout=timeout, json={
            "model": model, "stream": False, "format": "json" if json_mode else None,
            "options": {"temperature": temperature, "num_predict": max_tokens},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        if r.status_code >= 500:
            raise ProviderError(r.text)
        j = r.json()
        return ChatResult(j["message"]["content"], j.get("prompt_eval_count", 0), j.get("eval_count", 0),
                          "stop", model)

    async def embed(self, texts, *, model="nomic-embed-text"):
        out = []
        for t in texts:
            r = await self.http.post(f"{self.base}/api/embeddings", json={"model": model, "prompt": t})
            out.append(r.json()["embedding"])
        return out


# ---------------------------------------------------------------- Claude API (API key; may serve everyone)
class AnthropicProvider:
    """Claude through the Messages API with an API key from the Claude Console. Structured output: the node's
    JSON schema goes in output_config.format, so the reply is one JSON object."""

    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, api_key: str, http=None, url: str | None = None):
        import httpx
        self.key, self.http, self.url = api_key, http or httpx.AsyncClient(), url or self.URL

    async def chat(self, *, model, system, user, max_tokens, temperature, timeout, json_mode, schema=None,
                   effort="low", **_):
        import httpx
        body = {"model": model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": user}], "output_config": {"effort": effort}}
        if json_mode and schema:
            body["output_config"]["format"] = {"type": "json_schema", "schema": schema}
        try:
            r = await self.http.post(self.url, json=body, timeout=timeout, headers={
                "x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        except httpx.HTTPError as e:
            raise ProviderError(type(e).__name__) from e
        if r.status_code in (429, 500, 502, 503, 504, 529):
            raise ProviderError(f"HTTP {r.status_code}")
        if r.status_code in (401, 403):
            raise ModelNotAvailable("api_key", "The Claude API key was rejected. An admin needs to check it.")
        r.raise_for_status()
        j = r.json()
        text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
        u = j.get("usage", {})
        return ChatResult(text, int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0) or 0),
                          int(u.get("output_tokens", 0)), j.get("stop_reason") or "stop", model)

    async def embed(self, texts, *, model=""):
        raise ModelNotAvailable("no_embeddings", "Claude has no embedding model; set EMBED_PROVIDER.")


# ---------------------------------------------------------------- Claude subscription via Claude Code
class ClaudeBridgeProvider:
    """Asks Claude through Claude Code (`claude -p`) running on the owner's own computer, signed in with the
    owner's Claude subscription. The services never see that login: a question goes into a Redis list, the
    host program bridge/claude_bridge.py fetches it through the gateway, runs `claude -p` and brings the
    reply back. See docs/research-agent-ik-14-claude-subscription.md.

    Anthropic allows a subscription login for ordinary, individual use only, and does not allow an app to
    route other people's requests through it. So `who()` must name the asker ("tenant:user"), and only
    the configured owner is served; everyone else gets ModelNotAvailable.
    """

    WAITING, PRESENT, REPLY = "claude:waiting", "claude:present", "claude:reply:"

    def __init__(self, redis, *, owner: str, who, models: tuple[str, ...]):
        self.r, self.owner, self.who, self.models = redis, owner, who, models

    async def connected(self) -> bool:
        return bool(await self.r.exists(self.PRESENT))

    async def chat(self, *, model, system, user, max_tokens, temperature, timeout, json_mode, schema=None,
                   effort="low", **_):
        import uuid
        asker = self.who()
        if not self.owner or asker != self.owner:
            raise ModelNotAvailable("not_owner", "This installation answers with a personal Claude subscription, "
                                    "which may only be used by its owner. Ask an admin to switch it to a "
                                    "Claude API key (LLM_PROVIDER=anthropic) to share it.")
        if model not in self.models:
            raise ModelNotAvailable("model_not_allowed", f"The model {model} is not allowed for the Claude bridge.")
        if not await self.connected():
            raise ModelNotAvailable("bridge_absent", "The Claude Code bridge isn't running on the host computer, "
                                    "so I can't reach the language model. Start it with scripts/claude.sh.")
        qid = str(uuid.uuid4())
        q = {"id": qid, "expires": time.time() + timeout, "node": system.split("\n", 1)[0].removeprefix("NODE:").strip(),
             "model": model, "effort": effort, "system": system, "user": user,
             "json_schema": schema or {"type": "object"}, "max_tokens": max_tokens}
        await self.r.rpush(self.WAITING, json.dumps(q))
        got = await self.r.blpop([self.REPLY + qid], timeout=max(1, int(timeout)))
        if not got:
            raise ProviderError("Claude did not answer in time")
        rep = json.loads(got[1])
        if rep.get("error"):
            if rep.get("paused"):
                raise ModelNotAvailable("bridge_paused", f"Claude is not available right now: {rep['error']}.")
            raise ProviderError(rep["error"])
        return ChatResult(json.dumps(rep["output"]), int(rep.get("input_tokens", 0)),
                          int(rep.get("output_tokens", 0)), "stop", "plan:" + model)

    async def embed(self, texts, *, model=""):
        raise ModelNotAvailable("no_embeddings", "Claude has no embedding model; set EMBED_PROVIDER.")


class Composite:
    """Chat from one provider, embeddings from another (Claude has no embedding model)."""

    def __init__(self, chat, embedder):
        self.chat_provider, self.embedder = chat, embedder

    async def chat(self, **kw):
        return await self.chat_provider.chat(**kw)

    async def embed(self, texts, *, model=""):
        return await self.embedder.embed(texts, model=model)


class FastEmbedProvider:
    """Local CPU embeddings with fastembed (ONNX). Default model BAAI/bge-small-en-v1.5 gives 384 numbers;
    they are padded with zeros to the column size (1536), which leaves cosine similarity unchanged, so the
    vec.chunks column needs no migration. Re-ingest with force after switching embedders."""

    def __init__(self, model: str = "BAAI/bge-small-en-v1.5", dims: int = 1536):
        import os

        from fastembed import TextEmbedding  # imported lazily: only installed where needed
        # the model (~130 MB) is downloaded from Hugging Face on first use and kept in FASTEMBED_CACHE_PATH
        self.m = TextEmbedding(model_name=model, cache_dir=os.environ.get("FASTEMBED_CACHE_PATH"))
        self.dims = dims

    async def embed(self, texts, *, model=""):
        import asyncio
        vecs = await asyncio.to_thread(lambda: [list(map(float, v)) for v in self.m.embed(texts)])
        return [pad(v, self.dims) for v in vecs]


def pad(v: list[float], dims: int) -> list[float]:
    if len(v) > dims:
        raise ValueError(f"embedding has {len(v)} numbers, the column holds {dims}")
    return v + [0.0] * (dims - len(v))


# ---------------------------------------------------------------- Fake (tests, demos)
class HashEmbedder:
    """Deterministic bag-of-words embedding: similar texts get similar vectors. Good enough for tests."""

    def __init__(self, dims: int = 256):
        self.dims = dims

    def __call__(self, text: str) -> list[float]:
        v = [0.0] * self.dims
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            v[h % self.dims] += 1.0 if (h >> 8) % 2 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]


class FakeProvider:
    """Scripted provider: `script[node]` is a dict, a list of dicts (one per call), or a callable(system, user).

    The node name is read from the system prompt's first line ("NODE: plan"), which every prompt in
    llmcore.prompts carries. Counts calls so tests can assert on cost and rewrites.
    """

    def __init__(self, script: dict[str, Any] | None = None, fail_times: int = 0):
        self.script = script or {}
        self.calls: list[dict] = []
        self.fail_times = fail_times
        self.embedder = HashEmbedder()

    async def chat(self, *, model, system, user, max_tokens, temperature, timeout, json_mode, **_):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ProviderError("simulated 503")
        node = system.split("\n", 1)[0].removeprefix("NODE:").strip()
        self.calls.append({"node": node, "model": model, "user": user})
        item = self.script.get(node, {})
        if callable(item):
            item = item(system, user)
        elif isinstance(item, list):
            n = sum(1 for c in self.calls if c["node"] == node) - 1
            item = item[min(n, len(item) - 1)]
        text = item if isinstance(item, str) else json.dumps(item)
        return ChatResult(text, prompt_tokens=len(system + user) // 4, completion_tokens=len(text) // 4,
                          model=model)

    async def embed(self, texts, *, model="fake"):
        return [self.embedder(t) for t in texts]