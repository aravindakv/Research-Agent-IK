"""Step 6: the mock Jira JQL subset."""
import pytest

from svcload import load

jira = load("tools", "jira")

ISSUES = [
    {"key": "A-1", "status": "Open", "priority": "P0", "initiative": "RECO-2", "title": "crash in reco", "description": "boom",
     "release_id": "R25.2", "updated_at": "2026-01-02"},
    {"key": "A-2", "status": "Done", "priority": "P1", "initiative": "RECO-2", "title": "ui", "description": "",
     "release_id": "R25.2", "updated_at": "2026-01-03"},
    {"key": "A-3", "status": "Blocked", "priority": "P2", "initiative": "EV-RANGE", "title": "range", "description": "",
     "release_id": "R25.1", "updated_at": "2026-01-01"},
]


def run(jql):
    pred, order = jira.compile_jql(jql)
    return [i["key"] for i in ISSUES if pred(i)], order


def test_jql_and_or_in_text_order():
    assert run("initiative = RECO-2 AND status != Done")[0] == ["A-1"]
    assert run("status in (Open, Blocked)")[0] == ["A-1", "A-3"]
    assert run("priority = P0 OR initiative = EV-RANGE")[0] == ["A-1", "A-3"]
    assert run('text ~ "crash reco"')[0] == ["A-1"]
    assert run("status != Done ORDER BY updated DESC")[1] == ("updated", "desc")


def test_jql_rejects_unknown_fields():
    with pytest.raises(jira.JQLError):
        run("salary = 5")