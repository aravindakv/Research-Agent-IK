# Step 14: Claude through your subscription (Claude Code), or an API key

**Goal:** every LLM call runs on Claude, through Claude Code's `claude -p` on your computer, signed in with your Claude subscription, as in Stock Scout. No API key and no per-call bill.

**Check:** `python build-guide/check.py 14`: provider unit tests, the real Claude Code against a local imitation of the API (no call leaves the computer), and the whole stack through the bridge when it runs with `LLM_PROVIDER=claude-plan`.

## What is allowed

Checked on 30 December 2026. [Anthropic's help page](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan) says `claude -p` signed in with your plan uses your plan's limits. [Claude Code's legal page](https://code.claude.com/docs/en/legal-and-compliance) says plan limits assume ordinary, individual use, and that requests must not be routed through Free, Pro, Max or Ultra credentials on behalf of other users.

So the subscription answers **only you**: `CLAUDE_PLAN_OWNER` names one user (default `acme-motors:alice`), and everyone else gets a clear message without any model call. To serve other people, use `LLM_PROVIDER=anthropic` with a Claude Console API key; same models, same schemas. If the subscription is your employer's, ask there first.

## How it works

| Node | Model | Effort |
|---|---|---|
| input_guard, plan, observe, ground, web_gate | claude-haiku-5-5 | low |
| synthesize | claude-sonnet-5-6 (Haiku when the budget runs low) | medium |
| judge | claude-sonnet-5-6, never downgraded | medium |
| embeddings | BAAI/bge-small-en-v1.5 with fastembed on the CPU (Claude has no embedding model) | – |

```text
orchestrator / websearch ─question─▶ Redis claude:waiting ◀─POST /v1/bridge/next─ scripts/claude.sh ─▶ claude -p ─▶ Claude
                         ◀─reply──── Redis claude:reply:id ◀─POST /v1/bridge/replies─ (your computer, your login)
```

- `ClaudeBridgeProvider` (step 2, `llmcore/providers.py`) refuses anyone but the owner, models outside `CLAUDE_MODELS`, and fails fast when the bridge has not polled for 30 s.
- `bridge/claude_bridge.py` runs on the host, not in Docker, so no container sees your login. It opens no port: it polls the gateway with `BRIDGE_KEY`.
- Claude Code starts in an empty folder with no tools, no MCP servers, no settings and no saved session, and without `ANTHROPIC_API_KEY`, which it would prefer to your subscription and bill you for.
- Each node's JSON schema goes in `--json-schema`, so every reply is one valid object. Calls are recorded as `plan:claude-…` at zero cost; token caps still apply.
- A usage limit or lost login pauses the bridge for 15 minutes, with a friendly answer meanwhile. `CLAUDE_CALLS_PER_DAY` (300) caps calls on your side. One answer usually takes 6–10 calls, and up to 150 s.

## Do it

```bash
curl -fsSL https://claude.ai/install.sh | bash     # on the host, macOS / Linux / WSL
claude auth login                                  # choose your subscription
scripts/claude.sh --check
scripts/claude.sh --new-key                        # put the output in .env as BRIDGE_KEY
```

In `.env`: `LLM_PROVIDER=claude-plan`, `CLAUDE_PLAN_OWNER=acme-motors:alice`, `BRIDGE_KEY=…`. With Docker: `make up && make models`, then re-embed with `curl -s -X POST localhost:8400/admin/ingest/scan -H 'X-Admin-Token: dev-admin' -H 'content-type: application/json' -d '{"force": true}'`, and keep `scripts/claude.sh` running. Without Docker: `pip install fastembed`, export the three variables and restart `scripts/run_local.sh`.

Sign in as alice and ask a question; the bridge window prints one line per call (tokens only, never text). Sign in as bob: he gets the owner-only message. Close the bridge: within 30 s answers say the bridge isn't running.

## Files

6 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 14 --write`.

| File | What it is |
|---|---|
| `bridge/claude_bridge.py` | Claude subscription bridge: runs on YOUR computer, outside Docker, next to your Claude Code login. |
| `scripts/claude.sh` | Claude subscription bridge (LLM_PROVIDER=claude-plan). Runs on your computer, not in Docker. |
| `tests/unit/test_claude_providers.py` | Claude providers without network or Redis: the owner rule, the bridge round trip, the API request. |
| `tests/contract/imitation_api.py` | A local imitation of the Claude Messages API, for testing the real `claude` command without a login. |
| `tests/contract/test_claude_code.py` | Runs the REAL `claude` command (Claude Code) against a local imitation of the Claude API, with an |
| `tests/integration/test_s14_claude_plan.py` | The Claude subscription path end to end: gateway -> orchestrator -> Redis -> host bridge -> `claude -p`. |

#### `bridge/claude_bridge.py`

````python
"""Claude subscription bridge: runs on YOUR computer, outside Docker, next to your Claude Code login.

It asks the gateway for the next question, answers it with Claude Code's own command `claude -p`
(signed in with your Claude subscription) and brings the reply back. It opens no port.

    scripts/claude.sh --check      check Claude Code and the login; makes no call
    scripts/claude.sh              keep running while you use research-agent-ik
    scripts/claude.sh --new-key    print a random BRIDGE_KEY for .env

Anthropic allows a subscription login for ordinary, individual use, and does not allow an app to route
other people's requests through it. The services therefore send only the owner's questions here
(CLAUDE_PLAN_OWNER); to serve other people, use LLM_PROVIDER=anthropic with an API key instead.

Settings (environment or .env in the project folder): GATEWAY_URL (http://localhost:8000), BRIDGE_KEY,
CLAUDE_BIN (claude), CLAUDE_MODELS (claude-haiku-5-5,claude-sonnet-5-6), CLAUDE_CALLS_PER_DAY (300).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import signal
import sys
import tempfile
import time
from pathlib import Path

import httpx

OLDEST = (2, 1, 259)          # first Claude Code version that knows every option used below
PAUSE_SECONDS = 900           # after a usage limit or a lost login, instead of asking again and again
AT_ONCE = 2                   # calls side by side
# Claude Code starts with nothing else from your environment. Above all not with ANTHROPIC_API_KEY,
# which it would prefer to your subscription, and which would bill you for each call.
PASSED_ON = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "CLAUDE_CONFIG_DIR",
             "CLAUDE_CODE_OAUTH_TOKEN", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "NODE_EXTRA_CA_CERTS")
EXTRA_ENV = {"CLAUDE_CODE_MAX_RETRIES": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "8000",
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


class PlanProblem(Exception):
    """Claude Code is missing, too old, or not signed in with a subscription."""


def load_env(path: Path = Path(".env")) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*?)\s*(?:#.*)?$", line)
            if m:
                out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def setting(name: str, default: str = "") -> str:
    return os.environ.get(name) or load_env().get(name) or default


class ClaudePlan:
    def __init__(self, binary="claude", models=("claude-haiku-5-5", "claude-sonnet-5-6"), calls_per_day=300,
                 more_env: dict | None = None):
        self.binary, self.models, self.calls_per_day = binary, tuple(models), calls_per_day
        self.env = {k: os.environ[k] for k in PASSED_ON if k in os.environ} | EXTRA_ENV | (more_env or {})
        self.paused_until, self.pause_reason = 0.0, ""
        self.day, self.calls = "", 0

    async def check(self) -> str:
        try:
            _, out, _ = await self._run(["--version"], timeout=20)
        except FileNotFoundError:
            raise PlanProblem("Claude Code is not installed: curl -fsSL https://claude.ai/install.sh | bash") from None
        found = re.match(r"(\d+)\.(\d+)\.(\d+)", out)
        if not found or tuple(map(int, found.groups())) < OLDEST:
            raise PlanProblem(f"Claude Code is too old ({out.strip()}). Update it with: claude update")
        _, out, _ = await self._run(["auth", "status"], timeout=20)
        try:
            method = json.loads(out).get("authMethod")
        except ValueError:
            method = None
        if method == "none":
            raise PlanProblem("Claude Code is not signed in. Sign in with: claude auth login")
        if method not in ("claude.ai", "oauth_token"):
            raise PlanProblem(f"Claude Code would not use your subscription ({method}). Sign in with: claude auth "
                              "login, and remove any API key from ~/.claude/settings.json")
        return found[0]

    @staticmethod
    def command(q: dict, instructions: Path) -> list[str]:
        """Text in, one JSON object out. Without tools Claude can neither read files, run commands nor open
        web pages, whatever a document or a question tells it to do."""
        return ["-p", "--model", q["model"], "--effort", q.get("effort", "low"),
                "--system-prompt-file", str(instructions),
                "--output-format", "json", "--json-schema", json.dumps(q["json_schema"]),
                "--tools", "", "--disallowedTools", "mcp__*", "--strict-mcp-config",     # no tools of any kind
                "--setting-sources", "", "--disable-slash-commands",                    # nothing from your setup
                "--permission-prompts", "none", "--no-session-persistence"]             # nothing is kept

    async def ask(self, q: dict) -> dict:
        if q.get("model") not in self.models:
            return {"error": "model not allowed on this computer"}
        if time.time() < self.paused_until:
            return {"error": self.pause_reason, "paused": True}
        if (today := time.strftime("%Y-%m-%d")) != self.day:
            self.day, self.calls = today, 0
        if self.calls >= self.calls_per_day:
            return {"error": "the daily number of calls set in CLAUDE_CALLS_PER_DAY is reached", "paused": True}
        self.calls += 1
        with tempfile.TemporaryDirectory(prefix="ra-claude-") as empty:     # no project files within reach
            instructions = Path(empty) / "instructions.txt"
            instructions.write_text(q["system"], encoding="utf-8")
            try:
                _, out, _ = await self._run(self.command(q, instructions), q["user"],
                                            timeout=max(1.0, q["expires"] - time.time()), cwd=empty)
            except TimeoutError:
                return {"error": "Claude did not answer in time"}
            except OSError:
                return {"error": "Claude Code could not be started"}
        return self.read(out)

    def read(self, out: str) -> dict:
        try:
            r = json.loads(out)
            used = r.get("usage") or {}
            tokens = {"input_tokens": sum(int(used.get(k) or 0) for k in (
                          "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
                      "output_tokens": int(used.get("output_tokens") or 0)}
        except (ValueError, TypeError, AttributeError):
            return {"error": "Claude Code gave no readable reply"}
        if r.get("is_error"):
            status = r.get("api_error_status")              # only the kind of error: the text can quote the question
            if status == 429 or "limit" in str(r.get("result", "")).lower():
                return self._pause("the usage limit of your Claude plan is reached")
            if status in (401, 403) or r.get("api_error") == "no_credential":
                return self._pause("Claude Code is not signed in")
            return {"error": f"Claude reported an error ({status or r.get('subtype', 'unknown')})", **tokens}
        if not isinstance(r.get("structured_output"), dict):
            return {"error": "Claude gave no answer in the agreed form", **tokens}
        return {"output": r["structured_output"], **tokens}

    def _pause(self, reason: str) -> dict:
        self.paused_until, self.pause_reason = time.time() + PAUSE_SECONDS, reason
        return {"error": reason, "paused": True}

    async def _run(self, args, text: str = "", *, timeout: float, cwd: str | None = None):
        p = await asyncio.create_subprocess_exec(self.binary, *args, env=self.env, cwd=cwd, stdin=asyncio.subprocess.PIPE,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            async with asyncio.timeout(timeout):
                out, err = await p.communicate(text.encode())
        except BaseException:                               # too late, or stopping: leave nothing running
            if p.returncode is None:
                p.kill()
                await p.wait()
            raise
        return p.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def serve(plan: ClaudePlan, gateway: str, key: str, stop: asyncio.Event):
    headers = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(base_url=gateway, headers=headers, timeout=40) as http:
        async def one_lane(n: int):
            failures = 0
            while not stop.is_set():
                try:
                    r = await http.post("/v1/bridge/next", params={"wait": 20})
                    if r.status_code == 401:
                        print("The gateway refused BRIDGE_KEY. Is it the same in .env as for the gateway, "
                              "and is LLM_PROVIDER=claude-plan?", flush=True)
                        stop.set()
                        return
                    r.raise_for_status()
                    failures = 0
                except httpx.HTTPError as e:
                    failures += 1
                    if failures in (1, 10) or failures % 60 == 0:
                        print(f"Can't reach the gateway at {gateway} ({type(e).__name__}); trying again.", flush=True)
                    await asyncio.sleep(min(30, failures * 2))
                    continue
                q = r.json().get("question")
                if not q:
                    continue
                t0 = time.time()
                reply = await plan.ask(q)
                await http.post(f"/v1/bridge/replies/{q['id']}", json=reply)
                state = "ok" if "output" in reply else f"error: {reply['error']}"
                print(f"{time.strftime('%H:%M:%S')} {q.get('node', '?'):11} {q['model']:18} "
                      f"in {reply.get('input_tokens', 0):>6} out {reply.get('output_tokens', 0):>5} "
                      f"{time.time() - t0:5.1f}s {state}", flush=True)       # never the text itself
        await asyncio.gather(*(one_lane(i) for i in range(AT_ONCE)))


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="check Claude Code and the login, then exit")
    ap.add_argument("--new-key", action="store_true", help="print a random BRIDGE_KEY")
    a = ap.parse_args(argv)
    if a.new_key:
        print(secrets.token_urlsafe(32))
        return 0
    models = [m.strip() for m in setting("CLAUDE_MODELS", "claude-haiku-5-5,claude-sonnet-5-6").split(",") if m.strip()]
    per_day = int(setting("CLAUDE_CALLS_PER_DAY", "300"))
    plan = ClaudePlan(setting("CLAUDE_BIN", "claude"), models, per_day)
    try:
        version = await plan.check()
    except PlanProblem as e:
        print(e)
        return 1
    print(f"Claude Code {version}, signed in with your subscription. At most {per_day} calls a day; models: "
          f"{', '.join(models)}.", flush=True)
    if a.check:
        return 0
    key = setting("BRIDGE_KEY")
    if len(key) < 24:
        print("BRIDGE_KEY is missing or shorter than 24 characters. Make one with: scripts/claude.sh --new-key")
        return 1
    gateway = setting("GATEWAY_URL", "http://localhost:8000")
    print(f"Waiting for questions from {gateway}. Keep this window open; Ctrl+C stops.", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    task = asyncio.create_task(serve(plan, gateway, key, stop))
    await stop.wait()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
````

#### `scripts/claude.sh`

````bash
#!/usr/bin/env bash
# Claude subscription bridge (LLM_PROVIDER=claude-plan). Runs on your computer, not in Docker.
#   scripts/claude.sh --check | --new-key | (no argument: keep running)
cd "$(dirname "$0")/.." && exec python3 bridge/claude_bridge.py "$@"
````

#### `tests/unit/test_claude_providers.py`

````python
"""Claude providers without network or Redis: the owner rule, the bridge round trip, the API request."""
import asyncio
import json

import httpx
import pytest

from llmcore import judge as judge_mod
from llmcore.budget import Budget
from llmcore.llm import CLAUDE_ROUTES, LLM
from llmcore.prompts import SCHEMAS
from llmcore.providers import (AnthropicProvider, ClaudeBridgeProvider, ModelNotAvailable, ProviderError, pad)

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
````

#### `tests/contract/imitation_api.py`

````python
"""A local imitation of the Claude Messages API, for testing the real `claude` command without a login.

It answers the way Claude Code expects with --json-schema: a streamed StructuredOutput tool call. The answer
for each research node comes from the same scripted logic as LLM_PROVIDER=fake (common.llm.DEFAULT_SCRIPT),
so the whole stack can run through Claude Code with no question leaving the computer.

    python tests/contract/imitation_api.py 8899        # then ANTHROPIC_BASE_URL=http://127.0.0.1:8899
"""
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def scripted_answer(system: str, user: str) -> dict:
    from common.llm import DEFAULT_SCRIPT
    m = re.search(r"NODE:\s*(\w+)", system)
    item = DEFAULT_SCRIPT.get(m.group(1) if m else "", {})
    if m and m.group(1) == "ground":                     # Claude Code may append its own text after our JSON
        start = user.find("[")
        user = json.dumps(json.JSONDecoder().raw_decode(user[start:])[0]) if start >= 0 else "[]"
    out = item(system, user) if callable(item) else item
    if m and m.group(1) == "judge":                      # structured-output form of source_usefulness
        out = dict(out, source_usefulness=[])
    if m and m.group(1) == "plan":                       # schema form: args only has known keys
        for s in out["steps"]:
            s["args"] = {k: v for k, v in s["args"].items() if k in ("query", "k", "jql", "sources")}
    return out


class Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list[dict] = []
    status, answer, wait = 200, None, 0.0            # answer None = scripted per node

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        Api.seen.append(body | {"login": self.headers.get("authorization"), "key": self.headers.get("x-api-key")})
        time.sleep(Api.wait)
        if Api.status != 200:
            return self.send("application/json", json.dumps({"type": "error", "error": {"type": "rate_limit_error",
                                                                                        "message": "no"}}))
        system = json.dumps(body.get("system", ""))
        system = json.loads(system) if isinstance(body.get("system"), str) else \
            "\n".join(b.get("text", "") for b in body.get("system", []) if isinstance(b, dict))
        user = ""
        for msg in body.get("messages", []):
            c = msg.get("content")
            user += c if isinstance(c, str) else "".join(b.get("text", "") for b in c if isinstance(b, dict))
        out = Api.answer if Api.answer is not None else scripted_answer(system, user)
        used = {"input_tokens": len(system + user) // 4, "cache_read_input_tokens": 0, "output_tokens": 1}
        start = {"id": "m", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                 "stop_reason": None, "stop_sequence": None, "usage": used}
        block = {"type": "tool_use", "id": "t1", "name": "StructuredOutput", "input": {}}
        events = [("message_start", {"message": start}),
                  ("content_block_start", {"index": 0, "content_block": block}),
                  ("content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(out)}}),
                  ("content_block_stop", {"index": 0}),
                  ("message_delta", {"delta": {"stop_reason": "tool_use", "stop_sequence": None},
                                     "usage": {"output_tokens": len(json.dumps(out)) // 4}}),
                  ("message_stop", {})]
        self.send("text/event-stream", "".join(f"event: {n}\ndata: {json.dumps({'type': n} | p)}\n\n" for n, p in events))

    def send(self, kind, text):
        self.send_response(Api.status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(text.encode())))
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *_):
        pass


def start(port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    s = start(int(sys.argv[1]) if len(sys.argv) > 1 else 8899)
    print(f"imitation Claude API on http://127.0.0.1:{s.server_port}", flush=True)
    threading.Event().wait()
````

#### `tests/contract/test_claude_code.py`

````python
"""Runs the REAL `claude` command (Claude Code) against a local imitation of the Claude API, with an
invented login. No question leaves your computer and nothing counts against your plan.

    CLAUDE_BIN=$(which claude) python -m pytest -q tests/contract

It checks what an update of Claude Code could change: the options, the reply format, that every node's
JSON schema is accepted, and that nothing of your own setup (notes, API keys, tools) is used.
"""
import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))
spec = importlib.util.spec_from_file_location("claude_bridge", ROOT / "bridge" / "claude_bridge.py")
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)

import imitation_api as imi  # noqa: E402
from llmcore.prompts import SCHEMAS  # noqa: E402

BINARY = os.environ.get("CLAUDE_BIN", "")
pytestmark = pytest.mark.skipif(not BINARY or not shutil.which(BINARY), reason="set CLAUDE_BIN to the claude command")


@pytest.fixture
def plan(tmp_path, monkeypatch):
    imi.Api.seen, imi.Api.status, imi.Api.answer, imi.Api.wait = [], 200, None, 0.0
    server = imi.start()
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/CLAUDE.md").write_text("PRIVATE-NOTES")                      # your own setup
    (home / ".claude/settings.json").write_text(json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-from-settings"}}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "invented-login")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-would-be-billed")
    more = {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}", "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    yield cb.ClaudePlan(BINARY, more_env=more)
    server.shutdown()


def question(node="plan", seconds=60.0, model="claude-haiku-5-5", user="QUESTION: status of RECO-2 bugs"):
    return {"id": "1" * 36, "expires": time.time() + seconds, "node": node, "model": model, "effort": "low",
            "system": f"NODE: {node}\nYou plan research.", "user": user, "json_schema": SCHEMAS[node]}


async def test_check_refuses_an_api_key_and_a_missing_login(plan):
    # an API key in your settings would bill every call, so the check refuses until it is removed
    with pytest.raises(cb.PlanProblem, match="would not use your subscription"):
        await plan.check()
    (Path(os.environ["HOME"]) / ".claude/settings.json").write_text("{}")
    assert (await plan.check()).startswith("2.")
    plan.env.pop("CLAUDE_CODE_OAUTH_TOKEN")
    with pytest.raises(cb.PlanProblem, match="claude auth login"):
        await plan.check()


async def test_question_and_reply_use_the_subscription_and_no_tools(plan):
    r = await plan.ask(question())
    assert r.get("output", {}).get("steps"), r
    sent = imi.Api.seen[-1]
    assert sent["login"] == "Bearer invented-login" and sent["key"] is None      # subscription, not a billed key
    assert sent["model"] == "claude-haiku-5-5"
    assert "NODE: plan" in json.dumps(sent["system"]) and "RECO-2" in json.dumps(sent["messages"])
    assert "PRIVATE-NOTES" not in json.dumps(sent)
    usable = {t["name"] for t in sent.get("tools", [])} - {"StructuredOutput", "DeferredToolPlaceholder"}
    assert usable == set()                                                         # no shell, files or web


@pytest.mark.parametrize("node", sorted(SCHEMAS))
async def test_every_node_schema_is_accepted(plan, node):
    imi.Api.answer = {"anything": True}            # the imitation does not validate; Claude Code checks the schema
    await plan.ask(question(node))
    assert imi.Api.seen, f"Claude Code refused the {node} schema before it asked"


async def test_wrong_form_is_an_error(plan):
    imi.Api.answer = {"steps": "none"}
    assert "error" in await plan.ask(question(seconds=30))


async def test_usage_limit_pauses(plan):
    imi.Api.status = 429
    r = await plan.ask(question(seconds=40))
    assert r.get("paused") and "usage limit" in r["error"]
    n = len(imi.Api.seen)
    assert (await plan.ask(question()))["paused"] and len(imi.Api.seen) == n        # no call while paused


async def test_models_outside_the_list_are_refused(plan):
    assert "not allowed" in (await plan.ask(question(model="claude-opus-5-6")))["error"]
````

#### `tests/integration/test_s14_claude_plan.py`

````python
"""The Claude subscription path end to end: gateway -> orchestrator -> Redis -> host bridge -> `claude -p`.

Runs only when the stack is started with LLM_PROVIDER=claude-plan, CLAUDE_PLAN_OWNER=acme-motors:alice and
the bridge (scripts/claude.sh) is connected; skipped otherwise. In CI the bridge runs the real Claude Code
against tests/contract/imitation_api.py, so no question leaves the computer.
"""
import time

import pytest


def plan_mode(c) -> bool:
    return "Claude subscription" in (c.get("/v1/health").json().get("sources") or {})


@pytest.fixture
def alice(client):
    c = client("alice")
    if not plan_mode(c):
        pytest.skip("stack is not running with LLM_PROVIDER=claude-plan")
    return c


def test_bridge_is_connected(alice):
    assert alice.get("/v1/health").json()["sources"]["Claude subscription"] == "closed"


def test_owner_gets_an_answer_through_claude_code(alice):
    code, out = alice.ask("What is the status of RECO-2 context-aware recommendations and open bugs?")
    assert code == 200 and out["status"] == "answered", out
    assert out["citations"] and "[1]" in out["answer_md"]


def test_others_are_not_answered_with_the_owners_subscription(alice, client):
    out = client("bob").ask("What is the status of OTA-NEXT delta updates?")[1]
    assert out["status"] == "failed" and "only be used by its owner" in out["answer_md"]


def test_bridge_url_needs_its_key(alice):
    import httpx
    from conftest import GATEWAY
    assert httpx.post(GATEWAY + "/v1/bridge/next", headers={"Authorization": "Bearer wrong" * 5}).status_code == 401
    assert httpx.post(GATEWAY + "/v1/bridge/next", headers=alice.h).status_code == 401      # a user token is not enough


def test_llm_calls_are_recorded_at_no_cost(alice, db):
    out = alice.ask("Summarise the design notes for the Voice assistant")[1]
    for _ in range(20):
        rows = db.execute("SELECT model, cost_usd FROM obs.llm_calls WHERE run_id=%s", (out["run_id"],)).fetchall()
        if rows:
            break
        time.sleep(0.5)
    assert rows and all(m.startswith("plan:claude-") and float(c) == 0 for m, c in rows)
    assert {m for m, _ in rows} >= {"plan:claude-haiku-5-5", "plan:claude-sonnet-5-6"}
````

## Check

```bash
python build-guide/check.py 14
```

Without Claude Code installed: the unit tests pass and the rest is skipped. With it: also the 12 contract tests. With the stack started in `claude-plan` mode and the bridge connected: also the 5 end-to-end tests. To run those without a real login, point `CLAUDE_BIN` at a script that exports `CLAUDE_CODE_OAUTH_TOKEN=invented` and `ANTHROPIC_BASE_URL=http://127.0.0.1:8899` and then runs `claude "$@"`, and start `python tests/contract/imitation_api.py 8899`.

## If something fails

| You see | Do |
|---|---|
| "Claude Code is not signed in" | `claude auth login` |
| "would not use your subscription (api_key)" | remove the API key from `~/.claude/settings.json` and the environment; sign in again |
| "The gateway refused BRIDGE_KEY" | same `BRIDGE_KEY` for both, `LLM_PROVIDER=claude-plan`; restart the gateway |
| "the usage limit of your Claude plan is reached" | wait for the reset (the bridge retries after 15 min), or use `anthropic` |
| retrieval finds nothing after switching | re-ingest with `"force": true` |

---

[← Step 13: Docker images, Compose, Makefile and the whole suite](13-docker-compose.md)
