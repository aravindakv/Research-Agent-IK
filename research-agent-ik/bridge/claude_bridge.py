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
