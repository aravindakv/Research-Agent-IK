import pytest

from conftest import run
from llmcore import LLM, Budget, BudgetExceeded, FakeProvider, Limits
from llmcore.budget import InMemoryStore
from llmcore.llm import LLMError


def test_retries_then_succeeds():
    p = FakeProvider({"plan": {"steps": []}}, fail_times=2)
    llm = LLM(p, Budget("t"), retries=2)
    assert run(llm.json("plan", "NODE: plan", "q")) == {"steps": []}


def test_gives_up_after_retries():
    p = FakeProvider({"plan": {}}, fail_times=5)
    with pytest.raises(LLMError):
        run(LLM(p, Budget("t"), retries=1).json("plan", "NODE: plan", "q"))


def test_invalid_json_is_repaired_once():
    p = FakeProvider({"plan": ["not json", {"steps": []}]})
    assert run(LLM(p, Budget("t")).json("plan", "NODE: plan", "q")) == {"steps": []}
    assert "not valid JSON" in p.calls[-1]["user"]


def test_routing_and_downgrade_but_judge_never_downgrades():
    b = Budget("t")
    llm = LLM(FakeProvider({"synthesize": {}, "judge": {}}), b)
    assert llm.route("synthesize")[0] == "gpt-4o"
    b.cost = 0.9 * b.limits.max_cost_usd                     # past 70% of the query budget
    assert b.pick_model("synthesize", "gpt-4o") == "gpt-4o-mini"
    assert b.pick_model("judge", "gpt-4o") == "gpt-4o"


def test_cost_is_recorded_per_call():
    b = Budget("t")
    llm = LLM(FakeProvider({"plan": {"steps": []}}), b)
    run(llm.json("plan", "NODE: plan", "x" * 4000))
    assert len(b.calls) == 1 and b.calls[0].model == "gpt-4o-mini" and b.calls[0].cost_usd > 0
    assert b.tokens > 1000


def test_token_cap_refuses_before_spending():
    b = Budget("t", limits=Limits(max_tokens=100))
    p = FakeProvider({"plan": {}})
    with pytest.raises(BudgetExceeded) as e:
        run(LLM(p, b).json("plan", "NODE: plan", "x" * 4000))
    assert e.value.reason == "tokens" and p.calls == []          # nothing was sent


def test_tenant_daily_cap():
    store = InMemoryStore()
    b = Budget("acme", store=store, limits=Limits(tenant_daily_usd=1.0))
    run(store.incr(b.day_key(), 1.5))
    with pytest.raises(BudgetExceeded) as e:
        run(b.check("plan", 10))
    assert e.value.reason == "tenant_daily"


def test_iterations_cap():
    b = Budget("t", limits=Limits(max_iterations=2))
    b.next_iteration(); b.next_iteration()
    with pytest.raises(BudgetExceeded):
        b.next_iteration()


def test_offline_profile_override():
    llm = LLM(FakeProvider(), Budget("t"), model_override={"*": "llama3.1:8b"})
    assert llm.route("judge")[0] == "llama3.1:8b"