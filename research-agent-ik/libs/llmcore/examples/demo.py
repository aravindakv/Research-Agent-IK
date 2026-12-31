"""Run one controlled answer end to end, offline, and print every LLM call with its cost.

    python examples/demo.py            # FakeProvider: no key, no cost
    LLM_PROVIDER=openai python examples/demo.py   # real models; needs OPENAI_API_KEY and `pip install openai`
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from conftest import ALICE, corpus, default_script  # noqa: E402
from llmcore import LLM, Budget, FakeProvider, HashEmbedder, OpenAIProvider, Pipeline  # noqa: E402
from llmcore.rag.retrieval import InMemoryHybridIndex  # noqa: E402


async def main():
    if os.getenv("LLM_PROVIDER") == "openai":
        provider = OpenAIProvider()
        embed = HashEmbedder()          # keep the in-memory index offline; production uses pgvector + embed_batch
    else:
        provider, embed = FakeProvider(default_script()), HashEmbedder()
    index = InMemoryHybridIndex(embed)
    for c in corpus():
        index.add(c)

    async def log_call(rec):
        print(f"  llm  {rec.node:<12} {rec.model:<12} {rec.prompt_tokens:>5}+{rec.completion_tokens:<4} tok  "
              f"${rec.cost_usd:.5f}  {rec.latency_ms} ms")

    llm = LLM(provider, Budget(ALICE.tnt_id), on_call=log_call)
    pipe = Pipeline(llm, index)
    q = "Summarize personalization and recommendation initiatives for R25.2"
    print(f"Q: {q}\n")
    a = await pipe.answer(ALICE, q)
    print(f"\nstatus={a.status} confidence={a.confidence} grounded={a.grounded_ratio} "
          f"judge={a.judge and a.judge['overall']}\n")
    print(a.answer_md)
    print("\nSources:")
    for c in a.citations:
        print(f"  [{c['marker']}] {c['title']} ({c['source']}, {c['doc_id']})")
    for n in a.notes:
        print(f"  note: {n}")
    print(f"\ntotal: {llm.budget.tokens} tokens, ${llm.budget.cost:.5f}, {len(llm.budget.calls)} LLM calls")


if __name__ == "__main__":
    asyncio.run(main())