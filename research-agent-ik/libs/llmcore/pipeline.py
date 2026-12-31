"""End-to-end controlled answer (doc section 1, controls 2-10, in request order).

A plain-async version of the Stage 7/8 LangGraph flow, so every control can be read and tested in one
place. In the services each step is a LangGraph node with a checkpoint; the logic is the same.

  input_guard -> cache/memory -> [plan -> act -> observe] x <=3 -> assemble evidence -> write
  -> ground (rewrite once, then remove) -> judge (revise once) -> output_guard -> output_acl -> result
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from . import grounding, judge as judge_mod, output_acl
from .acl import User
from .budget import BudgetExceeded
from .guards import input_guard, looks_like_injection, output_guard
from .llm import LLM, LLMError
from .memory import InMemoryCache, LongTermMemory, answer_cache_key
from .prompts import OBSERVER, PLANNER, REWRITE_SUFFIX, WRITER
from .rag.context import assemble, render


class SourceDown(Exception):
    def __init__(self, source: str, message: str):
        self.source, self.message = source, message


Tool = Callable[[dict, User], Awaitable[list[dict]]]


@dataclass
class Answer:
    status: str                            # answered | refused | failed | awaiting_review
    answer_md: str = ""
    citations: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    confidence: str | None = None
    grounded_ratio: float | None = None
    judge: dict | None = None
    flags: list[str] = field(default_factory=list)
    debug: dict = field(default_factory=dict)


class Pipeline:
    def __init__(self, llm: LLM, index, tools: dict[str, Tool] | None = None,
                 cache: InMemoryCache | None = None, memory: LongTermMemory | None = None,
                 health: dict | None = None, rewrite_below: float = 0.7, stop_coverage: float = 0.75):
        self.llm, self.index = llm, index
        self.tools = {"search": self._search, **(tools or {})}
        self.cache, self.memory = cache or InMemoryCache(), memory or LongTermMemory()
        self.health = health or {}
        self.rewrite_below, self.stop_coverage = rewrite_below, stop_coverage

    # ------------------------------------------------------------------ tools
    async def _search(self, args: dict, user: User) -> list[dict]:
        return self.index.search(user, args.get("query", ""), k=args.get("k", 12), sources=args.get("sources"))

    def _current_acl(self, doc_id: str):
        for ch in self.index.chunks.values():
            if ch.doc_id == doc_id:
                return {"acl_roles": ch.acl_roles, "classification": ch.classification, "programs": ch.programs}
        return None

    # ------------------------------------------------------------------ main entry
    async def answer(self, user: User, question: str) -> Answer:
        dbg = {"iterations": 0, "synthesize_calls": 0, "tool_calls": {}}
        g = await input_guard(question, self.llm)                                   # control 2
        if not g.allowed:
            return Answer("refused", notes=[g.message], flags=g.flags, debug=dbg)
        q = g.text

        key = answer_cache_key(user, q)                                             # memory layer 1
        if (hit := self.cache.get(key)) is not None:
            dbg["cache_hit"] = True
            return Answer(**hit, debug=dbg)
        qvec = (await self.llm.embed([q]))[0]
        mem = self.memory.recall(user, qvec, still_exists=lambda cid: cid in self.index.chunks)
        if "reuse" in mem:                                                          # memory layer 2
            e = mem["reuse"]
            gate = output_acl.apply(e.answer_md, e.citations, user, self._current_acl)
            dbg["memory_hit"] = True
            return Answer("answered", gate["draft"], gate["citations"], ["From a previous verified answer."]
                          + gate["notes"], "High", None, None, gate["flags"], dbg)
        hint = mem.get("hint")

        hits, observations, notes = [], [], []
        try:
            for _ in range(self.llm.budget.limits.max_iterations):                   # plan/act/observe loop
                self.llm.budget.next_iteration()
                dbg["iterations"] += 1
                plan = await self.llm.json("plan", PLANNER.format(
                    release=user.release_id, health=json.dumps(self.health), observations=json.dumps(observations)),
                    q + (f"\nHint from a similar earlier answer: {hint.answer_md[:300]}" if hint else ""))
                if plan.get("done") and hits:
                    break
                steps = self._route(plan.get("steps", []), notes)
                results = await asyncio.gather(*(self._run(s, user, dbg) for s in steps))
                for got, note in results:
                    hits += got
                    if note and note not in notes:
                        notes.append(note)
                previews = [f"({h['source']}) {h['title']}: {h['text'][:150]}" for h in hits[:30]]
                obs = await self.llm.json("observe", OBSERVER, f"QUESTION: {q}\nEVIDENCE:\n" + "\n".join(previews))
                observations.append(obs)
                if obs.get("coverage", 0) >= self.stop_coverage or obs.get("next") == "synthesize":
                    break
            else:                                         # iteration cap reached with gaps left
                if observations and observations[-1].get("next") == "replan":
                    notes.append("I stopped early to stay within the time/cost limit; the answer may be incomplete.")
                    dbg["budget_stop"] = "iterations"
        except BudgetExceeded as e:
            notes.append("I stopped early to stay within the time/cost limit; the answer may be incomplete.")
            dbg["budget_stop"] = e.reason

        evidence = assemble(hits, user)                                             # control 5 + assembly
        if not evidence:
            msg = ("I couldn't reach the sources needed to answer this. Please try again in a few minutes."
                   if notes else "I couldn't find this in the sources you can access.")
            return Answer("failed" if notes else "answered", msg, [], notes, "Low", 0.0, debug=dbg)

        try:
            draft = await self._write(q, evidence, dbg)                             # control 6
            gr = await grounding.check(draft, evidence, self.llm)                   # control 7
            if gr.grounded_ratio < self.rewrite_below:
                draft = await self._write(q, evidence, dbg, unsupported=gr.unsupported)
                gr = await grounding.check(draft, evidence, self.llm)
            draft = grounding.remove_unsupported(draft, gr.unsupported)
            cited = [e for e in evidence if e["marker"] in gr.cited_markers]
            j = await judge_mod.judge(q, draft, cited, self.llm, user.release_id)    # control 8
            if j["verdict"] == "revise" and dbg["synthesize_calls"] < 2:
                draft = await self._write(q, evidence, dbg, unsupported=j.get("issues", []))
                gr = await grounding.check(draft, evidence, self.llm)
                draft = grounding.remove_unsupported(draft, gr.unsupported)
                cited = [e for e in evidence if e["marker"] in gr.cited_markers]
                j = await judge_mod.judge(q, draft, cited, self.llm, user.release_id)
        except (LLMError, BudgetExceeded) as e:
            return Answer("failed", "The language model is unavailable right now, please retry shortly.",
                          notes=notes, debug=dbg | {"error": str(e)})

        og = output_guard(q, draft, j, gr.grounded_ratio)                            # control 9
        gate = output_acl.apply(og["draft"], cited, user, self._current_acl)        # control 10
        flags = g.flags + og["flags"] + gate["flags"]
        if gate["status"] == "refused":
            return Answer("refused", notes=gate["notes"], flags=flags, debug=dbg)
        result = Answer("awaiting_review" if og["needs_review"] else "answered", gate["draft"],
                        gate["citations"], notes + gate["notes"], og["confidence"], gr.grounded_ratio,
                        j, flags, dbg)
        if result.status == "answered":
            self.cache.set(key, {k: v for k, v in vars(result).items() if k != "debug"})
            self.memory.remember(user, q, qvec, result.answer_md, result.citations, j["overall"], gr.grounded_ratio)
        return result

    # ------------------------------------------------------------------ helpers
    def _route(self, steps: list[dict], notes: list[str]) -> list[dict]:
        """Skip or replace unhealthy tools before calling them (doc section 4, routing)."""
        out = []
        for s in steps[:6]:
            tool = s.get("tool")
            if tool not in self.tools:
                continue
            h = self.health.get(tool, {})
            if h.get("breaker") == "open" or h.get("error_rate", 0) > 0.5:
                if tool == "jira_search":
                    out.append({"tool": "search", "args": {"query": s.get("purpose", ""), "sources": ["jira"]}})
                    notes.append("Jira is down right now, so ticket details come from the indexed snapshot.")
                continue
            out.append(s)
        return out

    async def _run(self, step: dict, user: User, dbg: dict):
        dbg["tool_calls"][step["tool"]] = dbg["tool_calls"].get(step["tool"], 0) + 1
        try:
            got = await self.tools[step["tool"]](step.get("args", {}), user)
            got = [h for h in got if not looks_like_injection(h.get("text", ""))]  # indirect injection
            return got, None
        except SourceDown as e:
            return [], e.message

    async def _write(self, q, evidence, dbg, unsupported=None) -> str:
        dbg["synthesize_calls"] += 1
        user_msg = f"QUESTION: {q}\n\n{render(evidence)}"
        if unsupported:
            user_msg += REWRITE_SUFFIX.format(unsupported="\n".join(f"- {s}" for s in unsupported))
        r = await self.llm.json("synthesize", WRITER, user_msg)
        return r.get("answer_md", "")