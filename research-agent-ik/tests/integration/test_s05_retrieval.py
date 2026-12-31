"""Step 5: hybrid retrieval with tenant, release and ACL filters in SQL."""
import time
import uuid
from pathlib import Path

import httpx

from conftest import ADMIN, CORPUS, SVC, ctx_headers


def search(q, **h):
    return httpx.post(SVC["retrieval"] + "/search", json=q, headers=ctx_headers(**h)).json()["hits"]


def test_context_headers_required():
    assert httpx.post(SVC["retrieval"] + "/search", json={"query": "x"}).status_code == 400


def test_results_respect_release_and_entitlements():
    hits = search({"query": "RECO-2 context-aware recommendations", "k": 30})
    assert hits
    for h in hits:
        assert h["release_id"] in ("R25.2", "_shared", "_web")
        assert h["classification"] in ("public", "internal")
        assert not h["programs"] or "audi-q6" in h["programs"]


def test_pricing_only_for_finance():
    q = {"query": "spec sheet part_number supplier_unit_price_eur bom_cost_eur", "k": 50, "sources": ["products"]}
    assert not any("supplier_unit_price_eur" in h["text"] for h in search(q))
    fin = search(q, user="fiona", roles="engineering,finance", clearance="confidential", programs="")
    assert any("supplier_unit_price_eur" in h["text"] for h in fin)


def test_tenants_are_isolated():
    hits = search({"query": "status initiative", "k": 30}, user="zoe", tnt="zenith-auto", release="Z1.1", programs="")
    assert hits and all(not h["doc_id"].startswith("ACME") for h in hits)


def test_exact_id_is_found():
    key = search({"query": "status initiative", "k": 30, "sources": ["jira"]})[0]["doc_id"]
    hits = search({"query": key, "k": 5})
    assert key in [h["doc_id"] for h in hits]                     # the ticket itself, not only pages citing it
    assert key in hits[0]["text"]                                 # the exact-id leg ranks mentions first


def test_added_content_becomes_searchable():
    token = "QUANTUMFLUX" + uuid.uuid4().hex[:6].upper()
    p = Path(CORPUS) / "acme-motors" / "R25.2" / "wiki" / f"zz-{token.lower()}.md"
    p.write_text(f"---\ndoc_id: WIKI-{token}\nsource: wiki\ntitle: {token} capacitor notes\nacl_roles: [engineering]\n"
                 f"classification: internal\nprograms: []\n---\n\n# {token}\n\nThe {token} module buffers OTA payloads.\n")
    assert httpx.post(SVC["ingestion"] + "/admin/ingest/file", json={"path": str(p)}, headers=ADMIN).status_code == 200
    for _ in range(30):
        if any(h["doc_id"] == f"WIKI-{token}" for h in search({"query": f"{token} module", "k": 5})):
            return
        time.sleep(0.5)
    raise AssertionError("new document never became searchable")