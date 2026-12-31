"""Hybrid retrieval: vector + keyword + exact identifier, fused with Reciprocal Rank Fusion (doc section 4).

Two implementations of the same contract:
- InMemoryHybridIndex: pure Python, used by the tests and the demo.
- PGVECTOR_SQL: the production query for Postgres + pgvector + pg_trgm (Stage 3), run through tenant_conn.
Both filter by tenant, release, ACL and sources BEFORE ranking, so top-k is filled with usable chunks.
"""
from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field

from ..acl import User, allowed_levels, can_see

ID_RE = re.compile(r"\b(?:[A-Z]{4}-\d+|(?:VSS|SVC|PIPE)-\d+|Vehicle(?:\.[A-Za-z0-9]+)+|\d{3}\.\d{3}\.\d{3}[A-Z]?)\b")
RRF_K = 60
WEIGHTS = {"vector": 1.0, "keyword": 1.0, "exact": 2.0}


@dataclass
class Chunk:
    text: str
    doc_id: str
    source: str
    title: str
    tnt_id: str
    release_id: str
    acl_roles: list[str] = field(default_factory=lambda: ["engineering"])
    classification: str = "internal"
    programs: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    chunk_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    embedding: list[float] | None = None


def rrf(rankings: dict[str, list[str]], weights=WEIGHTS, k=RRF_K) -> dict[str, float]:
    """score(chunk) = sum over legs of weight / (k + rank). rank starts at 1."""
    scores: dict[str, float] = {}
    for leg, ids in rankings.items():
        for rank, cid in enumerate(ids, start=1):
            scores[cid] = scores.get(cid, 0.0) + weights.get(leg, 1.0) / (k + rank)
    return scores


def _tokens(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower())


class InMemoryHybridIndex:
    def __init__(self, embed_fn):
        self.embed_fn = embed_fn                 # sync callable text -> vector (HashEmbedder in tests)
        self.chunks: dict[str, Chunk] = {}
        self.df: Counter = Counter()

    def add(self, ch: Chunk) -> None:
        ch.embedding = self.embed_fn(f"{ch.title}\n{ch.text}")
        self.chunks[ch.chunk_id] = ch
        self.df.update(set(_tokens(ch.text)))

    def delete_doc(self, tnt_id: str, doc_id: str) -> None:
        for cid in [c for c, ch in self.chunks.items() if ch.tnt_id == tnt_id and ch.doc_id == doc_id]:
            del self.chunks[cid]

    def _visible(self, user: User, sources, releases):
        for ch in self.chunks.values():
            if ch.tnt_id != user.tnt_id or ch.release_id not in releases:
                continue
            if sources and ch.source not in sources:
                continue
            if not can_see(vars(ch), user):
                continue
            yield ch

    def search(self, user: User, query: str, k: int = 12, sources: list[str] | None = None,
               candidates: int = 40) -> list[dict]:
        releases = {user.release_id, "_shared", "_web"}
        pool = list(self._visible(user, sources, releases))
        if not pool:
            return []
        qv = self.embed_fn(query)
        vec = sorted(pool, key=lambda c: -sum(a * b for a, b in zip(qv, c.embedding)))[:candidates]
        qt = set(_tokens(query))
        n = len(self.chunks)

        def bm25ish(c: Chunk) -> float:
            tf = Counter(_tokens(c.text))
            return sum(tf[t] * math.log(1 + n / (1 + self.df[t])) for t in qt)
        kw = [c for c in sorted(pool, key=lambda c: -bm25ish(c)) if bm25ish(c) > 0][:candidates]
        ids = ID_RE.findall(query)
        exact = [c for c in pool if any(i.lower() in c.text.lower() for i in ids)][:20]
        scores = rrf({"vector": [c.chunk_id for c in vec], "keyword": [c.chunk_id for c in kw],
                      "exact": [c.chunk_id for c in exact]})
        top = sorted(scores, key=lambda cid: -scores[cid])[:k]
        return [{**{f: getattr(self.chunks[c], f) for f in ("chunk_id", "doc_id", "source", "title", "text",
                                                              "release_id", "acl_roles", "classification",
                                                              "programs", "meta")},
                 "score": scores[c]} for c in top]


# Production equivalent (Stage 3). $1 qvec, $2 tnt, $3 releases, $4 roles+all, $5 sources, $6 since,
# $7 query text, $8 k, $9 allowed levels, $10 programs, $11 ILIKE patterns for exact ids.
ACL_WHERE = """tnt_id = $2 AND release_id = ANY($3) AND acl_roles && $4 AND classification = ANY($9)
  AND (programs = '{}' OR programs && $10) AND ($5::text[] IS NULL OR source = ANY($5))
  AND ($6::timestamptz IS NULL OR doc_updated_at >= $6)"""
PGVECTOR_SQL = f"""
WITH v AS (SELECT chunk_id, row_number() OVER (ORDER BY embedding <=> $1) AS r FROM vec.chunks
           WHERE {ACL_WHERE} ORDER BY embedding <=> $1 LIMIT 40),
k AS (SELECT chunk_id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q) DESC) AS r
      FROM vec.chunks, websearch_to_tsquery('english', $7) q WHERE {ACL_WHERE} AND tsv @@ q
      ORDER BY ts_rank_cd(tsv, q) DESC LIMIT 40),
e AS (SELECT chunk_id, row_number() OVER (ORDER BY doc_updated_at DESC NULLS LAST) AS r FROM vec.chunks
      WHERE {ACL_WHERE} AND cardinality($11::text[]) > 0 AND text ILIKE ANY($11) LIMIT 20),
f AS (SELECT chunk_id, sum(w / ({RRF_K} + r)) AS score FROM (
        SELECT chunk_id, r, 1.0 AS w FROM v UNION ALL SELECT chunk_id, r, 1.0 FROM k
        UNION ALL SELECT chunk_id, r, 2.0 FROM e) u GROUP BY chunk_id)
SELECT c.chunk_id, c.doc_id, c.source, c.release_id, c.text, c.meta, c.acl_roles, c.classification,
       c.programs, d.title, f.score
FROM f JOIN vec.chunks c ON c.chunk_id = f.chunk_id AND c.tnt_id = $2
JOIN vec.documents d ON d.tnt_id = c.tnt_id AND d.doc_id = c.doc_id AND d.release_id = c.release_id
ORDER BY f.score DESC LIMIT $8"""


async def pg_search(con, user: User, query: str, qvec, k=12, sources=None, since=None) -> list[dict]:
    """Run PGVECTOR_SQL on a connection opened with tenant_conn (RLS settings already applied)."""
    await con.execute("SET LOCAL hnsw.ef_search = 100")
    rows = await con.fetch(PGVECTOR_SQL, qvec, user.tnt_id, [user.release_id, "_shared", "_web"],
                           list(user.roles) + ["all"], sources, since, query, k,
                           allowed_levels(user.clearance), list(user.programs),
                           [f"%{m}%" for m in ID_RE.findall(query)])
    return [dict(r) | {"chunk_id": str(r["chunk_id"])} for r in rows]