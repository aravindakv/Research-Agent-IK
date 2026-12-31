"""Source-aware chunking (doc section 4, "Ingestion choices").

Token counts use tiktoken when installed, else a 4-characters-per-token estimate.
"""
from __future__ import annotations

import re

try:
    import tiktoken
    _enc = tiktoken.get_encoding("cl100k_base")
    def count_tokens(s: str) -> int: return len(_enc.encode(s))
except Exception:  # pragma: no cover - fallback path
    def count_tokens(s: str) -> int: return max(1, len(s) // 4)


def split_tokens(text: str, size: int = 500, overlap: int = 60) -> list[str]:
    """Word-based windows of about `size` tokens with `overlap` tokens carried over."""
    words = text.split()
    if not words:
        return []
    chunks, cur, cur_tok = [], [], 0
    for w in words:
        t = count_tokens(w + " ")
        if cur and cur_tok + t > size:
            chunks.append(" ".join(cur))
            keep, kt = [], 0
            for x in reversed(cur):              # carry the last ~overlap tokens forward
                kt += count_tokens(x + " ")
                if kt > overlap:
                    break
                keep.insert(0, x)
            cur, cur_tok = keep, sum(count_tokens(x + " ") for x in keep)
        cur.append(w)
        cur_tok += t
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def chunk_markdown(title: str, md: str, size: int = 500, overlap: int = 60) -> list[str]:
    """Wiki, roadmaps, reports: split on ## headings, then by tokens; prefix 'Title > Section'."""
    parts = re.split(r"^##\s+", md, flags=re.M)
    out = []
    for i, part in enumerate(parts):
        if not part.strip():
            continue
        if i == 0:
            heading, body = "Intro", part
        else:
            heading, _, body = part.partition("\n")
        for piece in split_tokens(body, size, overlap):
            out.append(f"{title} > {heading.strip()}\n{piece}")
    return out


def chunk_meeting(title: str, md: str, turns_per_chunk: int = 10) -> list[str]:
    """Meetings: windows of speaker turns; Decisions and Action items always get their own chunk."""
    special = {}
    for name in ("Decisions", "Action items"):
        m = re.search(rf"^##\s+{name}\s*\n(.*?)(?=^##\s|\Z)", md, flags=re.M | re.S)
        if m:
            special[name] = m.group(1).strip()
            md = md.replace(m.group(0), "")
    turns = re.findall(r"^\*\*[^*]+:\*\*.*$", md, flags=re.M)
    out = [f"{title} > Discussion\n" + "\n".join(turns[i:i + turns_per_chunk])
           for i in range(0, len(turns), turns_per_chunk)]
    out += [f"{title} > {k}\n{v}" for k, v in special.items()]
    return out