"""Offline evaluation and the regression gate (doc section 6)."""
from __future__ import annotations

import json
from pathlib import Path


def recall_at_k(retrieved: list[str], expected: set[str], k: int = 10) -> float:
    return len(set(retrieved[:k]) & expected) / max(len(expected), 1)


def mrr(retrieved: list[str], expected: set[str]) -> float:
    for i, d in enumerate(retrieved, start=1):
        if d in expected:
            return 1.0 / i
    return 0.0


def load_golden(path: str | Path) -> list[dict]:
    """JSONL rows: {"question": ..., "expected_doc_ids": [...], "user": {...}}"""
    return [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]


def evaluate_retrieval(golden: list[dict], search) -> dict:
    """search(row) -> ordered list of doc ids."""
    r, m = [], []
    for row in golden:
        got = search(row)
        exp = set(row["expected_doc_ids"])
        r.append(recall_at_k(got, exp))
        m.append(mrr(got, exp))
    n = max(len(golden), 1)
    return {"recall@10": sum(r) / n, "mrr": sum(m) / n, "n": len(golden)}


def regression_gate(current: dict, baseline: dict, metrics=("recall@10", "judge_overall"),
                    max_drop: float = 0.05) -> tuple[bool, list[str]]:
    """Fail if any metric drops by more than max_drop (relative) against the last accepted run."""
    failures = []
    for m in metrics:
        if m in current and m in baseline and baseline[m] > 0:
            drop = (baseline[m] - current[m]) / baseline[m]
            if drop > max_drop:
                failures.append(f"{m} dropped {drop:.1%} ({baseline[m]:.3f} -> {current[m]:.3f})")
    return (not failures), failures