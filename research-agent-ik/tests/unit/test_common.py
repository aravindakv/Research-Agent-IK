from types import SimpleNamespace

from common.acl import can_see, entitlement_key
from common.context import RequestContext
from common.errors import CircuitOpen, SourceDown, SourceTimeout, friendly


def u(**kw):
    return SimpleNamespace(**({"roles": ["engineering"], "clearance": "internal", "programs": ["audi-q6"]} | kw))


def test_can_see_rules():
    assert can_see({"acl_roles": ["engineering"], "classification": "internal", "programs": []}, u())
    assert not can_see({"acl_roles": ["engineering"], "classification": "confidential", "programs": []}, u())
    assert not can_see({"acl_roles": ["engineering"], "classification": "internal", "programs": ["bmw-nx"]}, u())
    assert can_see({"acl_roles": ["all"], "classification": "public", "programs": []}, u(roles=["finance"]))
    assert not can_see({"doc_id": "x"}, u())                       # missing ACL -> deny


def test_entitlement_key_changes_with_scope():
    assert entitlement_key(u()) != entitlement_key(u(clearance="confidential"))
    assert entitlement_key(u(roles=["a", "b"])) == entitlement_key(u(roles=["b", "a"]))


def test_friendly_messages():
    assert friendly(SourceDown("jira")) == "Jira is down right now, so I couldn't check it."
    assert "not responding" in friendly(SourceTimeout("wiki"))
    assert "failing repeatedly" in friendly(CircuitOpen("jira"))
    assert friendly(SourceDown("web")).startswith("Web search is unavailable")
    assert friendly(ValueError()) == "Something went wrong on our side."


def test_context_headers_round_trip():
    c = RequestContext(tnt_id="t", user_id="u", release_id="r", session_id="s", roles=["a", "b"], programs=["p"])
    back = RequestContext.from_headers(c.to_headers())
    assert back.roles == ["a", "b"] and back.programs == ["p"] and back.query_id == c.query_id