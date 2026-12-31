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