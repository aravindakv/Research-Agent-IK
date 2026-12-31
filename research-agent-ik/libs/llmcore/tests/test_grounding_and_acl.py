from conftest import ALICE, FIN, run
from llmcore import LLM, Budget, FakeProvider
from llmcore import grounding, output_acl
from llmcore.judge import calibration_agreement, overall

EV = [{"marker": 1, "doc_id": "ROAD-1", "source": "roadmaps", "text": "RECO-2 is planned for R25.2.",
       "acl_roles": ["engineering"], "classification": "internal", "programs": []},
      {"marker": 2, "doc_id": "WIKI-BMW", "source": "wiki", "text": "BMW NX adds gesture control.",
       "acl_roles": ["engineering"], "classification": "confidential", "programs": ["bmw-nx"]}]


def llm_with(results):
    p = FakeProvider({"ground": {"results": results}})
    return LLM(p, Budget("t")), p


def test_missing_and_dangling_citations_need_no_model_call():
    llm, p = llm_with([])
    draft = "RECO-2 launches with great fanfare in March. RECO-2 is in the roadmap for R25.2 [9]."
    r = run(grounding.check(draft, EV, llm))
    assert r.grounded_ratio == 0 and len(r.unsupported) == 2 and p.calls == []


def test_claim_level_verification_catches_overreach():
    llm, p = llm_with([{"i": 0, "supported": False}])
    r = run(grounding.check("RECO-2 already shipped in R25.2 to all customers [1].", EV, llm))
    assert r.unsupported and r.grounded_ratio == 0 and p.calls[0]["node"] == "ground"


def test_supported_claim_passes_and_removal_keeps_the_rest():
    llm, _ = llm_with([{"i": 0, "supported": True}])
    draft = "- RECO-2 is planned for the R25.2 release [1].\n- It will make everyone very happy indeed."
    r = run(grounding.check(draft, EV, llm))
    assert r.grounded_ratio == 0.5
    out = grounding.remove_unsupported(draft, r.unsupported)
    assert "planned" in out and "happy" not in out


def test_not_covered_statements_are_not_counted_as_claims():
    assert grounding.factual_sentences("The evidence does not mention a launch date for RECO-2.") == []


def acl_lookup(doc_id):
    return {d["doc_id"]: d for d in EV}.get(doc_id)


def test_output_acl_drops_other_program_sentence_without_naming_it():
    draft = "RECO-2 is planned for R25.2 [1]. The BMW NX variant adds gesture control [2]."
    r = output_acl.apply(draft, EV, ALICE, acl_lookup)
    assert "BMW" not in r["draft"] and "[1]" in r["draft"]
    assert r["notes"] == [output_acl.WITHHELD] and "BMW" not in r["notes"][0]


def test_pricing_redacted_unless_finance():
    draft = "HU-500 bom_cost_eur: 412.50 per unit [1]."
    assert "[restricted]" in output_acl.apply(draft, EV[:1], ALICE, acl_lookup)["draft"]
    assert "412.50" in output_acl.apply(draft, EV[:1], FIN, acl_lookup)["draft"]


def test_acl_change_after_caching_is_enforced():
    locked = lambda doc_id: {"acl_roles": ["safety"], "classification": "restricted", "programs": []}
    r = output_acl.apply("Fact [1].", EV[:1], ALICE, locked)
    assert r["status"] == "refused"


def test_deleted_source_counts_as_denied():
    r = output_acl.apply("Fact [1].", EV[:1], ALICE, lambda d: None)
    assert r["status"] == "refused"


def test_judge_weights_and_calibration():
    assert overall({"faithfulness": 1, "relevance": 1, "completeness": 1, "citation_precision": 1}) == 1.0
    assert overall({"faithfulness": 1}) == 0.4
    assert calibration_agreement([True, True, False, True], [True, False, False, True]) == 0.75


def test_trailing_citation_fragment_is_attached_to_its_sentence():
    s = grounding.factual_sentences("- Zone-FL provides the seat position signal to the app. [1].")
    assert len(s) == 1 and s[0].endswith("[1].")


def test_dates_are_not_mistaken_for_phone_numbers():
    from llmcore.guards import redact_pii
    assert redact_pii("Infotainment weekly 2026-10-02, release R25.2")[1] == []
    assert redact_pii("call +91 98450 12345")[1] == ["pii_redacted:phone"]