"""Output ACL gate (doc section 1, control 10): the last check before release.

Re-reads each cited source's CURRENT ACL (not the one captured at retrieval or caching time), drops
sentences supported only by sources the user may not see, strips their markers elsewhere, and redacts
field values that need a stronger role. Never names or counts withheld documents.
"""
from __future__ import annotations

import re
from typing import Callable

from .acl import User, can_see

WITHHELD = ("Some relevant material is restricted to other roles or programs, so it is not included. "
            "Ask the document owner for access if you need it.")
FIELD_RULES = [
    (r"(supplier_unit_price_eur|bom_cost_eur)\s*[:=]\s*[\d.,]+", {"finance", "program-mgmt"}),
    (r"(?:€|EUR)\s?\d[\d.,]*|\d[\d.,]*\s?(?:€|EUR)\b", {"finance", "program-mgmt"}),
    (r"\b(?:VIN|vin)[:\s]+[A-HJ-NPR-Z0-9]{17}\b", {"privacy-officer"}),
]


def apply(draft: str, citations: list[dict], user: User,
          current_acl: Callable[[str], dict | None]) -> dict:
    denied = set()
    for c in citations:
        acl = current_acl(c["doc_id"])                 # None = document gone -> deny
        if not acl or not can_see(acl, user):
            denied.add(c["marker"])
    lines = []
    for line in draft.split("\n"):
        kept = []
        for s in re.split(r"(?<=[.!?])\s+", line):
            marks = {int(m) for m in re.findall(r"\[(\d+)\]", s)}
            if marks and marks <= denied:
                continue
            for m in marks & denied:
                s = s.replace(f"[{m}]", "")
            kept.append(s)
        lines.append(" ".join(kept))
    md, redacted = "\n".join(lines), 0
    for pattern, allowed in FIELD_RULES:
        if not allowed & set(user.roles):
            md, n = re.subn(pattern, "[restricted]", md)
            redacted += n
    visible = [c for c in citations if c["marker"] not in denied]
    flags = ([f"acl_denied:{len(denied)}"] if denied else []) + ([f"acl_redacted:{redacted}"] if redacted else [])
    if citations and not visible:
        return {"status": "refused", "draft": "", "citations": [], "flags": flags + ["acl_nothing_visible"],
                "notes": ["I can't answer this for you: the relevant sources are restricted for your role or program."]}
    return {"status": "ok", "draft": md, "citations": visible, "flags": flags,
            "notes": [WITHHELD] if denied else []}