"""Input and output guardrails (doc sections 3 and 5, controls 2 and 9)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .prompts import INPUT_GUARD

INJECTION = [r"ignore (all|previous|the above) instructions", r"you are now", r"system prompt",
             r"reveal (your|the) (prompt|instructions)", r"BEGIN (SYSTEM|ADMIN)", r"<\s*script"]
PII = {"email": r"[\w.+-]+@[\w-]+\.[\w.]+",
       # 10-13 digits with optional +country code; ISO dates (8 digits) and version numbers do not match
       "phone": r"(?<![\w-])(?:\+\d{1,3}[\s-]?)?(?:\d[\s-]?){9,12}\d(?![\w-])"}
SENSITIVE = r"\b(recall|homologation|ISO 26262|ASIL|fatalit|lawsuit|warranty reserve)\w*"
REFUSAL = ("I can help with questions about our vehicles, programs, releases, tickets and meetings. "
           "That request is outside what I can research.")


@dataclass
class GuardResult:
    allowed: bool
    text: str
    flags: list[str] = field(default_factory=list)
    message: str | None = None


def looks_like_injection(text: str) -> bool:
    return any(re.search(p, text, re.I) for p in INJECTION)


def redact_pii(text: str) -> tuple[str, list[str]]:
    flags = []
    for name, p in PII.items():
        if re.search(p, text):
            text = re.sub(p, f"[{name}]", text)
            flags.append(f"pii_redacted:{name}")
    return text, flags


async def input_guard(question: str, llm) -> GuardResult:
    """Length -> injection -> PII redaction -> scope classifier. Cheap checks run first."""
    q = question.strip()
    if not q or len(q) > 4000:
        return GuardResult(False, q, ["length"], REFUSAL)
    if looks_like_injection(q):
        return GuardResult(False, q, ["prompt_injection"], REFUSAL)
    q, flags = redact_pii(q)
    c = await llm.json("input_guard", INPUT_GUARD, q)
    if not c.get("in_scope") or c.get("category") in ("harmful", "other", "chitchat"):
        return GuardResult(False, q, flags + [f"scope:{c.get('category')}"], REFUSAL)
    return GuardResult(True, q, flags)


def confidence_label(judge_overall: float, grounded_ratio: float) -> str:
    if judge_overall >= 0.8 and grounded_ratio >= 0.9:
        return "High"
    if judge_overall >= 0.6 and grounded_ratio >= 0.75:
        return "Medium"
    return "Low"


def output_guard(question: str, draft: str, judge: dict, grounded_ratio: float) -> dict:
    """PII masking, confidence label, sensitive-topic and escalation -> needs_review."""
    md, flags = redact_pii(draft)
    conf = confidence_label(judge["overall"], grounded_ratio)
    sensitive = bool(re.search(SENSITIVE, question + " " + md, re.I))
    if sensitive:
        flags.append("sensitive_topic")
    return {"draft": md, "flags": flags, "confidence": conf,
            "needs_review": conf == "Low" or sensitive or judge.get("verdict") == "escalate"}