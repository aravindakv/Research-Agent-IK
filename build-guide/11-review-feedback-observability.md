# Step 11: Human review, feedback loop and observability API

**Goal:** prove three things the code of steps 9 and 10 already contains: human-in-the-loop review, the feedback loop and the observability API. This step adds only its test; read the code it tests.

**Check:** `python build-guide/check.py 11`: an escalated answer waits for a reviewer and is approved or rejected; admins see the whole trace of a run.

## How it works

**Human review (requirement 12).** `output_guard` sets `needs_review` for low confidence, safety or legal topics and a judge verdict of `escalate`. `hitl_gate` (graph.py) stores the draft in `core.hitl_reviews` with the highest classification and the programs it cites, sets the query to `awaiting_review`, and calls LangGraph's `interrupt()`. The run stops; its state stays in the checkpointer. A reviewer (role `reviewer`) lists reviews through the gateway and sees only drafts within their own clearance and programs. Their decision (`approve`, `edit`, `reject`) resumes the same thread with `Command(resume=…)` in `main.py: decide`, under the asker's identity, so the output ACL is still the asker's.

**Feedback loop (requirement 9).** Thumbs up or down (`/v1/feedback`) goes to `core.feedback`; the orchestrator evicts a disliked answer from the cache, marks its long-term memory entry so it is never reused, and records a user evaluation. The judge's per-source usefulness steers the planner on the next question.

**Observability API.** `/v1/admin/obs/runs`, `/runs/{id}` and `/summary` (role `admin`) read the step 8 tables and the views of migration 008: a run with its spans across services, LLM calls with tokens and cost, tool calls with errors, evaluations, guardrail events and checkpoints.

## Files

1 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 11 --write`.

| File | What it is |
|---|---|
| `tests/integration/test_s11_review_obs.py` | Step 11: human review (HITL), feedback and the observability API. |

#### `tests/integration/test_s11_review_obs.py`

````python
"""Step 11: human review (HITL), feedback and the observability API."""
import time

from conftest import script

ESCALATE = {"faithfulness": 0.9, "relevance": 0.9, "completeness": 0.9, "citation_precision": 0.9,
            "verdict": "escalate", "issues": ["safety claim"], "source_usefulness": {}}


def test_escalated_answer_waits_for_review_then_approved(client, r):
    script(r, "judge", ESCALATE)
    alice = client("alice")
    out = alice.ask("Are there ISO 26262 findings for DMS-L2 driver monitoring?")[1]
    assert out["status"] == "awaiting_review" and out["review_id"]
    assert client("bob").get("/v1/reviews").status_code == 403
    rita = client("rita")
    assert any(p["review_id"] == out["review_id"] for p in rita.get("/v1/reviews").json()["reviews"])
    done = rita.post(f"/v1/reviews/{out['review_id']}/decision", {"decision": "approve"}).json()
    assert done["status"] == "answered"
    final = alice.get(f"/v1/queries/{out['query_id']}").json()
    assert final["status"] == "answered" and final["answer_md"]


def test_rejected_review_gives_refusal(client, r):
    script(r, "judge", ESCALATE)
    out = client("alice").ask("Is there a recall risk for EV-RANGE battery management?")[1]
    done = client("rita").post(f"/v1/reviews/{out['review_id']}/decision", {"decision": "reject"}).json()
    assert done["status"] == "refused" and "reviewer did not approve" in done["answer_md"]


def test_observability_rows_and_admin_api(client):
    alice = client("alice")
    out = alice.ask("What is the status of SDV-CICD pipelines?")[1]
    assert alice.get("/v1/admin/obs/runs").status_code == 403
    adam = client("adam")
    detail = None
    for _ in range(20):                                       # obs-writer is asynchronous
        rr = adam.get(f"/v1/admin/obs/runs/{out['run_id']}")
        if rr.status_code == 200 and rr.json()["llm_calls"] and rr.json()["checkpoints"]:
            detail = rr.json()
            break
        time.sleep(0.5)
    assert detail, "run never reached the observability tables"
    assert detail["run"]["status"] == "answered" and detail["run"]["trace_id"] == out["trace_id"]
    assert {s["service"] for s in detail["spans"]} >= {"orchestrator", "retrieval"}
    assert detail["tool_calls"] and detail["evaluations"]
    assert adam.get("/v1/admin/obs/summary").json()["daily"]
````

## Check

```bash
python build-guide/check.py 11
```

Expected: `pytest tests/integration/test_s11_review_obs.py: 3 passed`.

---

[← Step 10: Orchestrator: the LangGraph research graph](10-orchestrator.md) · [Step 12: Streamlit frontend →](12-frontend.md)
