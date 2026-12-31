from conftest import ALICE, FIN, ZOE
from llmcore.rag.chunking import chunk_markdown, chunk_meeting, split_tokens
from llmcore.rag.context import assemble, render
from llmcore.rag.retrieval import rrf


def test_split_tokens_overlap():
    text = " ".join(f"w{i}" for i in range(1200))
    parts = split_tokens(text, size=200, overlap=30)
    assert len(parts) > 3
    assert parts[0].split()[-1] in parts[1].split()[:40]          # tail of one chunk starts the next


def test_markdown_chunks_carry_title_and_section():
    parts = chunk_markdown("OTA design", "Intro text here.\n## Architecture\nA/B partitions with delta updates.")
    assert parts[-1].startswith("OTA design > Architecture")


def test_meeting_decisions_get_their_own_chunk():
    md = "**Ana:** hello\n**Raj:** hi\n## Decisions\n- Use on-device ranking\n## Action items\n- ACME-12 by Fri"
    parts = chunk_meeting("Weekly", md)
    assert any(p.startswith("Weekly > Decisions") and "on-device" in p for p in parts)
    assert any(p.startswith("Weekly > Action items") for p in parts)


def test_rrf_rewards_agreement_and_weights_exact_ids():
    s = rrf({"vector": ["a", "b"], "keyword": ["b", "a"], "exact": ["c"]})
    assert s["c"] > s["a"] and abs(s["a"] - s["b"]) < 1e-9       # exact leg weighs double


def test_exact_vss_path_found(index):
    hits = index.search(ALICE, "Which apps consume Vehicle.Cabin.Seat.Row1.DriverSide.Position?", k=3)
    assert hits[0]["doc_id"] == "VSS-3"


def test_semantic_theme(index):
    ids = [h["doc_id"] for h in index.search(ALICE, "personalization and recommendation initiatives", k=5)]
    assert {"ROAD-1", "ACME-12"} & set(ids)


def test_tenant_and_release_isolation(index):
    ids = {h["doc_id"] for h in index.search(ALICE, "recommendations RECO-2 OTA", k=20)}
    assert "ZENI-1" not in ids and "ROAD-OLD" not in ids
    assert {h["doc_id"] for h in index.search(ZOE, "recommendations", k=20)} == {"ZENI-1"}


def test_acl_filters_programs_and_pricing(index):
    ids = {h["doc_id"] for h in index.search(ALICE, "BMW NX gesture bom cost supplier price", k=20)}
    assert "WIKI-BMW" not in ids and "PROD-HU500#pricing" not in ids
    assert "PROD-HU500#pricing" in {h["doc_id"] for h in index.search(FIN, "bom cost supplier price", k=20)}


def test_assemble_dedupes_filters_numbers_and_caps(index):
    hits = index.search(ALICE, "RECO-2 recommendations", k=10)
    leaked = {"chunk_id": "x", "doc_id": "WIKI-BMW", "source": "wiki", "title": "t", "text": "secret",
              "acl_roles": ["engineering"], "classification": "confidential", "programs": ["bmw-nx"], "score": 9}
    ev = assemble(hits + hits + [leaked], ALICE, max_items=3)
    assert len(ev) <= 3 and [e["marker"] for e in ev] == list(range(1, len(ev) + 1))
    assert all(e["doc_id"] != "WIKI-BMW" for e in ev)
    block = render(ev)
    assert block.startswith("<evidence>") and "[1] (" in block