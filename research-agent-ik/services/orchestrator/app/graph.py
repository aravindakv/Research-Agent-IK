r"""The Plan -> Act -> Observe research graph (Stage 6, requirements 5, 6, 9, 12).

input_guard -> load_context -> plan -> act -> observe -(replan)-> plan
                    |                             \-> synthesize -> ground -(rewrite once)-> synthesize
                    | cache / memory reuse                             \-> judge -(revise once)-> synthesize
                    v                                                         \-> output_guard -> output_acl
               output_acl                                                              -> hitl_gate | finalize
Refusals go to `refuse`. Every node publishes progress and opens a span.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from common.acl import can_see
from common.context import current_ctx
from common.db import tenant_conn
from common.errors import CircuitOpen, UpstreamError, friendly
from common.llm import embed_batch
from llmcore import grounding, guards
from llmcore import judge as judge_mod
from llmcore import output_acl as oacl
from llmcore.prompts import OBSERVER, PLANNER, REWRITE_SUFFIX, WRITER
from llmcore.rag.context import assemble, render

from . import memory
from .harness import HARNESS

GRAPH_VERSION = "ra-ik-graph-1.0"
TOOLS = {"search", "jira_search", "web_search"}
SOURCE_OF = {"search": "retrieval", "jira_search": "jira", "web_search": "web"}
REFUSE_SCOPE = guards.REFUSAL


class S(TypedDict, total=False):
    run_id: str
    question: str
    history: list
    hint: str
    observations: list
    steps: list
    evidence: list
    notes: list
    degraded: list
    iteration: int
    coverage: float
    next: str
    draft: str
    citations: list
    unsupported: list
    grounded_ratio: float
    rewrites: int
    judge: dict
    revisions: int
    confidence: str
    flags: list
    needs_review: bool
    status: str
    answer_md: str
    source: str            # pipeline | cache | memory
    review: dict
    refusal: str


def H(state):
    return HARNESS[state["run_id"]]


def node(name):
    def deco(fn):
        async def wrapped(state: S) -> dict:
            h = H(state)
            current_ctx.set(h.ctx)
            await h.progress(name)
            async with h.tracer.span(f"node.{name}", kind="internal", node=name):
                return await fn(state, h)
        wrapped.__name__ = name
        return wrapped
    return deco


def uniq(xs):
    return list(dict.fromkeys(xs))


# ---------------------------------------------------------------- 1. input guard
@node("input_guard")
async def input_guard(state, h):
    g = await guards.input_guard(state["question"], h.llm)
    for f in g.flags:
        await h.guardrail("input", f, "refuse" if not g.allowed else "redact")
    if not g.allowed:
        return {"status": "refused", "refusal": g.message, "flags": g.flags}
    return {"question": g.text, "flags": g.flags, "notes": [], "degraded": [], "evidence": [], "observations": [],
            "iteration": 0, "rewrites": 0, "revisions": 0, "source": "pipeline"}


# ---------------------------------------------------------------- 2. memory and cache
@node("load_context")
async def load_context(state, h):
    hist = await memory.stm_history(h.redis, h.ctx.thread_id or h.ctx.session_id)
    cached = await h.redis.get(memory.cache_key(h.ctx, state["question"]))
    if cached:
        c = json.loads(cached)
        return {"history": hist, "draft": c["draft"], "citations": c["citations"], "confidence": c["confidence"],
                "grounded_ratio": c["grounded_ratio"], "judge": c["judge"], "source": "cache", "needs_review": False}
    qvec = (await embed_batch([state["question"]], h.provider, h.redis))[0]
    m = await memory.ltm_recall(h.ctx, qvec)
    if "reuse" in m:
        e = m["reuse"]
        return {"history": hist, "draft": e["answer_md"], "citations": e["citations"], "confidence": "High",
                "grounded_ratio": 1.0, "judge": {"overall": 0.9, "verdict": "pass"}, "source": "memory",
                "needs_review": False}
    hint = f"A similar earlier question was: {m['hint']['query']}" if "hint" in m else ""
    return {"history": hist, "hint": hint}


def after_context(state):
    return "output_acl" if state.get("source") in ("cache", "memory") else "plan"


# ---------------------------------------------------------------- 3. plan
async def health_text(h) -> tuple[str, dict]:
    states = {s: await h.tools.state(h.ctx.tnt_id, s) for s in ("retrieval", "jira", "web")}
    useful = await h.redis.hgetall(f"srcq:{h.ctx.tnt_id}")
    txt = ", ".join(f"{s}: {st}" + (f" (usefulness {float(useful[s]):.2f})" if s in useful else "")
                    for s, st in states.items())
    return txt, states


@node("plan")
async def plan(state, h):
    h.budget.next_iteration()
    health, _ = await health_text(h)
    obs = "; ".join(state.get("observations", [])[-5:]) or "none"
    system = PLANNER.format(release=h.ctx.release_id, health=health, observations=obs)
    hist = "\n".join(f"Earlier Q: {t['q']}" for t in state.get("history", [])[-3:])
    user = f"QUESTION: {state['question']}\n{state.get('hint', '')}\n{hist}".strip()
    p = await h.llm.json("plan", system, user)
    steps = [s for s in p.get("steps", []) if s.get("tool") in TOOLS][:5]
    return {"steps": steps, "iteration": state.get("iteration", 0) + 1, "next": "synthesize" if p.get("done") else "act"}


def after_plan(state):
    return "synthesize" if state.get("next") == "synthesize" or not state.get("steps") else "act"


# ---------------------------------------------------------------- 4. act
async def run_step(h, step, notes, degraded):
    tool, args = step["tool"], dict(step.get("args") or {})
    if tool == "search":
        args.setdefault("query", step.get("purpose") or "")
        args.setdefault("k", 12)
    try:
        data = await h.tools.call(tool, args)
        return data.get("hits") or data.get("items") or []
    except UpstreamError as e:
        notes.append(friendly(e))
        degraded.append(e.source)
        if tool == "jira_search":                     # graceful fallback: the indexed (possibly stale) copy
            try:
                data = await h.tools.call("search", {"query": args.get("jql", "") + " " + step.get("purpose", ""),
                                                     "k": 10, "sources": ["jira"]})
                notes.append("I used the indexed copy of Jira instead, which may be a few hours out of date.")
                return data.get("hits", [])
            except UpstreamError:
                return []
        return []


@node("act")
async def act(state, h):
    notes, degraded = list(state.get("notes", [])), list(state.get("degraded", []))
    results = await asyncio.gather(*[run_step(h, s, notes, degraded) for s in state.get("steps", [])])
    pool = {(e.get("chunk_id") or e["doc_id"]): e for e in state.get("evidence", [])}
    dropped = 0
    for hits in results:
        for e in hits:
            if not can_see(e, h.ctx):                 # never trust a tool to have filtered
                dropped += 1
                continue
            if guards.looks_like_injection(e.get("text", "")):
                await h.guardrail("evidence", "prompt_injection", "dropped", {"doc_id": e.get("doc_id")})
                continue
            key = e.get("chunk_id") or e["doc_id"]
            if key not in pool or e.get("meta", {}).get("live"):   # live data beats the indexed copy
                pool[key] = e
    if dropped:
        await h.guardrail("evidence", "acl_filtered", "dropped", {"count": dropped})
    obs = list(state.get("observations", [])) + [
        f"{s['tool']}({json.dumps(s.get('args', {}))[:80]}) -> {len(r)} results" for s, r in zip(state.get("steps", []), results)]
    return {"evidence": list(pool.values()), "notes": uniq(notes), "degraded": uniq(degraded), "observations": obs}


# ---------------------------------------------------------------- 5. observe
@node("observe")
async def observe(state, h):
    previews = "\n".join(f"- ({e['source']}) {e.get('title', '')}: {e['text'][:160]}"
                         for e in sorted(state["evidence"], key=lambda x: -x.get("score", 0))[:15])
    o = await h.llm.json("observe", OBSERVER, f"QUESTION: {state['question']}\nEVIDENCE PREVIEWS:\n{previews or 'none'}")
    nxt = o.get("next", "synthesize")
    if nxt == "replan" and state.get("iteration", 1) >= h.budget.limits.max_iterations:
        nxt = "synthesize"
    obs = list(state.get("observations", [])) + ([f"gaps: {', '.join(o.get('gaps', []))}"] if o.get("gaps") else [])
    return {"coverage": float(o.get("coverage", 0)), "next": nxt, "observations": obs}


def after_observe(state):
    return "plan" if state.get("next") == "replan" else "synthesize"


# ---------------------------------------------------------------- 6. synthesize
@node("synthesize")
async def synthesize(state, h):
    ev = assemble(state.get("evidence", []), h.user)
    system = WRITER
    if state.get("unsupported"):
        system += REWRITE_SUFFIX.format(unsupported="\n".join(f"- {s}" for s in state["unsupported"]))
    if state.get("judge", {}).get("issues") and state.get("revisions"):
        system += "\n\nA reviewer found these issues; fix them:\n" + "\n".join(f"- {i}" for i in state["judge"]["issues"])
    user = f"QUESTION: {state['question']}\nRELEASE: {h.ctx.release_id}\n{render(ev)}"
    w = await h.llm.json("synthesize", system, user)
    cits = [{k: e.get(k) for k in ("marker", "chunk_id", "doc_id", "source", "title", "text", "release_id",
                                   "acl_roles", "classification", "programs", "meta")} for e in ev]
    return {"draft": w.get("answer_md", ""), "citations": cits}


# ---------------------------------------------------------------- 7. ground
@node("ground")
async def ground(state, h):
    g = await grounding.check(state["draft"], state["citations"], h.llm)
    if g.grounded_ratio < 0.7 and state.get("rewrites", 0) == 0:
        await h.guardrail("output", "grounding_low", "rewrite", {"ratio": g.grounded_ratio})
        return {"unsupported": g.unsupported, "rewrites": 1, "grounded_ratio": g.grounded_ratio, "next": "rewrite"}
    draft = grounding.remove_unsupported(state["draft"], g.unsupported) if g.unsupported else state["draft"]
    if g.unsupported:
        await h.guardrail("output", "unsupported_removed", "remove", {"count": len(g.unsupported)})
    used = set(int(m) for m in re.findall(r"\[(\d+)\]", draft))
    return {"draft": draft, "grounded_ratio": g.grounded_ratio, "unsupported": [], "next": "judge",
            "citations": [c for c in state["citations"] if c["marker"] in used]}


def after_ground(state):
    return "synthesize" if state.get("next") == "rewrite" else "judge"


# ---------------------------------------------------------------- 8. judge (+ feedback loop on sources)
@node("judge")
async def judge(state, h):
    j = await judge_mod.judge(state["question"], state["draft"], state["citations"], h.llm, h.ctx.release_id)
    await h.tracer.emit("evaluations", dict(
        eval_id=str(uuid.uuid4()), run_id=h.ctx.run_id, query_id=h.ctx.query_id, evaluator="judge",
        faithfulness=j.get("faithfulness"), relevance=j.get("relevance"), completeness=j.get("completeness"),
        citation_precision=j.get("citation_precision"), overall=j["overall"], verdict=j.get("verdict"),
        rationale="; ".join(j.get("issues", []))[:1000], created_at=time.time()))
    for src, score in (j.get("source_usefulness") or {}).items():       # EWMA usefulness steers the planner
        key = f"srcq:{h.ctx.tnt_id}"
        old = float(await h.redis.hget(key, src) or score)
        await h.redis.hset(key, src, round(0.8 * old + 0.2 * float(score), 3))
    if j.get("verdict") == "revise" and state.get("revisions", 0) == 0:
        return {"judge": j, "revisions": 1, "next": "revise"}
    return {"judge": j, "next": "output_guard"}


def after_judge(state):
    return "synthesize" if state.get("next") == "revise" else "output_guard"


# ---------------------------------------------------------------- 9. output guard
@node("output_guard")
async def output_guard(state, h):
    o = guards.output_guard(state["question"], state["draft"], state["judge"], state.get("grounded_ratio", 0))
    for f in o["flags"]:
        await h.guardrail("output", f, "flag")
    return {"draft": o["draft"], "confidence": o["confidence"], "needs_review": o["needs_review"],
            "flags": uniq(state.get("flags", []) + o["flags"])}


# ---------------------------------------------------------------- 10. output ACL (always, also for cache/memory)
@node("output_acl")
async def output_acl(state, h):
    cits = state.get("citations", [])
    chunk_ids = [c["chunk_id"] for c in cits if c.get("chunk_id")]
    async with tenant_conn(h.ctx) as con:
        rows = await con.fetch("SELECT chunk_id, acl_roles, classification, programs FROM vec.chunks "
                               "WHERE tnt_id=$1 AND chunk_id = ANY($2::uuid[])", h.ctx.tnt_id, chunk_ids) if chunk_ids else []
    current = {str(r["chunk_id"]): dict(r) for r in rows}
    keyed = []
    for c in cits:
        k = c.get("chunk_id") or f"live:{c['doc_id']}"
        if not c.get("chunk_id"):                       # live tool item: ACL as just returned by the source
            current[k] = {x: c.get(x) for x in ("acl_roles", "classification", "programs")}
        keyed.append({**c, "doc_id": k})
    r = oacl.apply(state.get("draft", ""), keyed, h.user, lambda k: current.get(k))
    back = {c["marker"]: c for c in cits}
    visible = [back[c["marker"]] for c in r["citations"]]
    for f in r["flags"]:
        await h.guardrail("output", f, "acl")
    out = {"draft": r["draft"], "citations": visible, "notes": uniq(state.get("notes", []) + r["notes"]),
           "flags": uniq(state.get("flags", []) + r["flags"])}
    if r["status"] == "refused":
        out |= {"status": "refused", "refusal": r["notes"][0]}
    return out


def after_acl(state):
    if state.get("status") == "refused":
        return "refuse"
    return "hitl_gate" if state.get("needs_review") else "finalize"


# ---------------------------------------------------------------- 11. human in the loop
@node("hitl_gate")
async def hitl_gate(state, h):
    review = state.get("review")
    if not review:
        levels = ["public", "internal", "confidential", "restricted"]
        max_cls = max((c.get("classification") or "internal" for c in state["citations"]), key=levels.index, default="internal")
        progs = sorted({p for c in state["citations"] for p in (c.get("programs") or [])})
        async with tenant_conn(h.ctx) as con:
            rid = await con.fetchval(
                """INSERT INTO core.hitl_reviews (query_id, thread_id, reason, draft_md, max_classification, programs)
                   VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT (query_id) DO UPDATE SET draft_md=EXCLUDED.draft_md
                   RETURNING review_id""",
                uuid.UUID(h.ctx.query_id), f"{h.ctx.thread_id}:{h.ctx.query_id}",
                ",".join(state.get("flags", [])) or f"confidence:{state.get('confidence')}", state["draft"], max_cls, progs)
            await con.execute("UPDATE core.queries SET status='awaiting_review' WHERE query_id=$1", uuid.UUID(h.ctx.query_id))
        review = {"review_id": str(rid)}
    decision = interrupt({"review_id": review["review_id"], "draft": state["draft"]})
    review = {**review, **decision}
    if decision.get("decision") == "reject":
        return {"review": review, "status": "refused",
                "refusal": "A reviewer did not approve this answer. Please contact the document owners or rephrase."}
    draft = decision.get("edited_md") or state["draft"]
    return {"review": review, "draft": draft, "flags": uniq(state.get("flags", []) + ["human_reviewed"])}


def after_hitl(state):
    return "refuse" if state.get("status") == "refused" else "finalize"


# ---------------------------------------------------------------- 12. finalize / refuse
def compose(state) -> str:
    md = state.get("draft", "").strip()
    notes = state.get("notes", [])
    if notes:
        md += "\n\n> " + "\n> ".join(notes)
    return md


async def persist(h, state, status: str, md: str):
    qid = uuid.UUID(h.ctx.query_id)
    j = state.get("judge") or {}
    async with tenant_conn(h.ctx) as con:
        aid = await con.fetchval(
            """INSERT INTO core.answers (query_id, body_md, confidence, grounded_ratio, judge_score, notes, degraded_sources)
               VALUES ($1,$2,$3,$4,$5,$6,$7)
               ON CONFLICT (query_id) DO UPDATE SET body_md=EXCLUDED.body_md, confidence=EXCLUDED.confidence,
                 grounded_ratio=EXCLUDED.grounded_ratio, judge_score=EXCLUDED.judge_score, notes=EXCLUDED.notes,
                 degraded_sources=EXCLUDED.degraded_sources, version=core.answers.version + 1
               RETURNING answer_id""",
            qid, md, state.get("confidence"), state.get("grounded_ratio"), j.get("overall"), state.get("notes", []),
            state.get("degraded", []))
        await con.execute("DELETE FROM core.citations WHERE answer_id=$1", aid)
        await con.executemany(
            "INSERT INTO core.citations (answer_id, marker, doc_id, chunk_id, source, title, snippet, url, release_id) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
            [(aid, c["marker"], c["doc_id"], uuid.UUID(c["chunk_id"]) if c.get("chunk_id") else None, c["source"],
              c.get("title"), (c.get("text") or "")[:300], (c.get("meta") or {}).get("url"), c.get("release_id"))
             for c in state.get("citations", [])])
        await con.execute("UPDATE core.queries SET status=$2, completed_at=now() WHERE query_id=$1", qid, status)
    return str(aid)


@node("finalize")
async def finalize(state, h):
    md = compose(state)
    await persist(h, state, "answered", md)
    q = state["question"]
    if state.get("source") == "cache":               # so a thumbs-down on a cached answer evicts it
        await h.redis.set(f"cache:byq:{h.ctx.query_id}", memory.cache_key(h.ctx, q), ex=21600)
    if state.get("source") == "pipeline" and not state.get("degraded") and state.get("confidence") != "Low":
        key = memory.cache_key(h.ctx, q)
        await h.redis.set(key, json.dumps({k: state.get(k) for k in ("draft", "citations", "confidence",
                                                                       "grounded_ratio", "judge")}, default=str), ex=21600)
        await h.redis.set(f"cache:byq:{h.ctx.query_id}", key, ex=21600)
        qvec = (await embed_batch([q], h.provider, h.redis))[0]
        await memory.ltm_remember(h.ctx, q, qvec, state["draft"], state.get("citations", []),
                                  (state.get("judge") or {}).get("overall", 0), state.get("grounded_ratio", 0))
    await memory.stm_append(h.redis, h.ctx.thread_id or h.ctx.session_id, q, md)
    return {"status": "answered", "answer_md": md}


@node("refuse")
async def refuse(state, h):
    md = state.get("refusal") or REFUSE_SCOPE
    await persist(h, {**state, "citations": [], "confidence": None}, "refused", md)
    return {"status": "refused", "answer_md": md, "citations": []}


def after_guard(state):
    return "refuse" if state.get("status") == "refused" else "load_context"


def build(checkpointer=None):
    g = StateGraph(S)
    for fn in (input_guard, load_context, plan, act, observe, synthesize, ground, judge, output_guard,
               output_acl, hitl_gate, finalize, refuse):
        g.add_node(fn.__name__, fn)
    g.add_edge(START, "input_guard")
    g.add_conditional_edges("input_guard", after_guard, ["refuse", "load_context"])
    g.add_conditional_edges("load_context", after_context, ["output_acl", "plan"])
    g.add_conditional_edges("plan", after_plan, ["act", "synthesize"])
    g.add_edge("act", "observe")
    g.add_conditional_edges("observe", after_observe, ["plan", "synthesize"])
    g.add_edge("synthesize", "ground")
    g.add_conditional_edges("ground", after_ground, ["synthesize", "judge"])
    g.add_conditional_edges("judge", after_judge, ["synthesize", "output_guard"])
    g.add_edge("output_guard", "output_acl")
    g.add_conditional_edges("output_acl", after_acl, ["refuse", "hitl_gate", "finalize"])
    g.add_conditional_edges("hitl_gate", after_hitl, ["refuse", "finalize"])
    g.add_edge("finalize", END)
    g.add_edge("refuse", END)
    return g.compile(checkpointer=checkpointer)