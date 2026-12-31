"""Grounding check (doc section 5, layers 2-5).

Layer 2: a factual sentence with no citation, or a citation to no evidence item, is unsupported (no LLM call).
Layer 3: each remaining claim is verified against the text of the evidence it cites (one batched call).
Layer 4: below the threshold, the caller asks the writer for one rewrite listing the unsupported sentences.
Layer 5: whatever is still unsupported afterwards is removed with remove_unsupported().
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .prompts import GROUNDING

CITE = re.compile(r"\[(\d+)\]")
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


@dataclass
class GroundingResult:
    grounded_ratio: float
    unsupported: list[str] = field(default_factory=list)
    cited_markers: list[int] = field(default_factory=list)
    checked: int = 0


def factual_sentences(md: str) -> list[str]:
    """Sentences worth checking: skip headings, very short fragments and explicit 'not covered' statements."""
    out = []
    for line in md.split("\n"):
        line = line.strip().lstrip("-*0123456789. ").strip()
        if not line or line.startswith("#"):
            continue
        parts = []
        for s in SENT_SPLIT.split(line):          # "... seat-comfort-app. [4]." -> attach [4] to the sentence
            if parts and re.fullmatch(r"(\[\d+\])+\.?", s.strip()):
                parts[-1] = parts[-1].rstrip(".") + " " + s.strip()
            else:
                parts.append(s)
        for s in parts:
            s = s.strip()
            if len(s) < 25 or re.search(r"\b(not covered|no evidence|does not (say|mention|cover))\b", s, re.I):
                continue
            out.append(s)
    return out


async def check(draft: str, evidence: list[dict], llm, evidence_chars: int = 600) -> GroundingResult:
    ev = {e["marker"]: e for e in evidence}
    sents = factual_sentences(draft)
    unsupported, claims = [], []
    for i, s in enumerate(sents):
        marks = [int(m) for m in CITE.findall(s)]
        if not marks or any(m not in ev for m in marks):          # layer 2: missing / dangling citation
            unsupported.append(s)
            continue
        claims.append({"i": i, "claim": CITE.sub("", s).strip(),
                       "evidence": " ".join(ev[m]["text"][:evidence_chars] for m in marks)})
    if claims:                                                    # layer 3: claim-level entailment
        r = await llm.json("ground", GROUNDING, json.dumps(claims), max_tokens=60 * len(claims) + 40)
        verdict = {x["i"]: x["supported"] for x in r.get("results", [])}
        unsupported += [sents[c["i"]] for c in claims if not verdict.get(c["i"], False)]
    ratio = 1 - len(unsupported) / max(len(sents), 1)
    cited = sorted({int(m) for m in CITE.findall(draft)} & set(ev))
    return GroundingResult(ratio, unsupported, cited, len(sents))


def remove_unsupported(draft: str, unsupported: list[str]) -> str:
    for s in unsupported:
        if s in draft:
            draft = draft.replace(s, "")
        else:                                                     # sentence was re-joined from fragments
            head = s.rsplit(" [", 1)[0]
            draft = re.sub(re.escape(head) + r"\.?\s*(\[\d+\])*\.?", "", draft)
    draft = re.sub(r"^[-*]\s*(\[\d+\]\s*)*\.?\s*$", "", draft, flags=re.M)   # drop bullets left empty
    return re.sub(r"\n{3,}", "\n\n", draft).strip()