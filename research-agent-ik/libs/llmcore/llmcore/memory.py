"""Memory as a retrieval layer (doc section 4, "Memory and web as retrieval layers").

- Answer cache: exact repeats within the same tenant, release and entitlement scope.
- Long-term memory: judge-approved answers; >= 0.95 similarity and still-fresh citations -> reuse,
  0.88-0.95 -> hint for the planner only, never evidence.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
from dataclasses import dataclass, field

from .acl import User, can_see, entitlement_key

REUSE_SIM, HINT_SIM = 0.95, 0.88
REMEMBER_MIN_JUDGE, REMEMBER_MIN_GROUNDED = 0.8, 0.9


def normalise(q: str) -> str:
    return re.sub(r"\s+", " ", q.lower().strip(" ?.!"))


def answer_cache_key(user: User, question: str) -> str:
    h = hashlib.sha256(normalise(question).encode()).hexdigest()
    return f"cache:ans:{user.tnt_id}:{user.release_id}:{entitlement_key(user)}:{h}"


class InMemoryCache:
    def __init__(self):
        self.d: dict[str, tuple[float, dict]] = {}

    def get(self, key):
        v = self.d.get(key)
        return v[1] if v and v[0] > time.time() else None

    def set(self, key, value, ttl=21600):
        self.d[key] = (time.time() + ttl, value)

    def delete(self, key):
        self.d.pop(key, None)


def cosine(a, b):
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / ((na * nb) or 1.0)


@dataclass
class MemoryEntry:
    tnt_id: str
    release_id: str
    query: str
    vec: list[float]
    answer_md: str
    citations: list[dict]
    judge_score: float
    feedback: int = 0
    created: float = field(default_factory=time.time)


class LongTermMemory:
    def __init__(self):
        self.entries: list[MemoryEntry] = []

    def remember(self, user: User, query, vec, answer, citations, judge_score, grounded_ratio) -> bool:
        if judge_score < REMEMBER_MIN_JUDGE or grounded_ratio < REMEMBER_MIN_GROUNDED:
            return False
        self.entries.append(MemoryEntry(user.tnt_id, user.release_id, query, vec, answer, citations, judge_score))
        return True

    def downvote(self, tnt_id: str, query: str) -> None:
        for e in self.entries:
            if e.tnt_id == tnt_id and e.query == query:
                e.feedback = -1

    def recall(self, user: User, vec, still_exists) -> dict:
        """Returns {"reuse": entry} | {"hint": entry} | {} for the caller to act on."""
        best, best_sim = None, 0.0
        for e in self.entries:
            if e.tnt_id != user.tnt_id or e.release_id != user.release_id or e.feedback < 0:
                continue
            if not all(can_see(c, user) for c in e.citations):       # entitlement-scoped reuse
                continue
            sim = cosine(vec, e.vec)
            if sim > best_sim:
                best, best_sim = e, sim
        if best is None:
            return {}
        fresh = all(still_exists(c["chunk_id"]) for c in best.citations)
        if best_sim >= REUSE_SIM and fresh:
            return {"reuse": best, "similarity": best_sim}
        if best_sim >= HINT_SIM:
            return {"hint": best, "similarity": best_sim}
        return {}