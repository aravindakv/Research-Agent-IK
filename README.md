# research-agent-ik

An enterprise agentic research assistant for an automotive / SDV organisation. It answers questions from wiki pages, Jira, meeting notes, product sheets, roadmaps, status reports, VSS signals, SDV services, CI/CD and OTA pipelines and (for automotive topics) the public web. Every answer has citations, a confidence label and an audit trail.

This repository is the complete reference implementation of the 13 stage documents in `docs/`. Where a stage document and the code differ in a small detail, the code is the one that has been run and tested.

## Quick start (Docker)

```bash
cp .env.example .env                 # LLM_PROVIDER=fake runs fully offline
pip install -r datagen/requirements.txt
make data-small                      # or `make data` for the full corpus (+ Wikipedia background)
make up                              # builds and starts the whole stack; migrations run on first start
make ingest && make ingest-status    # wait until "done" stops growing
open http://localhost:8501           # sign in as alice / pass
```

Seed users (password `pass`):

| user | tenant | roles | clearance | programs |
|---|---|---|---|---|
| alice | acme-motors | engineering | internal | audi-q6 |
| bob | acme-motors | engineering | internal | – |
| rita | acme-motors | engineering, reviewer | confidential | audi-q6, bmw-nx |
| adam | acme-motors | engineering, admin | internal | – |
| fiona | acme-motors | engineering, finance | confidential | – |
| sam | acme-motors | engineering, safety, legal, reviewer | restricted | audi-q6, bmw-nx |
| zoe, zack (admin) | zenith-auto | engineering | internal | – |

**Models.** `LLM_PROVIDER` picks them:

| `LLM_PROVIDER` | Models | Pays | Who can get answers |
|---|---|---|---|
| `fake` (default) | scripted stand-in, hash embeddings | nothing | everyone (tests, building the stages) |
| `claude-plan` | claude-haiku-5-5 (guard, planner, observer, grounding, web gate), claude-sonnet-5-6 (writer, judge), via Claude Code on your computer | your Claude subscription's limits | **only `CLAUDE_PLAN_OWNER`**, as Anthropic's terms require |
| `anthropic` | the same Claude models, with a Claude Console API key | per call | everyone |
| `openai` | gpt-4o-mini, gpt-4o, text-embedding-3-small | per call | everyone |
| `ollama` | llama3.1:8b, nomic-embed-text | nothing | everyone |

Claude has no embedding model, so with `claude-plan` and `anthropic` the embeddings run locally with fastembed (BAAI/bge-small-en-v1.5), zero-padded into the 1536-wide column. After switching embedders, re-ingest with `{"force": true}`.

**Use your Claude subscription (like Stock Scout):** install Claude Code on the host and `claude auth login`, set `LLM_PROVIDER=claude-plan`, `CLAUDE_PLAN_OWNER` and `BRIDGE_KEY` (`scripts/claude.sh --new-key`) in `.env`, `make up && make models`, re-ingest with force, then keep `scripts/claude.sh` running. Full guide: `docs/research-agent-ik-14-claude-subscription.md`.

### Keep the Claude bridge running

With `LLM_PROVIDER=claude-plan`, `scripts/claude.sh` must be running whenever someone asks a question. Without it, answers fail with "The Claude Code bridge isn't running on the host computer".

The bridge runs on the host, not in Docker, so that no container can read your Claude login. Docker therefore doesn't start it with `make up`. On Linux or WSL with systemd, a user service starts it when you log in and restarts it if it stops.

Set it up once, from the project folder (the one with `docker-compose.yml`), with the virtual environment in `.venv` and `BRIDGE_KEY` set in `.env`. First close any `scripts/claude.sh` that is already running.

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/research-agent-bridge.service <<EOF
[Unit]
Description=Claude bridge for research-agent-ik

[Service]
WorkingDirectory=$PWD
Environment=PATH=$PWD/.venv/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$PWD/scripts/claude.sh
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now research-agent-bridge
```

| To | Run |
|---|---|
| see whether it is running | `systemctl --user status research-agent-bridge` |
| follow its log (tokens and timings, never the text) | `journalctl --user -u research-agent-bridge -f` |
| restart it after changing `.env` | `systemctl --user restart research-agent-bridge` |
| stop it and turn off automatic start | `systemctl --user disable --now research-agent-bridge` |

To start it at boot, before you log in, also run `loginctl enable-linger $USER`. If you move the project folder, run the setup again, because the service file contains its full path.

On macOS, or without systemd, keep `scripts/claude.sh` open in a terminal.

## Run without Docker

Needs Postgres 16 with pgvector and Redis 7 on localhost.

```bash
createuser -s ra --pwprompt && createdb -O ra research   # password: ra
scripts/migrate_local.sh
pip install -e libs/llmcore -e libs/common -r requirements-dev.txt \
  -r services/gateway/requirements.txt -r services/orchestrator/requirements.txt \
  -r services/ingestion/requirements.txt -r services/tools/requirements.txt -r services/frontend/requirements.txt
