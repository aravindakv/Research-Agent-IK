# research-agent-ik build guide

This guide builds **research-agent-ik** from an empty folder in 14 steps. Every step adds a part you can run and test on its own, and ends with one command that tells you whether it works:

```bash
python build-guide/check.py <step>
```

The code in the guide is the complete, tested project (the same files as `research-agent-ik.zip`). Type it yourself, or let the checker write a step's files for you and read them instead (`--write`).

## What you will have at the end

A multi-tenant research assistant for an automotive / SDV organisation. A Streamlit chat sends questions through a JWT gateway to a LangGraph orchestrator. The orchestrator plans, searches indexed documents, live Jira and the web, writes a cited answer, checks every claim, lets a judge score it, applies guardrails and the user's access rights, and asks a human reviewer when needed. Everything is recorded in Postgres tables you can query.

| Step                                      | You build                                                                                                                        | Runs on its own? | Check needs                |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- | ---------------- | -------------------------- |
| [1](01-infrastructure-database-roles.md)  | Postgres schemas, seed data, per-service roles, row-level security                                                               | yes              | Postgres, Redis            |
| [2](02-shared-libraries.md)               | `llmcore` (LLM wrapper, budget, RAG, grounding, judge, output ACL) and `common` (settings, context, DB, errors, breaker, tracer) | yes, no services | Python only                |
| [3](03-synthetic-corpus.md)               | Data generator: Jira, wiki, meetings, products, roadmaps, reports, VSS signals, SDV services, CI/CD pipelines                    | yes              | Python only                |
| [4](04-ingestion.md)                      | Ingestion API and worker (Redis stream, idempotent)                                                                              | yes              | step 1–3                   |
| [5](05-hybrid-retrieval.md)               | Retrieval service: vector + keyword + exact id, ACL in SQL                                                                       | yes              | step 4                     |
| [6](06-live-tools.md)                     | Tools service: mock Jira with JQL, fault injection                                                                               | yes              | step 3                     |
| [7](07-web-search.md)                     | Web search ingestion for automotive topics only                                                                                  | yes              | step 5                     |
| [8](08-observability-writer.md)           | obs-writer: events into structured tables                                                                                        | yes              | step 1                     |
| [9](09-gateway.md)                        | Gateway: JWT, sessions, rate limit, breaker, ids, with an orchestrator stub                                                      | yes              | step 1                     |
| [10](10-orchestrator.md)                  | Orchestrator: LangGraph Plan/Act/Observe, guardrails, grounding, judge, output ACL, memory                                       | yes              | steps 4–9                  |
| [11](11-review-feedback-observability.md) | Human review, feedback loop, observability API (testing what steps 9–10 contain)                                                 | yes              | step 10                    |
| [12](12-frontend.md)                      | Streamlit chat, review queue, observability pages                                                                                | yes              | step 10                    |
| [13](13-docker-compose.md)                | Docker images, Compose, Makefile, README; the whole suite                                                                        | yes              | Docker for `make up`       |
| [14](14-claude-subscription.md)           | Claude through your subscription (Claude Code bridge) or an API key                                                              | yes              | Claude Code for real calls |

The design behind each part (requirements, trade-offs, failure modes) is in the stage documents in `docs/`. This guide is about building it.

## Before you start

You need Python 3.11 or newer, PostgreSQL 16 with pgvector, Redis 7, and git. Docker is only needed in step 13; Claude Code only in step 14. Ubuntu or WSL:

```bash
sudo apt update
sudo apt install -y python3-venv postgresql-16 postgresql-16-pgvector redis-server curl
sudo service postgresql start && sudo service redis-server start      # WSL: run again after each restart
sudo -u postgres createuser -s ra --pwprompt                           # password: ra (development only)
sudo -u postgres createdb -O ra research
```

macOS: `brew install postgresql@16 pgvector redis` and `brew services start postgresql@16 redis`, then `createuser -s ra --pwprompt` and `createdb -O ra research`.

Make the project folder and a virtual environment:

```bash
mkdir research-agent-ik && cd research-agent-ik
git init
unzip ~/Downloads/build-guide.zip               # gives build-guide/ inside the project folder
python3 -m venv .venv && source .venv/bin/activate
```

## How to use the checker

| Command | What it does |
|---|---|
| `python build-guide/check.py 4` | compares your files with step 4's, starts the services built so far, runs step 4's tests |
| `python build-guide/check.py 4 --files` | only compares files and shows which ones differ |
| `python build-guide/check.py 4 --write` | writes the step's files you don't have yet; never touches yours |
| `python build-guide/check.py 4 --update` | also replaces files that differ; your versions go to `.before-guide/` |
| `python build-guide/check.py all` | every step, 1 to 14 |

The checker starts services with `scripts/run_local.sh` (written in step 1); their logs are in `.run/<service>.log`. It leaves them running, so you can try things by hand after a check. `scripts/run_local.sh stop` stops them.

Defaults: the corpus lives in `~/research-data` (`CORPUS_ROOT`), the database is `postgresql://ra:ra@localhost:5432/research` (`TEST_DSN`), and the language model is the offline scripted one (`LLM_PROVIDER=fake`), so no step before 14 needs an API key or internet access (except the optional Wikipedia download in step 3).

## Conventions

- Ports: gateway 8000, orchestrator 8100, retrieval 8200, tools 8300, ingestion 8400, websearch 8500, Streamlit 8501, Postgres 5432, Redis 6379.
- Every service package is called `app` and is started from its own folder: `cd services/retrieval && uvicorn app.main:app`.
- Internal calls carry the request context as headers: `X-Tenant-Id`, `X-User-Id`, `X-Release-Id`, `X-Query-Id`, `X-Session-Id`, `X-Thread-Id`, `X-Run-Id`, `X-Trace-Id`, `X-Roles`, `X-Clearance`, `X-Programs`.
- Seed users (password `pass`): alice, bob, rita (reviewer), adam (admin), fiona (finance), sam (safety, legal) in `acme-motors`; zoe and zack (admin) in `zenith-auto`.

---

[Step 1: Infrastructure, database, roles and row-level security →](01-infrastructure-database-roles.md)
