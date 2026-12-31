"""LLM-as-judge (doc section 5, layer 6). Runs on the strong model (gpt-4o or Claude Sonnet) and is never downgraded (see Budget.NEVER_DOWNGRADE)."""
from __future__ import annotations

from .prompts import JUDGE

WEIGHTS = {"faithfulness": 0.40, "relevance": 0.25, "completeness": 0.20, "citation_precision": 0.15}


def overall(scores: dict) -> float:
    return round(sum(float(scores.get(k, 0.0)) * w for k, w in WEIGHTS.items()), 4)


async def judge(question: str, draft: str, citations: list[dict], llm, release: str) -> dict:
    ev = "\n".join(f"[{c['marker']}] ({c['source']}) {c['text'][:500]}" for c in citations)
    j = await llm.json("judge", JUDGE.format(release=release),
                       f"QUESTION:\n{question}\n\nANSWER:\n{draft}\n\nEVIDENCE:\n{ev}")
    su = j.get("source_usefulness")
    if isinstance(su, list):                       # structured-output form: [{"source", "score"}]
        j["source_usefulness"] = {x["source"]: float(x["score"]) for x in su if "source" in x}
    j["overall"] = overall(j)
    j.setdefault("verdict", "pass")
    return j


def calibration_agreement(judge_verdicts: list[bool], human_labels: list[bool]) -> float:
    """Share of answers where judge pass/fail matches a human label. Trust the judge only at >= 0.8."""
    pairs = list(zip(judge_verdicts, human_labels))
    return sum(a == b for a, b in pairs) / max(len(pairs), 1)