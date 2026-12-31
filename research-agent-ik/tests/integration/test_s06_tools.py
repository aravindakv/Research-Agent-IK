"""Step 6: live tools (mock Jira) and fault injection."""
import httpx

from conftest import ADMIN, SVC, ctx_headers

T = SVC["tools"]


def test_jql_search_returns_items_with_acl():
    r = httpx.post(T + "/tools/jira_search", json={"jql": "status != Done ORDER BY updated DESC"}, headers=ctx_headers())
    data = r.json()
    assert r.status_code == 200 and data["total"] > 0
    item = data["items"][0]
    assert item["source"] == "jira" and item["meta"]["live"] and {"acl_roles", "classification", "programs"} <= item.keys()
    assert all(i["release_id"] == "R25.2" for i in data["items"])            # release from the context


def test_bad_jql_is_a_400():
    assert httpx.post(T + "/tools/jira_search", json={"jql": "salary = 5"}, headers=ctx_headers()).status_code == 400


def test_fault_injection(r):
    assert httpx.post(T + "/admin/faults", json={"tool": "jira", "mode": "down"}, headers=ADMIN).status_code == 200
    assert httpx.post(T + "/tools/jira_search", json={"jql": ""}, headers=ctx_headers()).status_code == 503
    r.set("fault:jira", "auth")
    assert httpx.post(T + "/tools/jira_search", json={"jql": ""}, headers=ctx_headers()).status_code == 401
    httpx.post(T + "/admin/faults", json={"tool": "jira"}, headers=ADMIN)
    assert httpx.get(T + "/health/sources", headers=ctx_headers()).json()["jira"] == "ok"