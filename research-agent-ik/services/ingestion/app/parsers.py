"""Parsers and chunkers per source (Stage 2 sections 3 and 5). Adding a source = add one parser here and
one row in core.source_registry (requirement 11).

Each parser returns a ParsedDoc: document fields plus a list of chunk dicts. A chunk may carry its own ACL
(products: pricing split into a finance-only chunk; reports: safety findings split into a restricted chunk).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from llmcore.rag.chunking import chunk_markdown, chunk_meeting, count_tokens, split_tokens

ACL_KEYS = ("acl_roles", "classification", "programs")
DEFAULT_ACL = {"acl_roles": ["engineering"], "classification": "internal", "programs": []}


@dataclass
class ParsedDoc:
    doc_id: str
    source: str
    title: str
    acl: dict
    created_at: dt.datetime | None = None
    updated_at: dt.datetime | None = None
    meta: dict = field(default_factory=dict)
    chunks: list[dict] = field(default_factory=list)      # {"text", "acl"?, "meta"?}


def _ts(v) -> dt.datetime | None:
    if not v:
        return None
    if isinstance(v, dt.datetime):
        return v if v.tzinfo else v.replace(tzinfo=dt.timezone.utc)
    try:
        d = dt.datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _acl(d: dict) -> dict:
    out = {k: d.get(k, DEFAULT_ACL[k]) for k in ACL_KEYS}
    out["acl_roles"] = list(out["acl_roles"] or ["engineering"])
    out["programs"] = list(out["programs"] or [])
    return out


def split_front_matter(text: str) -> tuple[dict, str]:
    if text.startswith("---\n"):
        _, fm, body = text.split("---\n", 2)
        return yaml.safe_load(fm) or {}, body
    return {}, text


def parse_markdown(path: Path, source: str) -> ParsedDoc:
    fm, body = split_front_matter(path.read_text(errors="ignore"))
    title = fm.get("title") or path.stem
    doc = ParsedDoc(fm.get("doc_id") or f"{source}-{path.stem}", source, title, _acl(fm),
                    _ts(fm.get("created_at")), _ts(fm.get("updated_at")),
                    {k: fm[k] for k in ("tags", "related_ids", "author") if k in fm})
    if source == "meetings":
        doc.chunks = [{"text": t} for t in chunk_meeting(title, body)]
    elif source == "reports":
        m = re.search(r"^## Safety findings\s*\n(.*?)(?=^##\s|\Z)", body, flags=re.M | re.S)
        if m:                                             # safety findings are restricted to safety/legal
            body = body.replace(m.group(0), "")
            doc.chunks.append({"text": f"{title} > Safety findings\n{m.group(1).strip()}",
                               "acl": {"acl_roles": ["safety", "legal"], "classification": "restricted",
                                       "programs": doc.acl["programs"]}})
        doc.chunks = [{"text": t} for t in chunk_markdown(title, body)] + doc.chunks
    else:
        doc.chunks = [{"text": t} for t in chunk_markdown(title, body)]
    return doc


def parse_jira(path: Path, source: str = "jira") -> ParsedDoc:
    d = json.loads(path.read_text())
    return jira_to_doc(d)


def jira_to_doc(d: dict) -> ParsedDoc:
    head = (f"{d['key']} [{d.get('type')}] {d.get('title')}\nStatus: {d.get('status')} | Priority: {d.get('priority')} | "
            f"Component: {d.get('component')} | Initiative: {d.get('initiative')} | Assignee: {d.get('assignee')} | "
            f"Release: {d.get('release_id')}")
    doc = ParsedDoc(d["key"], "jira", f"{d['key']} {d.get('title', '')}", _acl(d), _ts(d.get("created_at")),
                    _ts(d.get("updated_at")),
                    {k: d.get(k) for k in ("status", "priority", "component", "initiative", "assignee", "type")})
    doc.chunks = [{"text": f"{head}\n{piece}"} for piece in split_tokens(d.get("description", ""), 400, 40)] or [{"text": head}]
    comments = d.get("comments") or []
    for i in range(0, len(comments), 5):                  # comment threads in groups of five
        body = "\n".join(f"{c['author']}: {c['body']}" for c in comments[i:i + 5])
        doc.chunks.append({"text": f"{d['key']} comments\n{body}"})
    return doc


def parse_product(path: Path, source: str = "products") -> ParsedDoc:
    d = json.loads(path.read_text())
    acl = _acl(d)
    spec = {k: v for k, v in d.items() if k not in ("supplier_unit_price_eur", "bom_cost_eur", *ACL_KEYS)}
    doc = ParsedDoc(d["doc_id"], "products", d.get("title", d["doc_id"]), acl, None, _ts(d.get("updated_at")),
                    {"ecu": d.get("ecu"), "part_number": d.get("part_number")})
    doc.chunks = [{"text": f"{doc.title}\n" + "\n".join(f"{k}: {v}" for k, v in spec.items()
                                                        if k not in ("doc_id", "source", "title"))}]
    if "supplier_unit_price_eur" in d:                    # commercial fields: finance / program management only
        doc.chunks.append({"text": f"{doc.title} pricing\npart_number: {d.get('part_number')}\n"
                                   f"supplier_unit_price_eur: {d['supplier_unit_price_eur']}\nbom_cost_eur: {d.get('bom_cost_eur')}",
                           "acl": {"acl_roles": ["finance", "program-mgmt"], "classification": "confidential",
                                   "programs": acl["programs"]}})
    return doc


def parse_single_json(path: Path, source: str) -> ParsedDoc:
    """signals, sdv-services, pipelines: one chunk per record, rendered as readable key/value text."""
    d = json.loads(path.read_text())
    lines = []
    for k, v in d.items():
        if k in ("doc_id", "source", *ACL_KEYS):
            continue
        lines.append(f"{k}: {json.dumps(v) if isinstance(v, (dict, list)) else v}")
    doc = ParsedDoc(d.get("doc_id") or path.stem, source, d.get("title") or path.stem, _acl(d), None,
                    _ts(d.get("updated_at")), {k: d[k] for k in ("initiative", "related_ids", "vss_path") if k in d})
    text = f"{doc.title} ({source})\n" + "\n".join(lines)
    doc.chunks = [{"text": t} for t in (split_tokens(text, 500, 40) if count_tokens(text) > 600 else [text])]
    return doc


PARSERS = {
    "wiki": parse_markdown, "wiki-public": parse_markdown, "meetings": parse_markdown,
    "roadmaps": parse_markdown, "reports": parse_markdown,
    "jira": parse_jira, "products": parse_product,
    "signals": parse_single_json, "sdv-services": parse_single_json, "pipelines": parse_single_json,
}


def parse(path: Path, source: str) -> ParsedDoc:
    if source not in PARSERS:
        raise ValueError(f"no parser for source {source}")
    return PARSERS[source](path, source)