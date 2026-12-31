"""Short-term (Redis) and long-term (pgvector) memory, plus the entitlement-scoped answer cache (Stage 6).

STM   stm:{thread_id}               last 10 turns, 24 h
Cache cache:ans:{tnt}:{rel}:{ent}:{h} final answer for exact repeats, 6 h; cache:byq:{query_id} -> key
LTM   vec.memory_long               judge-approved answers; >=0.95 reuse (if citations still visible), >=0.88 hint
"""
from __future__ import annotations

import json

from common.acl import can_see, entitlement_key
from common.db import tenant_conn
from llmcore.memory import HINT_SIM, REMEMBER_MIN_GROUNDED, REMEMBER_MIN_JUDGE, REUSE_SIM, normalise

import hashlib


def cache_key(ctx, question: str) -> str:
    h = hashlib.sha256(normalise(question).encode()).hexdigest()
    return f"cache:ans:{ctx.tnt_id}:{ctx.release_id}:{entitlement_key(ctx)}:{h}"


async def stm_history(redis, thread_id: str, n: int = 6) -> list[dict]:
    return [json.loads(x) for x in await redis.lrange(f"stm:{thread_id}", -n, -1)]


async def stm_append(redis, thread_id: str, question: str, answer_md: str):
    key = f"stm:{thread_id}"
    p = redis.pipeline()
    p.rpush(key, json.dumps({"q": question, "a": answer_md[:1500]}))
    p.ltrim(key, -10, -1)
    p.expire(key, 86400)
    await p.execute()


async def ltm_recall(ctx, qvec) -> dict:
    async with tenant_conn(ctx) as con:
        row = await con.fetchrow(
            """SELECT memory_id, query, answer_md, citations, judge_score, 1 - (embedding <=> $1) AS sim
               FROM vec.memory_long WHERE tnt_id=$2 AND release_id=$3 AND coalesce(feedback, 0) >= 0
                 AND (expires_at IS NULL OR expires_at > now())
               ORDER BY embedding <=> $1 LIMIT 1""", qvec, ctx.tnt_id, ctx.release_id)
        if not row:
            return {}
        cits = json.loads(row["citations"]) if isinstance(row["citations"], str) else row["citations"]
        ids = [c["chunk_id"] for c in cits if c.get("chunk_id")]
        live = {str(r["chunk_id"]): dict(r) for r in await con.fetch(
            "SELECT chunk_id, acl_roles, classification, programs FROM vec.chunks WHERE tnt_id=$1 AND chunk_id = ANY($2::uuid[])",
            ctx.tnt_id, ids)} if ids else {}
    entry = {"query": row["query"], "answer_md": row["answer_md"], "citations": cits, "sim": float(row["sim"])}
    fresh = all(c.get("chunk_id") in live and can_see(live[c["chunk_id"]], ctx) for c in cits if c.get("chunk_id"))
    visible = all(can_see(c, ctx) for c in cits)
    if entry["sim"] >= REUSE_SIM and fresh and visible:
        return {"reuse": entry}
    if entry["sim"] >= HINT_SIM and visible:
        return {"hint": entry}
    return {}


async def ltm_remember(ctx, question, qvec, answer_md, citations, judge_score, grounded) -> bool:
    if judge_score < REMEMBER_MIN_JUDGE or grounded < REMEMBER_MIN_GROUNDED:
        return False
    async with tenant_conn(ctx) as con:
        await con.execute(
            """INSERT INTO vec.memory_long (tnt_id, release_id, user_id, query, answer_md, citations, judge_score,
                 embedding, expires_at) VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8, now() + interval '30 days')""",
            ctx.tnt_id, ctx.release_id, ctx.user_id, question, answer_md, json.dumps(citations, default=str),
            judge_score, qvec)
    return True