"""Context assembly: what the writer actually sees (doc section 4).

De-duplicate, re-check entitlements, cap the count and the token budget, number the evidence,
and keep degraded-source notes OUT of the evidence so the model cannot cite an error message.
"""
from __future__ import annotations

from ..acl import User, can_see
from .chunking import count_tokens


def assemble(hits: list[dict], user: User, max_items: int = 25, max_tokens: int = 6000,
             start_marker: int = 1) -> list[dict]:
    seen, out, used = set(), [], 0
    for h in sorted(hits, key=lambda x: -x.get("score", 0.0)):
        key = h.get("chunk_id") or h["doc_id"]
        if key in seen or not can_see(h, user):           # pre-generation filter (control 5)
            continue
        t = count_tokens(h["text"])
        if used + t > max_tokens:                          # lowest-scored items are dropped first
            continue
        seen.add(key)
        used += t
        out.append({**h, "marker": start_marker + len(out)})
        if len(out) >= max_items:
            break
    return out


def render(evidence: list[dict], max_chars_per_item: int = 1200) -> str:
    """[n] (source) title: text  -- a clearly delimited, numbered block."""
    lines = ["<evidence>"]
    for e in evidence:
        lines.append(f"[{e['marker']}] ({e['source']}) {e['title']}: {e['text'][:max_chars_per_item]}")
    lines.append("</evidence>")
    return "\n".join(lines)