make data-small
CORPUS_ROOT=~/research-data python -m app.worker --once     # run inside services/ingestion with DATABASE_URL for ra_ingestion
make local-up                                               # all services; logs in .run/
cd services/frontend && streamlit run app/app.py
```

## Tests

```bash
make unit      # 72 tests: llmcore (53) + parsers, JQL, ACL, errors, context, Claude providers (19). No services needed.
make it        # 43 integration tests (one file per build step) against the running stack, LLM_PROVIDER=fake
               # (+5 in test_s14_claude_plan.py when the stack runs with LLM_PROVIDER=claude-plan and the bridge)
make contract  # 12 tests: the real `claude` command against a local imitation API; no call leaves the computer
```

The integration tests cover JWT and refresh rotation, rate limits, the orchestrator breaker, the full Plan/Act/Observe flow, refusals and prompt injection, Jira down (friendly message + indexed fallback) and the Jira breaker, answer cache and feedback eviction, grounding rewrite, the tenant daily budget, Postgres row-level security and role privileges, retrieval ACL filtering, price redaction by the output ACL, tenant isolation, human review approve and reject, the observability API, web search (topic gate, egress guard, domain allow/deny list, injection drop) and incremental ingestion. LLM behaviour per scenario is scripted with Redis keys `fake:script:<node>`.

## Layout

```
libs/common        settings, request context + headers, asyncpg pool with RLS settings, typed errors and friendly
                   messages, Redis circuit breaker, ACL checks, tracer (Redis stream), provider selection, embed cache
libs/llmcore       LLM wrapper + budget, prompts, guards, hybrid retrieval, context assembly, grounding, judge,
                   output ACL, memory, eval (has its own README, tests and demo)
db/migrations      001 core · 002 vector · 003 obs · 004 seed · 005 roles + RLS + ACL columns · 006 trgm · 007 web · 008 views
datagen            synthetic automotive + SDV corpus (jira, wiki, meetings, products, roadmaps, reports, signals,
                   sdv-services, pipelines) with ACL profiles; optional Wikipedia background
services/
  gateway          :8000  JWT login/refresh, sessions, rate limit (Lua token bucket), breaker, query, SSE, feedback,
                          reviews proxy, admin observability API
  orchestrator     :8100  LangGraph graph (Postgres checkpointer), harness, memory, tool client, HITL resume, feedback
  orchestrator_stub:8100  for Stage 5 only
  retrieval        :8200  hybrid search (pgvector HNSW + full text + exact ids, RRF) with ACL in SQL
  tools            :8300  mock Jira with JQL subset, wiki/meeting/product lookups, fault injection
  ingestion        :8400  scan / single-file API; ingestion-worker consumes the ingest:jobs stream (+ --watch)
  websearch        :8500  automotive-only web search: gate, egress guard, allowlist, injection scan, TTL storage
  obs_writer              drains obs:events into obs.* tables, rolls up source health and alerts
  frontend         :8501  Streamlit chat, review queue, observability pages
bridge/            claude_bridge.py: runs on the host; answers LLM questions with `claude -p` on your subscription
tests/unit, tests/integration, tests/fixtures/web
docs/              the stage design documents (Markdown) and the architecture page (HTML)
```

The step-by-step build guide (14 steps, each with `build-guide/check.py <step>`) comes as build-guide.zip.

## The request path

`frontend → gateway` (JWT, rate limit, session → release, creates `query_id`) `→ orchestrator` (headers carry tnt_id, user_id, release_id, query_id, session_id, thread_id, run_id, trace_id, roles, clearance, programs) runs:

`input_guard → load_context` (answer cache / long-term memory) `→ plan → act` (retrieval, live Jira, web; per-tenant breakers; friendly notes on failure) `→ observe` (replan up to 3 iterations) `→ synthesize → ground` (one rewrite below 0.7, then removal) `→ judge` (one revision; source usefulness feeds the planner) `→ output_guard → output_acl` (re-checks the current ACL of every cited chunk, redacts prices) `→ hitl_gate` (interrupt until a reviewer decides) `→ finalize` (answers + citations, cache, memory, STM, progress).

Every node is a span; every LLM call, tool call, evaluation, guardrail event and checkpoint lands in the `obs` schema via the obs-writer.

## Adding a new source

1. Put files under `<corpus>/<tenant>/<release>/<source>/` (use `_shared` for release-independent content).
2. Add a parser to `services/ingestion/app/parsers.py` (`PARSERS[source] = ...`) and a row to `core.source_registry`.
3. `POST /admin/ingest/scan {"source": "<source>"}`. The worker is idempotent: unchanged files are skipped by hash.

## Security notes

Internal services trust the context headers, so only the gateway and the frontend may be reachable from outside; in production put the services on a private network and add mTLS or signed internal tokens. Change `JWT_SECRET`, `ADMIN_TOKEN` and the dev role passwords (they equal the role names) before deploying anywhere shared.