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
