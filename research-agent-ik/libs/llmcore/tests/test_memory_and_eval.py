from conftest import ALICE, FIN
from llmcore.eval import mrr, recall_at_k, regression_gate
from llmcore.memory import InMemoryCache, LongTermMemory, answer_cache_key
from llmcore.providers import HashEmbedder

emb = HashEmbedder()
CITE_OPEN = [{"chunk_id": "c1", "acl_roles": ["engineering"], "classification": "internal", "programs": []}]
CITE_FIN = [{"chunk_id": "c2", "acl_roles": ["finance"], "classification": "confidential", "programs": []}]


def test_cache_key_is_normalised_and_entitlement_scoped():
    assert answer_cache_key(ALICE, "What is RECO-2?") == answer_cache_key(ALICE, "  what is reco-2 ")
    assert answer_cache_key(ALICE, "What is RECO-2?") != answer_cache_key(FIN, "What is RECO-2?")


def test_cache_ttl():
    c = InMemoryCache()
    c.set("k", {"a": 1}, ttl=-1)
    assert c.get("k") is None


def test_remember_only_good_answers():
    m = LongTermMemory()
    assert not m.remember(ALICE, "q", emb("q"), "a", CITE_OPEN, judge_score=0.6, grounded_ratio=1.0)
    assert m.remember(ALICE, "q", emb("q"), "a", CITE_OPEN, judge_score=0.9, grounded_ratio=0.95)


def test_recall_reuse_hint_and_freshness():
    m = LongTermMemory()
    m.remember(ALICE, "personalization initiatives in R25.2", emb("personalization initiatives in R25.2"),
               "ans", CITE_OPEN, 0.9, 0.95)
    same = emb("personalization initiatives in R25.2")
    assert "reuse" in m.recall(ALICE, same, still_exists=lambda cid: True)
    assert "hint" in m.recall(ALICE, same, still_exists=lambda cid: False)    # cited chunk re-ingested
    assert m.recall(ALICE, emb("brake pad supplier"), still_exists=lambda cid: True) == {}


def test_recall_respects_entitlements_and_downvotes():
    m = LongTermMemory()
    m.remember(FIN, "pricing summary", emb("pricing summary"), "EUR 412", CITE_FIN, 0.9, 0.95)
    assert m.recall(ALICE, emb("pricing summary"), lambda c: True) == {}
    assert "reuse" in m.recall(FIN, emb("pricing summary"), lambda c: True)
    m.downvote("acme-motors", "pricing summary")
    assert m.recall(FIN, emb("pricing summary"), lambda c: True) == {}


def test_retrieval_metrics():
    assert recall_at_k(["a", "x", "b"], {"a", "b"}, k=2) == 0.5
    assert mrr(["x", "a"], {"a"}) == 0.5


def test_regression_gate():
    ok, _ = regression_gate({"recall@10": 0.80, "judge_overall": 0.82}, {"recall@10": 0.82, "judge_overall": 0.83})
    assert ok
    ok, why = regression_gate({"recall@10": 0.70}, {"recall@10": 0.82})
    assert not ok and "recall@10" in why[0]