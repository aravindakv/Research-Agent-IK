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
