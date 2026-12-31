# llmcore: LLM control, grounding and RAG (reference code)

Companion code for the doc **research-agent-ik: LLM control, grounding and RAG**. It implements each control
from that doc as small, readable Python, and runs fully offline with a scripted fake LLM and an in-memory
hybrid index, so you can read, run and change it before wiring it into the services.

```bash
python -m venv .venv && . .venv/bin/activate
pip install pytest                      # the only requirement for tests and the demo
python -m pytest -q tests               # 53 tests, under a second, no network, no cost
python examples/demo.py                 # one controlled answer, with every LLM call and its cost
```

Optional: `pip install openai tiktoken` for real models and exact token counts; `pip install httpx` for Ollama.

## Module map (doc section -> code)

| Doc section | What | Module |
| --- | --- | --- |
| 2 One wrapper for every call | Routing, downgrade, budget check, retries with jitter, JSON repair, cost record | `llmcore/llm.py` |
| 2 Which model does what | `ROUTES` table: node -> model, max tokens | `llmcore/llm.py` |
| 2 Providers / offline profile | OpenAI, Ollama, scripted `FakeProvider`, `HashEmbedder` | `llmcore/providers.py` |
| 2 Budget: cost and latency | Per-query tokens, cost, deadline, iterations; tenant daily cap; judge never downgraded | `llmcore/budget.py` |
| 2 Prompts are versioned code | All node prompts + `PROMPT_VERSION` | `llmcore/prompts.py` |
| 3 Input guard | Length, injection, PII redaction, scope classifier | `llmcore/guards.py` |
| 3 Evidence as data | Delimited, numbered evidence block; injected tool output dropped | `rag/context.py`, `pipeline.py` |
| 4 Chunking | Token windows with overlap; heading-aware markdown; meeting turns + Decisions/Action items | `rag/chunking.py` |
| 4 Hybrid retrieval + RRF | Vector + keyword + exact id, ACL filters before ranking; production pgvector SQL | `rag/retrieval.py` |
| 4 Context assembly | De-dupe, entitlement re-check, cap 25, token budget, numbering | `rag/context.py` |
| 4 Agentic multi-hop | Plan -> act (parallel) -> observe loop, health-based routing, degraded notes | `pipeline.py` |
| 4 Memory layers | Entitlement-scoped answer cache; long-term memory reuse vs hint, freshness | `llmcore/memory.py` |
| 5 Grounding layers 2-5 | Citation check, claim verification, one rewrite, removal | `llmcore/grounding.py` |
| 5 Layer 6 judge | Weighted score, revise/escalate, calibration agreement | `llmcore/judge.py` |
| 5 Layer 7 confidence | High / Medium / Low thresholds, sensitive topics -> review | `llmcore/guards.py` |
| 1 Control 10 output ACL | Current-ACL re-check, sentence drop, field redaction, no existence leak | `llmcore/output_acl.py` |
| 6 Evaluation | recall@k, MRR, golden-set runner, 5% regression gate | `llmcore/eval.py` |

## How it maps onto the services

`Pipeline.answer()` is the Stage 7/8 LangGraph flow written as one async function so you can read every control
in order. In the services, split it into graph nodes (`input_guard`, `plan`, `act`, `observe`, `synthesize`,
`ground`, `judge`, `output_guard`, `output_acl`, `hitl_gate`, `finalize`) and keep the module functions as they are:

| Here | In research-agent-ik |
| --- | --- |
| `InMemoryHybridIndex.search` | `retrieval` service: `pg_search()` with `PGVECTOR_SQL` inside `tenant_conn(ctx)` (Stages 1, 3) |
| `InMemoryStore` | `RedisStore` (budget hash `budget:{tnt}:{day}`) |
| `InMemoryCache`, `LongTermMemory` | Redis `cache:ans:*` and `vec.memory_long` (Stage 6) |
| `tools={...}` callables | `ToolClient.call(...)` with breakers and typed errors (Stage 4); raise `SourceDown` with the friendly text |
| `health={...}` | `health:{tnt}` from the source-health aggregator (Stage 8) |
| `on_call` hook | Emit an `obs.llm_calls` row through the tracer (Stage 9) |
| `status="awaiting_review"` | LangGraph `interrupt()` in `hitl_gate` (Stage 8) |

## Tests at a glance

| File | Proves |
| --- | --- |
| `test_llm_and_budget.py` | Retries, JSON repair, routing, downgrade (judge exempt), cost record, token/daily/iteration caps |
| `test_guards.py` | Injection refused with zero model calls, PII never reaches the model, scope, confidence, sensitive topics |
| `test_rag.py` | Chunking, RRF math, exact VSS-path match, tenant/release isolation, ACL filtering, context assembly |
| `test_grounding_and_acl.py` | Missing/dangling citations, claim overreach, removal, output ACL drop/redact/refuse, judge weights |
| `test_memory_and_eval.py` | Entitlement-scoped cache, reuse vs hint vs stale, downvote, recall@k, MRR, regression gate |
| `test_pipeline.py` | End to end: cited High answer, restricted/poisoned text never reaches the writer, rewrite and revise loops, unhealthy Jira rerouted, source-down note, budget stop, review for sensitive topics, cache hit, provider outage |

Model prices in `budget.py` are placeholders; update them from your provider's price page.