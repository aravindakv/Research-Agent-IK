# Step 13: Docker images, Compose, Makefile and the whole suite

**Goal:** the whole system in Docker with one command, and every test passing together (requirement 8: scale by replicas).

**Check:** `python build-guide/check.py 13`: re-ingests, runs all unit and integration tests against the local services, and validates the Compose file if Docker is installed.

## How it works

- `docker/service.Dockerfile` is one recipe for every Python service (`--build-arg SERVICE=gateway`): it installs both libraries, the service's requirements, the web fixtures, and runs as a non-root user.
- `docker-compose.yml`: Postgres with pgvector (the migrations run on the first start from `/docker-entrypoint-initdb.d`), Redis with append-only persistence, all services with their own database roles, two ingestion workers, the corpus mounted read-only, and a `models` volume for the local embedding model of step 14. Only the gateway, frontend and admin ports are meant to be reached from outside.
- **Scaling:** services keep no state of their own (sessions, budgets, breakers and memory live in Redis and Postgres), so `docker compose up --scale retrieval=3` just works; the ingestion workers share the stream through a consumer group, and `vec.chunks` is partitioned per tenant.
- `Makefile` holds the everyday commands (`make help`), and the README is the project's front page.

## Do it

```bash
make data-small            # if you have not already (step 3)
make up                    # build and start everything in Docker
make ingest && make ingest-status
open http://localhost:8501
make it                    # the integration suite against Docker
```

Stop the local services first (`scripts/run_local.sh stop`), because they use the same ports.

## Files

