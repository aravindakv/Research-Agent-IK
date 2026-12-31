
"""Step 4: ingestion parsers and their ACL splits."""
import json

import pytest

from svcload import load

parsers = load("ingestion", "parsers")


def test_product_pricing_goes_to_finance_only_chunk(tmp_path):
    p = tmp_path / "HU-501.json"
    p.write_text(json.dumps({"doc_id": "PROD-HU-501", "title": "HU-501 spec sheet", "ecu": "HU-501", "part_number": "123.456.789",
                             "soc": "X", "supplier_unit_price_eur": 412.5, "bom_cost_eur": 500, "acl_roles": ["engineering"],
                             "classification": "internal", "programs": []}))
    d = parsers.parse(p, "products")
    assert "supplier_unit_price_eur" not in d.chunks[0]["text"]
    assert d.chunks[1]["acl"]["acl_roles"] == ["finance", "program-mgmt"]
    assert d.chunks[1]["acl"]["classification"] == "confidential"


def test_report_safety_findings_are_restricted(tmp_path):
    p = tmp_path / "r.md"
    p.write_text("---\ndoc_id: REP-1\ntitle: ADAS weekly\nacl_roles: [engineering]\nclassification: internal\n---\n\n"
                 "# ADAS weekly\n\n## KPIs\n- Velocity 30\n\n## Safety findings\n- ISO 26262 review: open item\n")
    d = parsers.parse(p, "reports")
    restricted = [c for c in d.chunks if c.get("acl")]
    assert len(restricted) == 1 and restricted[0]["acl"]["classification"] == "restricted"
    assert all("ISO 26262" not in c["text"] for c in d.chunks if not c.get("acl"))


def test_missing_acl_defaults_to_internal_engineering(tmp_path):
    p = tmp_path / "w.md"
    p.write_text("---\ndoc_id: W1\ntitle: T\n---\n\n# T\n\nbody text here\n")
    assert parsers.parse(p, "wiki").acl == {"acl_roles": ["engineering"], "classification": "internal", "programs": []}


def test_meeting_decisions_get_own_chunk(tmp_path):
    p = tmp_path / "m.md"
    p.write_text("---\ndoc_id: M1\ntitle: Sync\n---\n\n# Sync\n\n## Discussion\n**A:** hello there\n\n"
                 "## Decisions\n- Ship OTA-NEXT in R25.2\n\n## Action items\n- ACME-1: Bob\n")
    texts = [c["text"] for c in parsers.parse(p, "meetings").chunks]
    assert any("Ship OTA-NEXT" in t for t in texts)


def test_unknown_source_rejected(tmp_path):
    with pytest.raises(ValueError):
        parsers.parse(tmp_path / "x.md", "nope")