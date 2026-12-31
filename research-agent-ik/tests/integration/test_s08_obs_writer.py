"""Step 8: the obs-writer drains obs:events into the obs tables."""
import json
import time
import uuid


def test_events_become_rows(r, db):
    run = str(uuid.uuid4())
    r.xadd("obs:events", {"t": "runs", "row": json.dumps({"run_id": run, "tnt_id": "acme-motors", "status": "running",
                                                          "started_at": time.time()})})
    r.xadd("obs:events", {"t": "runs", "row": json.dumps({"run_id": run, "status": "answered", "latency_ms": 1234,
                                                          "ended_at": time.time()})})
    r.xadd("obs:events", {"t": "tool_calls", "row": json.dumps({"call_id": str(uuid.uuid4()), "run_id": run,
                          "tnt_id": "acme-motors", "tool": "jira_search", "status": "ok", "args": {"jql": "x"},
                          "latency_ms": 12, "created_at": time.time()})})
    r.xadd("obs:events", {"t": "nope; DROP TABLE x", "row": "{}"})                       # unknown table: ignored
    for _ in range(20):
        row = db.execute("SELECT status, latency_ms, tnt_id FROM obs.runs WHERE run_id=%s", (run,)).fetchone()
        if row and row[0] == "answered":
            break
        time.sleep(0.5)
    assert row == ("answered", 1234, "acme-motors")                                      # upsert kept tnt_id
    assert db.execute("SELECT args->>'jql' FROM obs.tool_calls WHERE run_id=%s", (run,)).fetchone()[0] == "x"