6 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 13 --write`.

| File | What it is |
|---|---|
| `.dockerignore` | **/__pycache__ |
| `docker/frontend.Dockerfile` | FROM python:3.12-slim |
| `docker/service.Dockerfile` | One image recipe for every Python service: docker build -f docker/service.Dockerfile --build-arg SERVICE=gatew |
| `docker-compose.yml` | research-agent-ik — full local stack.  docker compose up -d --build |
| `Makefile` | research-agent-ik — common tasks. `make help` lists them. |
| `README.md` | research-agent-ik |

#### `.dockerignore`

````text
**/__pycache__
**/*.egg-info
.run
.env
.git
research-data
````

#### `docker/frontend.Dockerfile`

````dockerfile
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY services/frontend/requirements.txt .
RUN pip install -r requirements.txt
COPY services/frontend/app /app/app
RUN useradd -m app && chown -R app /app
USER app
EXPOSE 8501
CMD ["streamlit", "run", "app/app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
````

#### `docker/service.Dockerfile`

````dockerfile
# One image recipe for every Python service: docker build -f docker/service.Dockerfile --build-arg SERVICE=gateway .
FROM python:3.12-slim
ARG SERVICE
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 SERVICE=${SERVICE} FASTEMBED_CACHE_PATH=/models
WORKDIR /app
COPY libs /app/libs
RUN pip install /app/libs/llmcore[openai,local-embed] /app/libs/common
COPY services/${SERVICE}/requirements.txt /app/services/${SERVICE}/requirements.txt
RUN pip install -r /app/services/${SERVICE}/requirements.txt
COPY services/${SERVICE} /app/services/${SERVICE}
COPY tests/fixtures /app/tests/fixtures
WORKDIR /app/services/${SERVICE}
RUN useradd -m app && mkdir -p /models && chown -R app /app /models
USER app
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
````

#### `docker-compose.yml`

````yaml
# research-agent-ik — full local stack.  docker compose up -d --build
# With LLM_PROVIDER=claude-plan, also run scripts/claude.sh on the host (not in Docker): it answers the
# services' questions with Claude Code signed in with your Claude subscription. See docs/...-14-claude-subscription.md.
# Each service connects to Postgres as its own least-privilege role (db/migrations/005_roles_rls.sql).
x-py: &py
  env_file: [.env]
  restart: unless-stopped
  volumes: ["models:/models"]          # local embedding model (EMBED_PROVIDER=fastembed), downloaded once
  depends_on:
    postgres: {condition: service_healthy}
    redis: {condition: service_healthy}
x-env: &env
  REDIS_URL: redis://redis:6379/0
  CORPUS_ROOT: /data/research-data
  WEB_FIXTURES: /app/tests/fixtures/web
  ORCHESTRATOR_URL: ${ORCHESTRATOR_URL:-http://orchestrator:8100}
  RETRIEVAL_URL: http://retrieval:8200
  TOOLS_URL: http://tools:8300
  INGESTION_URL: http://ingestion:8400
  WEBSEARCH_URL: http://websearch:8500
  FASTEMBED_CACHE_PATH: /models

services:
  postgres:
    image: pgvector/pgvector:pg16
    environment: {POSTGRES_USER: ra, POSTGRES_PASSWORD: ra, POSTGRES_DB: research}
    ports: ["5432:5432"]
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./db/migrations:/docker-entrypoint-initdb.d:ro
    healthcheck: {test: ["CMD-SHELL", "pg_isready -U ra -d research"], interval: 3s, retries: 30}

  redis:
    image: redis:7-alpine
    command: ["redis-server", "--appendonly", "yes"]
    ports: ["6379:6379"]
    volumes: [redisdata:/data]
    healthcheck: {test: ["CMD", "redis-cli", "ping"], interval: 3s, retries: 30}

  gateway:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: gateway}}
    environment: {<<: *env, PORT: 8000, SERVICE_NAME: gateway, DATABASE_URL: "postgresql://ra_gateway:ra_gateway@postgres:5432/research"}
    ports: ["8000:8000"]

  orchestrator:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: orchestrator}}
    environment: {<<: *env, PORT: 8100, SERVICE_NAME: orchestrator, DATABASE_URL: "postgresql://ra_orchestrator:ra_orchestrator@postgres:5432/research"}
    ports: ["8100:8100"]

  orchestrator-stub:
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: orchestrator_stub}}
    environment: {PORT: 8100}
    profiles: ["stub"]            # Stage 5 only: ORCHESTRATOR_URL=http://orchestrator-stub:8100 docker compose --profile stub up postgres redis gateway orchestrator-stub

  retrieval:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: retrieval}}
    environment: {<<: *env, PORT: 8200, SERVICE_NAME: retrieval, DATABASE_URL: "postgresql://ra_retrieval:ra_retrieval@postgres:5432/research"}
    ports: ["8200:8200"]
    deploy: {replicas: 1}

  tools:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: tools}}
    environment: {<<: *env, PORT: 8300, SERVICE_NAME: tools, DATABASE_URL: "postgresql://ra_retrieval:ra_retrieval@postgres:5432/research"}
    ports: ["8300:8300"]
    volumes: ["${CORPUS_HOST_DIR:-~/research-data}:/data/research-data:ro", "models:/models"]

  websearch:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: websearch}}
    environment: {<<: *env, PORT: 8500, SERVICE_NAME: websearch, DATABASE_URL: "postgresql://ra_websearch:ra_websearch@postgres:5432/research"}
    ports: ["8500:8500"]

  ingestion:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: ingestion}}
    environment: {<<: *env, PORT: 8400, SERVICE_NAME: ingestion, DATABASE_URL: "postgresql://ra_ingestion:ra_ingestion@postgres:5432/research"}
    ports: ["8400:8400"]
    volumes: ["${CORPUS_HOST_DIR:-~/research-data}:/data/research-data:ro", "models:/models"]

  ingestion-worker:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: ingestion}}
    command: ["python", "-m", "app.worker", "--watch"]
    environment: {<<: *env, SERVICE_NAME: ingestion-worker, DATABASE_URL: "postgresql://ra_ingestion:ra_ingestion@postgres:5432/research"}
    volumes: ["${CORPUS_HOST_DIR:-~/research-data}:/data/research-data:ro", "models:/models"]
    deploy: {replicas: 2}

  obs-writer:
    <<: *py
    build: {context: ., dockerfile: docker/service.Dockerfile, args: {SERVICE: obs_writer}}
    command: ["python", "-m", "app.main"]
    environment: {<<: *env, SERVICE_NAME: obs-writer, DATABASE_URL: "postgresql://ra_obs_writer:ra_obs_writer@postgres:5432/research"}

  frontend:
    build: {context: ., dockerfile: docker/frontend.Dockerfile}
    environment: {GATEWAY_URL: http://gateway:8000}
    ports: ["8501:8501"]
    depends_on: [gateway]

volumes:
  pgdata:
  redisdata:
  models:
````

#### `Makefile`

````makefile
# research-agent-ik — common tasks. `make help` lists them.
CORPUS ?= $(HOME)/research-data
SMALL  = --jira 300 --wiki 30 --meetings 45 --products 12 --roadmaps 12 --reports 30 --signals 40 --services 12 --pipelines 30

help:            ## list targets
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/\t/'

data-small:      ## generate a small corpus (seconds) into $(CORPUS)
	python datagen/generate.py --out $(CORPUS) --seed 42 $(SMALL)

data:            ## generate the full corpus (Stage 2 sizes) incl. Wikipedia background
	python datagen/generate.py --out $(CORPUS) --seed 42 --fetch-wikipedia

up:              ## build and start the whole stack in Docker
	docker compose up -d --build

down:            ## stop the stack (keeps volumes)
	docker compose down

reset:           ## stop and delete Postgres/Redis volumes (re-runs migrations next start)
	docker compose down -v

ingest:          ## queue every corpus file for ingestion
	curl -s -X POST localhost:8400/admin/ingest/scan -H 'X-Admin-Token: dev-admin' -H 'content-type: application/json' -d '{}'

ingest-status:   ## show ingestion progress
	curl -s localhost:8400/admin/ingest/status -H 'X-Admin-Token: dev-admin'

unit:            ## unit tests (no services needed)
	python -m pytest -q libs/llmcore/tests tests/unit

it:              ## integration tests against the running stack (LLM_PROVIDER=fake)
	CORPUS_ROOT=$(CORPUS) python -m pytest -q tests/integration

test: unit it    ## everything

local-up:        ## run services without Docker (local Postgres + Redis)
	CORPUS_ROOT=$(CORPUS) scripts/run_local.sh start

local-down:      ## stop services started with local-up
	scripts/run_local.sh stop

.PHONY: help data-small data up down reset ingest ingest-status unit it test local-up local-down models claude-check claude contract

models:          ## download the local embedding model once, before the first ingest (EMBED_PROVIDER=fastembed)
	docker compose run --rm ingestion python -c "from llmcore.providers import FastEmbedProvider; FastEmbedProvider(); print('model ready')"

claude-check:    ## check Claude Code and your subscription login (LLM_PROVIDER=claude-plan)
	scripts/claude.sh --check

claude:          ## run the Claude subscription bridge; keep it open while you use the system
	scripts/claude.sh

contract:        ## run the real Claude Code against a local imitation API (no call leaves the computer)
	CLAUDE_BIN=$$(command -v claude) python -m pytest -q tests/contract
````

#### `README.md`

````markdown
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
````

## Check

```bash
python build-guide/check.py 13
```

```text
  ok    ingested the corpus (1024 files, 0 failed; unchanged files are skipped)
  ok    pytest libs/llmcore/tests tests/unit: 64 passed
  ok    pytest tests/integration: 43 passed
  ok    docker compose config is valid
Step 13 passed.
```

Without Docker the last line reads `skip` instead; the step still passes.

Step 14 adds its own tests; after it, the same command also runs them (5 are skipped unless the stack uses your Claude subscription).

---

[← Step 12: Streamlit frontend](12-frontend.md) · [Step 14: Claude through your subscription (Claude Code), or an API key →](14-claude-subscription.md)
