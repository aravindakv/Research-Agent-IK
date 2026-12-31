# Step 1: Infrastructure, database, roles and row-level security

**Goal:** the database every later step writes to, with one least-privilege role per service and tenant isolation enforced by Postgres itself.

**Check:** `python build-guide/check.py 1`: seed data present, no rows without a tenant, one tenant cannot see another, roles cannot do more than their job.

## How it works

Four schemas keep concerns apart: `core` (tenants, releases, users, sessions, queries, answers, citations, feedback, reviews), `vec` (documents, chunks with embeddings, long-term memory), `obs` (runs, spans, LLM and tool calls, checkpoints, evaluations, guardrail events, alerts) and `lg` (LangGraph's checkpointer, created in step 10).

| Migration | What it adds |
|---|---|
| 001_core | extensions (pgvector, pg_trgm, pgcrypto), schemas, the core tables |
| 002_vector | `vec.documents`, `vec.chunks` partitioned by tenant (HNSW index for vectors, GIN for full text), `vec.memory_long` |
| 003_obs | the observability tables (requirement 10: no external tools) |
| 004_seed | two tenants, five releases, the source registry |
| 005_roles_rls | ACL columns (classification, programs), seed users, the nine roles, grants, row-level security |
| 006_trgm | trigram index for exact identifiers (Jira keys, VSS paths, part numbers) |
| 007_web | web source allow/deny lists, `obs.web_fetches`, the `ra_websearch` role that may only write public web chunks |
| 008_obs_views | views for the admin pages |

**Row-level security** reads three session settings, `app.tnt_id`, `app.user_id` and `app.roles`, which the services set per transaction (step 2, `common/db.py: tenant_conn`). Every table with a `tnt_id` has `tenant_isolation`: no setting, no rows. That fails closed, which is what the test checks. Child tables (answers, citations, evaluations) inherit visibility from their parent row. `own_queries` is a restrictive policy: a user sees only their own questions unless they review or administer.

**Roles:** each service logs in as its own role (`ra_gateway`, `ra_orchestrator`, `ra_retrieval`, `ra_ingestion`, `ra_websearch`, `ra_obs_writer`), plus `ra_analyst` (no question text, by column grants) and `ra_auditor` (reads everything, bypasses RLS). The development passwords equal the role names; change them before deploying anywhere shared.

`scripts/run_local.sh` starts services without Docker, each with its own role in `DATABASE_URL`. You will use it from step 4; the checker uses it too.

## Do it

1. Write the files below.
2. Install the test tools: `pip install -r requirements-dev.txt`
3. Apply the migrations: `scripts/migrate_local.sh`
4. Copy `.env.example` to `.env`. Nothing in it needs changing until step 13.

To start again from an empty database: `dropdb research && createdb -O ra research && scripts/migrate_local.sh`. The roles are cluster-wide and survive; the migrations create them only if missing.

## Files

16 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 1 --write`.

| File | What it is |
|---|---|
| `.gitignore` | __pycache__ |
| `.env.example` | Copy to .env and adjust. Never commit .env. |
| `pytest.ini` | addopts = -p no:cacheprovider |
| `requirements-dev.txt` | pytest>=8 |
| `scripts/migrate_local.sh` | Apply db/migrations to a local (non-Docker) Postgres 16 with pgvector, as superuser `ra`. |
| `scripts/run_local.sh` | Run services locally without Docker (needs Postgres 16 + pgvector and Redis on localhost). |
| `db/migrations/001_core.sql` | CREATE EXTENSION IF NOT EXISTS vector; |
| `db/migrations/002_vector.sql` | -- documents, chunks (partitioned by tenant) and long-term memory (Stages 1, 3, 6) |
| `db/migrations/003_obs.sql` | -- structured observability without external tools (Stage 9, requirement 10) |
| `db/migrations/004_seed.sql` | -- Seed tenants, releases, users (password for every seed user: "pass"), and the source registry. |
| `db/migrations/005_roles_rls.sql` | -- Per-service roles, row-level security and ACL columns (Stage 1 section 6) |
| `db/migrations/006_trgm.sql` | -- exact-identifier search leg (Jira keys, VSS paths, part numbers) uses a trigram index (Stage 3) |
| `db/migrations/007_web.sql` | -- Web search ingestion (Stage 12) |
| `db/migrations/008_obs_views.sql` | -- Read side of observability (Stage 9): views used by the admin API and the Streamlit admin page |
| `tests/integration/conftest.py` | Integration tests run against the running stack (docker compose up, or scripts/run_local.sh start) |
| `tests/integration/test_s01_database.py` | Step 1: schemas, seed data, per-service roles and row-level security. Needs only Postgres and Redis. |

#### `.gitignore`

````text
__pycache__/
*.egg-info/
.run/
.env
research-data/
````

#### `.env.example`

````text
# Copy to .env and adjust. Never commit .env.

# ---- language model ---------------------------------------------------------------------------
# fake        offline, scripted; for tests and for building the stages
# claude-plan your Claude subscription through Claude Code on this computer (scripts/claude.sh); owner only
# anthropic   Claude API key from the Claude Console; may serve every user
# openai | ollama
LLM_PROVIDER=fake

# claude-plan: the ONE user the subscription may answer ("tenant:user"). Anthropic allows a subscription
# login only for your own, ordinary use; everyone else gets a message instead of an answer.
CLAUDE_PLAN_OWNER=acme-motors:alice
# key between the gateway and scripts/claude.sh; make one with: scripts/claude.sh --new-key
BRIDGE_KEY=
CLAUDE_MODELS=claude-haiku-5-5,claude-sonnet-5-6
CLAUDE_CALLS_PER_DAY=300
# where scripts/claude.sh finds the gateway (it runs on the host, not in Docker)
GATEWAY_URL=http://localhost:8000

ANTHROPIC_API_KEY=
OPENAI_API_KEY=
OLLAMA_URL=http://host.docker.internal:11434

# ---- embeddings (Claude has no embedding model) -----------------------------------------------
# empty = follows LLM_PROVIDER: fastembed for claude-plan/anthropic, openai, ollama, hash for fake.
# fastembed runs BAAI/bge-small-en-v1.5 on the CPU inside the containers; first use downloads ~130 MB.
# After changing it, re-ingest with force: POST /admin/ingest/scan {"force": true}
EMBED_PROVIDER=
EMBED_MODEL=
EMBED_DIMS=1536

# ---- time limits for one research run (empty = 45 s, or 150 s with claude-plan) ---------------
RUN_DEADLINE_S=
LLM_CALL_TIMEOUT_S=

JWT_SECRET=dev-secret-change-me
ADMIN_TOKEN=dev-admin
DEBUG_RESPONSES=false
WEB_PROVIDER=fixture                 # fixture | tavily
TAVILY_API_KEY=
# where datagen writes the corpus on your laptop; mounted read-only into ingestion and tools
CORPUS_HOST_DIR=~/research-data
````

#### `pytest.ini`

````ini
[pytest]
addopts = -p no:cacheprovider
asyncio_mode = auto
````

#### `requirements-dev.txt`

````text
pytest>=8
pytest-asyncio>=0.23
httpx>=0.27
redis>=5
psycopg[binary]>=3.2
pyyaml>=6
````

#### `scripts/migrate_local.sh`

````bash
#!/usr/bin/env bash
# Apply db/migrations to a local (non-Docker) Postgres 16 with pgvector, as superuser `ra`.
#   createuser -s ra --pwprompt   (password: ra)   &&   createdb -O ra research
set -euo pipefail
DSN=${DSN:-postgresql://ra:ra@localhost:5432/research}
for f in "$(dirname "$0")"/../db/migrations/*.sql; do
  echo "applying $(basename "$f")"; psql "$DSN" -v ON_ERROR_STOP=1 -q -f "$f"
done
````

#### `scripts/run_local.sh`

````bash
#!/usr/bin/env bash
# Run services locally without Docker (needs Postgres 16 + pgvector and Redis on localhost).
#
#   scripts/run_local.sh start                      every service
#   scripts/run_local.sh start retrieval tools      only these (names below); the build guide starts what
#                                                   each step has built so far
#   scripts/run_local.sh stop                       stop everything this script started
#
# Names: retrieval tools websearch ingestion ingestion-worker obs-writer orchestrator orchestrator-stub gateway
# Logs: .run/<name>.log
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$ROOT/.run"; mkdir -p "$RUN"
export REDIS_URL=${REDIS_URL:-redis://localhost:6379/0} CORPUS_ROOT=${CORPUS_ROOT:-$HOME/research-data}
export LLM_PROVIDER=${LLM_PROVIDER:-fake} WEB_FIXTURES=${WEB_FIXTURES:-$ROOT/tests/fixtures/web}
export ORCHESTRATOR_URL=http://localhost:8100 RETRIEVAL_URL=http://localhost:8200 TOOLS_URL=http://localhost:8300 \
       INGESTION_URL=http://localhost:8400 WEBSEARCH_URL=http://localhost:8500 GATEWAY_URL=http://localhost:8000
PG=${PGHOSTPORT:-localhost:5432}/research
ALL="retrieval tools websearch ingestion ingestion-worker obs-writer orchestrator gateway"

svc() {  # name dir role port
  local name=$1 dir=$2 role=$3 port=$4
  ( cd "$ROOT/services/$dir"; DATABASE_URL="postgresql://$role:$role@$PG" SERVICE_NAME=$name \
      nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port "$port" > "$RUN/$name.log" 2>&1 & echo $! > "$RUN/$name.pid" )
  echo "$port" > "$RUN/$name.port"
}
worker() { # name dir role module
  ( cd "$ROOT/services/$2"; DATABASE_URL="postgresql://$3:$3@$PG" SERVICE_NAME=$1 \
      nohup python3 -m "$4" > "$RUN/$1.log" 2>&1 & echo $! > "$RUN/$1.pid" )
}
start_one() {
  case "$1" in
    retrieval)         svc retrieval retrieval ra_retrieval 8200 ;;
    tools)             svc tools tools ra_retrieval 8300 ;;
    websearch)         svc websearch websearch ra_websearch 8500 ;;
    ingestion)         svc ingestion ingestion ra_ingestion 8400 ;;
    orchestrator)      svc orchestrator orchestrator ra_orchestrator 8100 ;;
    orchestrator-stub) svc orchestrator-stub orchestrator_stub ra_orchestrator 8100 ;;
    gateway)           svc gateway gateway ra_gateway 8000 ;;
    ingestion-worker)  worker ingestion-worker ingestion ra_ingestion app.worker ;;
    obs-writer)        worker obs-writer obs_writer ra_obs_writer app.main ;;
    *) echo "unknown service: $1" >&2; exit 2 ;;
  esac
}

case "${1:-start}" in
  start)
    shift || true
    names=${*:-$ALL}
    for n in $names; do start_one "$n"; done
    for f in "$RUN"/*.port; do
      [ -f "$f" ] || continue; p=$(cat "$f")
      for i in $(seq 1 60); do curl -sf "http://127.0.0.1:$p/healthz" >/dev/null && break; sleep 0.5; done
      curl -sf "http://127.0.0.1:$p/healthz" >/dev/null || { echo "$(basename "$f" .port) did not start; see $RUN/$(basename "$f" .port).log" >&2; exit 1; }
    done
    echo "started: $names (logs in $RUN)" ;;
  stop)
    for f in "$RUN"/*.pid; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null || true; done
    for f in "$RUN"/*.pid; do  # wait for graceful shutdown so ports are free for the next start
      [ -f "$f" ] || continue; for i in $(seq 1 20); do kill -0 "$(cat "$f")" 2>/dev/null || break; sleep 0.3; done; rm -f "$f"
    done
    rm -f "$RUN"/*.port
    echo stopped ;;
  *) echo "usage: $0 start [names...] | stop" >&2; exit 2 ;;
esac
````

#### `db/migrations/001_core.sql`

````sql
-- research-agent-ik: core business schema (Stage 1)
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS vec;
CREATE SCHEMA IF NOT EXISTS obs;
CREATE SCHEMA IF NOT EXISTS lg;

CREATE TABLE core.tenants (
  tnt_id text PRIMARY KEY, name text NOT NULL, tier text DEFAULT 'standard',
  rate_limit_rpm int DEFAULT 60, daily_budget_usd numeric(10,2) DEFAULT 5,
  created_at timestamptz DEFAULT now());

CREATE TABLE core.releases (
  tnt_id text REFERENCES core.tenants, release_id text, name text, status text DEFAULT 'active',
  released_at date, PRIMARY KEY (tnt_id, release_id));

CREATE TABLE core.users (
  tnt_id text REFERENCES core.tenants, user_id text, email text, password_hash text,
  roles text[] DEFAULT '{engineering}', PRIMARY KEY (tnt_id, user_id));
CREATE UNIQUE INDEX ON core.users (tnt_id, email);

CREATE TABLE core.sessions (
  session_id uuid PRIMARY KEY, tnt_id text NOT NULL, user_id text NOT NULL, release_id text NOT NULL,
  thread_id text NOT NULL, started_at timestamptz DEFAULT now(), last_seen_at timestamptz);

CREATE TABLE core.queries (
  query_id uuid PRIMARY KEY, tnt_id text NOT NULL, user_id text NOT NULL, release_id text NOT NULL,
  session_id uuid REFERENCES core.sessions, query text NOT NULL,
  status text NOT NULL DEFAULT 'received',  -- received|running|awaiting_review|answered|refused|failed
  created_at timestamptz DEFAULT now(), completed_at timestamptz);
CREATE INDEX ON core.queries (tnt_id, release_id, created_at DESC);

CREATE TABLE core.answers (
  answer_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), query_id uuid UNIQUE REFERENCES core.queries,
  version int DEFAULT 1, body_md text, confidence text, grounded_ratio real, judge_score real,
  notes text[] DEFAULT '{}', degraded_sources text[] DEFAULT '{}', created_at timestamptz DEFAULT now());

CREATE TABLE core.citations (
  answer_id uuid REFERENCES core.answers ON DELETE CASCADE, marker int, doc_id text, chunk_id uuid,
  source text, title text, snippet text, url text, release_id text, PRIMARY KEY (answer_id, marker));

CREATE TABLE core.feedback (
  feedback_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), query_id uuid REFERENCES core.queries, user_id text,
  rating smallint CHECK (rating IN (-1, 1)), reason text, comment text, created_at timestamptz DEFAULT now());

CREATE TABLE core.hitl_reviews (
  review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), query_id uuid UNIQUE REFERENCES core.queries,
  thread_id text, reason text, draft_md text, reviewer_id text, decision text, edited_md text,
  created_at timestamptz DEFAULT now(), decided_at timestamptz);

CREATE TABLE core.source_registry (
  source text PRIMARY KEY, kind text, parser text, chunker text, enabled bool DEFAULT true,
  display_name text, friendly_down_msg text);
````

#### `db/migrations/002_vector.sql`

````sql
-- documents, chunks (partitioned by tenant) and long-term memory (Stages 1, 3, 6)
CREATE TABLE vec.documents (
  tnt_id text, doc_id text, release_id text, source text, title text, path text,
  content_sha256 text, acl_roles text[], created_at timestamptz, updated_at timestamptz, meta jsonb,
  ingested_at timestamptz DEFAULT now(), PRIMARY KEY (tnt_id, doc_id, release_id));

CREATE TABLE vec.chunks (
  chunk_id uuid, tnt_id text NOT NULL, release_id text NOT NULL, doc_id text NOT NULL,
  source text NOT NULL, ord int, text text NOT NULL, tokens int,
  embedding vector(1536),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
  acl_roles text[], doc_updated_at timestamptz, meta jsonb,
  PRIMARY KEY (tnt_id, chunk_id)
) PARTITION BY LIST (tnt_id);
CREATE TABLE vec.chunks_acme    PARTITION OF vec.chunks FOR VALUES IN ('acme-motors');
CREATE TABLE vec.chunks_zenith  PARTITION OF vec.chunks FOR VALUES IN ('zenith-auto');
CREATE TABLE vec.chunks_default PARTITION OF vec.chunks DEFAULT;
CREATE INDEX ON vec.chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX ON vec.chunks USING gin (tsv);
CREATE INDEX ON vec.chunks (tnt_id, release_id, source);
CREATE INDEX ON vec.chunks (tnt_id, doc_id, release_id);

CREATE TABLE vec.memory_long (
  memory_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tnt_id text, release_id text, user_id text,
  query text, answer_md text, citations jsonb, judge_score real, feedback smallint,
  embedding vector(1536), created_at timestamptz DEFAULT now(), expires_at timestamptz);
CREATE INDEX ON vec.memory_long USING hnsw (embedding vector_cosine_ops);
CREATE INDEX ON vec.memory_long (tnt_id, release_id);
````

#### `db/migrations/003_obs.sql`

````sql
-- structured observability without external tools (Stage 9, requirement 10)
CREATE TABLE obs.runs (
  run_id uuid PRIMARY KEY, thread_id text, session_id uuid, query_id uuid, trace_id text,
  tnt_id text, user_id text, release_id text, graph_version text, status text, error_code text,
  memory_hit bool, started_at timestamptz, ended_at timestamptz, latency_ms int, total_tokens int,
  cost_usd numeric(10,6), iterations int);
CREATE INDEX ON obs.runs (tnt_id, started_at DESC);
CREATE INDEX ON obs.runs (query_id);

CREATE TABLE obs.spans (
  span_id text PRIMARY KEY, trace_id text, parent_span_id text, run_id uuid, tnt_id text,
  service text, name text, kind text, status text, attrs jsonb,
  started_at timestamptz, ended_at timestamptz, duration_ms int);
CREATE INDEX ON obs.spans (trace_id);
CREATE INDEX ON obs.spans (run_id);

CREATE TABLE obs.llm_calls (
  call_id uuid PRIMARY KEY, span_id text, run_id uuid, tnt_id text, node text, model text,
  prompt_tokens int, completion_tokens int, cost_usd numeric(10,6), latency_ms int, cache_hit bool,
  finish_reason text, created_at timestamptz DEFAULT now());
CREATE INDEX ON obs.llm_calls (run_id);

CREATE TABLE obs.tool_calls (
  call_id uuid PRIMARY KEY, span_id text, run_id uuid, tnt_id text, tool text, args jsonb,
  status text, error_code text, result_count int, latency_ms int, created_at timestamptz DEFAULT now());
CREATE INDEX ON obs.tool_calls (tool, created_at DESC);
CREATE INDEX ON obs.tool_calls (run_id);

CREATE TABLE obs.checkpoints (
  thread_id text, checkpoint_id text, run_id uuid, node text, step int, state_digest jsonb,
  created_at timestamptz DEFAULT now(), PRIMARY KEY (thread_id, checkpoint_id));

CREATE TABLE obs.evaluations (
  eval_id uuid PRIMARY KEY, run_id uuid, query_id uuid, evaluator text,
  faithfulness real, relevance real, completeness real, citation_precision real, overall real,
  verdict text, rationale text, created_at timestamptz DEFAULT now());

CREATE TABLE obs.guardrail_events (
  event_id uuid PRIMARY KEY, run_id uuid, stage text, rule text, action text, detail jsonb,
  created_at timestamptz DEFAULT now());

CREATE TABLE obs.source_health (
  tnt_id text, source text, window_start timestamptz, calls int, errors int, p95_ms int,
  avg_relevance real, PRIMARY KEY (tnt_id, source, window_start));

CREATE TABLE obs.budget_ledger (
  tnt_id text, day date, tokens bigint DEFAULT 0, cost_usd numeric(12,6) DEFAULT 0, PRIMARY KEY (tnt_id, day));

CREATE TABLE obs.alerts (
  alert_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tnt_id text, rule text, detail jsonb,
  status text DEFAULT 'open', created_at timestamptz DEFAULT now());
````

#### `db/migrations/004_seed.sql`

````sql
-- Seed tenants, releases, users (password for every seed user: "pass"), and the source registry.
INSERT INTO core.tenants (tnt_id, name, tier, rate_limit_rpm, daily_budget_usd) VALUES
  ('acme-motors', 'Acme Motors', 'enterprise', 120, 20),
  ('zenith-auto', 'Zenith Auto', 'standard', 60, 5);

INSERT INTO core.releases (tnt_id, release_id, name, released_at) VALUES
  ('acme-motors', 'R24.3', 'Release 24.3', '2024-11-15'),
  ('acme-motors', 'R25.1', 'Release 25.1', '2025-05-20'),
  ('acme-motors', 'R25.2', 'Release 25.2', '2025-11-18'),
  ('zenith-auto', 'Z1.0', 'Zenith 1.0', '2025-03-01'),
  ('zenith-auto', 'Z1.1', 'Zenith 1.1', '2025-09-01');

INSERT INTO core.source_registry (source, kind, parser, chunker, display_name) VALUES
  ('wiki', 'both', 'wiki', 'markdown', 'Wiki'),
  ('wiki-public', 'folder', 'wiki', 'markdown', 'Wikipedia background'),
  ('jira', 'both', 'jira', 'jira', 'Jira'),
  ('meetings', 'both', 'meetings', 'meetings', 'Meeting notes'),
  ('products', 'both', 'products', 'products', 'Product catalog'),
  ('roadmaps', 'folder', 'markdown', 'markdown', 'Roadmaps'),
  ('reports', 'folder', 'reports', 'markdown', 'Status reports'),
  ('signals', 'folder', 'signals', 'single', 'VSS signal catalog'),
  ('sdv-services', 'folder', 'sdv-services', 'single', 'SDV service catalog'),
  ('pipelines', 'folder', 'pipelines', 'single', 'CI/CD and OTA pipelines'),
  ('web', 'live_tool', 'web', 'tokens', 'External web');
````

#### `db/migrations/005_roles_rls.sql`

````sql
-- Per-service roles, row-level security and ACL columns (Stage 1 section 6)

-- 0. ACL columns used by the output ACL (Stages 2, 3, 8)
ALTER TABLE core.users    ADD COLUMN clearance text DEFAULT 'internal', ADD COLUMN programs text[] DEFAULT '{}';
ALTER TABLE vec.documents ADD COLUMN classification text DEFAULT 'internal', ADD COLUMN programs text[] DEFAULT '{}';
ALTER TABLE vec.chunks    ADD COLUMN classification text DEFAULT 'internal', ADD COLUMN programs text[] DEFAULT '{}';
CREATE TABLE core.clearance_levels (level text PRIMARY KEY, rank int UNIQUE);
INSERT INTO core.clearance_levels VALUES ('public',0),('internal',1),('confidential',2),('restricted',3);
ALTER TABLE core.tenants      ADD COLUMN acl_disclosure text DEFAULT 'note';          -- note | silent
ALTER TABLE core.hitl_reviews ADD COLUMN max_classification text, ADD COLUMN programs text[] DEFAULT '{}';

-- seed users (bcrypt of "pass")
INSERT INTO core.users (tnt_id, user_id, email, password_hash, roles, clearance, programs) VALUES
 ('acme-motors','alice','alice@acme.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering}','internal','{audi-q6}'),
 ('acme-motors','bob','bob@acme.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering}','internal','{}'),
 ('acme-motors','rita','rita@acme.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering,reviewer}','confidential','{audi-q6,bmw-nx}'),
 ('acme-motors','adam','adam@acme.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering,admin}','internal','{}'),
 ('acme-motors','fiona','fiona@acme.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering,finance}','confidential','{}'),
 ('acme-motors','sam','sam@acme.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering,safety,legal,reviewer}','restricted','{audi-q6,bmw-nx}'),
 ('zenith-auto','zoe','zoe@zenith.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering}','internal','{}'),
 ('zenith-auto','zack','zack@zenith.test','$2b$10$FRIpVJBqjPvKmae06exR4..JRQhK/xnT2mO6YzDvH0G086k9XZJhS','{engineering,admin}','internal','{}');

-- 1. Owner and login roles (dev passwords = role name; in production set them from a secret store)
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_owner') THEN CREATE ROLE ra_owner NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_migrator') THEN
    CREATE ROLE ra_migrator LOGIN PASSWORD 'ra_migrator' IN ROLE ra_owner; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_gateway') THEN CREATE ROLE ra_gateway LOGIN PASSWORD 'ra_gateway'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_orchestrator') THEN CREATE ROLE ra_orchestrator LOGIN PASSWORD 'ra_orchestrator'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_retrieval') THEN CREATE ROLE ra_retrieval LOGIN PASSWORD 'ra_retrieval'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_ingestion') THEN CREATE ROLE ra_ingestion LOGIN PASSWORD 'ra_ingestion'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_obs_writer') THEN CREATE ROLE ra_obs_writer LOGIN PASSWORD 'ra_obs_writer'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_analyst') THEN CREATE ROLE ra_analyst LOGIN PASSWORD 'ra_analyst'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_auditor') THEN CREATE ROLE ra_auditor LOGIN PASSWORD 'ra_auditor' BYPASSRLS; END IF;
END $$;

DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT schemaname, tablename FROM pg_tables WHERE schemaname IN ('core','vec','obs') LOOP
    EXECUTE format('ALTER TABLE %I.%I OWNER TO ra_owner', r.schemaname, r.tablename);
  END LOOP;
END $$;
ALTER SCHEMA core OWNER TO ra_owner;
ALTER SCHEMA vec OWNER TO ra_owner;
ALTER SCHEMA obs OWNER TO ra_owner;
ALTER SCHEMA lg OWNER TO ra_orchestrator;

-- 2. Schema usage
GRANT USAGE ON SCHEMA core TO ra_gateway, ra_orchestrator, ra_ingestion, ra_retrieval, ra_analyst, ra_auditor;
GRANT USAGE ON SCHEMA vec  TO ra_orchestrator, ra_retrieval, ra_ingestion;
GRANT USAGE ON SCHEMA obs  TO ra_gateway, ra_orchestrator, ra_obs_writer, ra_analyst, ra_auditor;

-- 3. Table privileges (least privilege per service)
GRANT SELECT ON core.tenants, core.releases, core.clearance_levels
  TO ra_gateway, ra_orchestrator, ra_ingestion, ra_retrieval;
GRANT SELECT, INSERT, UPDATE ON core.users, core.sessions, core.queries TO ra_gateway;
GRANT SELECT, INSERT ON core.feedback TO ra_gateway;
GRANT SELECT ON core.answers, core.citations, core.hitl_reviews TO ra_gateway;

GRANT SELECT (tnt_id, user_id, roles, clearance, programs) ON core.users TO ra_orchestrator;
GRANT SELECT ON core.sessions, core.source_registry TO ra_orchestrator;
GRANT SELECT, UPDATE ON core.queries TO ra_orchestrator;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.answers, core.citations, core.hitl_reviews TO ra_orchestrator;
GRANT SELECT ON core.feedback TO ra_orchestrator;
GRANT SELECT ON vec.chunks, vec.documents TO ra_orchestrator;
GRANT SELECT, INSERT, UPDATE ON vec.memory_long TO ra_orchestrator;
GRANT SELECT ON obs.tool_calls, obs.evaluations, obs.runs TO ra_orchestrator;
GRANT SELECT, INSERT ON obs.source_health TO ra_orchestrator;

GRANT SELECT ON vec.chunks, vec.documents TO ra_retrieval;
GRANT SELECT, INSERT, UPDATE, DELETE ON vec.chunks, vec.documents TO ra_ingestion;
GRANT SELECT ON core.source_registry TO ra_ingestion;

GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA obs TO ra_obs_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA obs TO ra_gateway, ra_analyst, ra_auditor;

-- 4. Column grants: analysts and auditors never see secrets
GRANT SELECT (query_id, tnt_id, user_id, release_id, status, created_at, completed_at) ON core.queries TO ra_analyst;
GRANT SELECT (tnt_id, user_id, roles) ON core.users TO ra_analyst;
GRANT SELECT ON core.tenants, core.releases, core.sessions, core.queries, core.answers, core.citations,
                core.feedback, core.hitl_reviews TO ra_auditor;
GRANT SELECT (tnt_id, user_id, email, roles, clearance, programs) ON core.users TO ra_auditor;

-- 5. Session settings read by policies
CREATE FUNCTION core.app_tnt()  RETURNS text LANGUAGE sql STABLE AS $f$ SELECT nullif(current_setting('app.tnt_id', true), '') $f$;
CREATE FUNCTION core.app_user() RETURNS text LANGUAGE sql STABLE AS $f$ SELECT nullif(current_setting('app.user_id', true), '') $f$;
CREATE FUNCTION core.app_has_role(r text) RETURNS bool LANGUAGE sql STABLE AS
  $f$ SELECT r = ANY (string_to_array(coalesce(current_setting('app.roles', true), ''), ',')) $f$;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA core TO PUBLIC;

-- 6. Tenant isolation on every table that has tnt_id (fails closed when app.tnt_id is unset)
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['core.releases','core.users','core.sessions','core.queries','vec.documents','vec.chunks',
                           'vec.memory_long','obs.runs','obs.spans','obs.llm_calls','obs.tool_calls',
                           'obs.source_health','obs.budget_ledger','obs.alerts'] LOOP
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %s USING (tnt_id = core.app_tnt()) WITH CHECK (tnt_id = core.app_tnt())', t);
  END LOOP;
END $$;

-- 7. Child tables inherit visibility from their parent row (the sub-select is itself filtered by RLS)
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['core.answers','core.feedback','core.hitl_reviews'] LOOP
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY via_query ON %s USING (EXISTS (SELECT 1 FROM core.queries q WHERE q.query_id = %s.query_id))', t, split_part(t, '.', 2));
  END LOOP;
  FOREACH t IN ARRAY ARRAY['obs.checkpoints','obs.evaluations','obs.guardrail_events'] LOOP
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY via_run ON %s USING (EXISTS (SELECT 1 FROM obs.runs r WHERE r.run_id = %s.run_id))', t, split_part(t, '.', 2));
  END LOOP;
END $$;
ALTER TABLE core.citations ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.citations FORCE ROW LEVEL SECURITY;
CREATE POLICY via_answer ON core.citations USING (EXISTS (SELECT 1 FROM core.answers a WHERE a.answer_id = citations.answer_id));

-- 8. Users see only their own queries unless they review or administer (services act as the user)
CREATE POLICY own_queries ON core.queries AS RESTRICTIVE USING (
  user_id = core.app_user() OR core.app_has_role('reviewer') OR core.app_has_role('admin')
  OR core.app_has_role('service'));

-- 9. obs-writer works across tenants
DO $$ DECLARE t text; BEGIN
  FOR t IN SELECT format('%I.%I', schemaname, tablename) FROM pg_tables WHERE schemaname = 'obs' LOOP
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY writer_all ON %s FOR ALL TO ra_obs_writer USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
````

#### `db/migrations/006_trgm.sql`

````sql
-- exact-identifier search leg (Jira keys, VSS paths, part numbers) uses a trigram index (Stage 3)
CREATE INDEX IF NOT EXISTS chunks_text_trgm ON vec.chunks USING gin (text gin_trgm_ops);
````

#### `db/migrations/007_web.sql`

````sql
-- Web search ingestion (Stage 12)
CREATE TABLE core.web_sources (
  tnt_id text, domain text, policy text CHECK (policy IN ('allow','deny')), trust smallint DEFAULT 2,
  PRIMARY KEY (tnt_id, domain));
ALTER TABLE core.web_sources OWNER TO ra_owner;
ALTER TABLE core.tenants ADD COLUMN web_search_enabled bool DEFAULT true,
                         ADD COLUMN web_mode text DEFAULT 'allowlist',       -- allowlist | open_with_denylist
                         ADD COLUMN web_ttl_days int DEFAULT 14;
ALTER TABLE vec.documents ADD COLUMN expires_at timestamptz;

CREATE TABLE obs.web_fetches (
  fetch_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), run_id uuid, tnt_id text, url text, domain text,
  query_sent text, status text, bytes int, chunks int, created_at timestamptz DEFAULT now());
ALTER TABLE obs.web_fetches OWNER TO ra_owner;
ALTER TABLE obs.web_fetches ENABLE ROW LEVEL SECURITY;
ALTER TABLE obs.web_fetches FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON obs.web_fetches USING (tnt_id = core.app_tnt()) WITH CHECK (tnt_id = core.app_tnt());
CREATE POLICY writer_all ON obs.web_fetches FOR ALL TO ra_obs_writer USING (true) WITH CHECK (true);
GRANT SELECT, INSERT, UPDATE ON obs.web_fetches TO ra_obs_writer;
GRANT SELECT ON obs.web_fetches TO ra_gateway, ra_analyst, ra_auditor;

INSERT INTO core.web_sources (tnt_id, domain, policy, trust)
SELECT t.tnt_id, d.domain, 'allow', d.trust FROM core.tenants t, (VALUES
  ('android.com', 3), ('covesa.global', 3), ('autosar.org', 3), ('eclipse.org', 3), ('unece.org', 3),
  ('iso.org', 3), ('sae.org', 3), ('soafee.io', 3), ('wikipedia.org', 2), ('github.com', 2),
  ('example-automotive.test', 2)) AS d(domain, trust);
INSERT INTO core.web_sources (tnt_id, domain, policy, trust)
SELECT tnt_id, 'blocked-spam.test', 'deny', 0 FROM core.tenants;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ra_websearch') THEN
    CREATE ROLE ra_websearch LOGIN PASSWORD 'ra_websearch'; END IF;
END $$;
GRANT USAGE ON SCHEMA core, vec, obs TO ra_websearch;
GRANT SELECT ON core.tenants, core.web_sources TO ra_websearch;
GRANT SELECT (tnt_id, programs) ON core.users TO ra_websearch;
GRANT SELECT, INSERT, UPDATE, DELETE ON vec.documents, vec.chunks TO ra_websearch;   -- RLS still limits to the tenant
GRANT INSERT ON obs.guardrail_events TO ra_websearch;
CREATE POLICY websearch_only_web ON vec.chunks AS RESTRICTIVE FOR ALL TO ra_websearch
  USING (source = 'web') WITH CHECK (source = 'web' AND classification = 'public');
CREATE POLICY websearch_only_web ON vec.documents AS RESTRICTIVE FOR ALL TO ra_websearch
  USING (source = 'web') WITH CHECK (source = 'web' AND classification = 'public');
````

#### `db/migrations/008_obs_views.sql`

````sql
-- Read side of observability (Stage 9): views used by the admin API and the Streamlit admin page
CREATE VIEW obs.v_run_summary WITH (security_invoker = true) AS
SELECT r.run_id, r.tnt_id, r.release_id, r.query_id, r.thread_id, r.trace_id, r.status, r.latency_ms,
       r.cost_usd, r.iterations, r.memory_hit, r.started_at,
       (SELECT count(*) FROM obs.tool_calls t WHERE t.run_id = r.run_id AND t.status <> 'ok') AS tool_errors,
       (SELECT overall FROM obs.evaluations e WHERE e.run_id = r.run_id AND e.evaluator = 'judge'
         ORDER BY e.created_at DESC LIMIT 1) AS judge_overall
FROM obs.runs r;

CREATE VIEW obs.v_tenant_daily WITH (security_invoker = true) AS
SELECT tnt_id, date_trunc('day', started_at) AS day, count(*) AS runs,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms, sum(cost_usd) AS cost_usd,
       avg((status = 'answered')::int) AS answer_rate
FROM obs.runs GROUP BY 1, 2;

CREATE VIEW obs.v_tool_health WITH (security_invoker = true) AS
SELECT tnt_id, tool, date_trunc('hour', created_at) AS hour, count(*) AS calls,
       avg((status <> 'ok')::int) AS error_rate,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms
FROM obs.tool_calls GROUP BY 1, 2, 3;

ALTER VIEW obs.v_run_summary OWNER TO ra_owner;
ALTER VIEW obs.v_tenant_daily OWNER TO ra_owner;
ALTER VIEW obs.v_tool_health OWNER TO ra_owner;
GRANT SELECT ON obs.v_run_summary, obs.v_tenant_daily, obs.v_tool_health TO ra_gateway, ra_analyst, ra_auditor;
````

#### `tests/integration/conftest.py`

````python
"""Integration tests run against the running stack (docker compose up, or scripts/run_local.sh start)
with LLM_PROVIDER=fake. Scenario-specific LLM behaviour is scripted through Redis keys fake:script:<node>."""
import json
import os
import uuid

import httpx
import psycopg
import pytest
import redis

GATEWAY = os.getenv("GATEWAY", "http://127.0.0.1:8000")
SVC = {"retrieval": os.getenv("RETRIEVAL", "http://127.0.0.1:8200"), "tools": os.getenv("TOOLS", "http://127.0.0.1:8300"),
       "websearch": os.getenv("WEBSEARCH", "http://127.0.0.1:8500"), "ingestion": os.getenv("INGESTION", "http://127.0.0.1:8400")}
ADMIN = {"X-Admin-Token": os.getenv("ADMIN_TOKEN", "dev-admin")}
DSN = os.getenv("TEST_DSN", "postgresql://ra:ra@localhost:5432/research")
CORPUS = os.getenv("CORPUS_ROOT", os.path.expanduser("~/research-data"))


@pytest.fixture(scope="session")
def r():
    return redis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)


@pytest.fixture(autouse=True)
def clean(r):
    def wipe():
        for pat in ("rl:*", "fault:*", "fake:script:*", "cb:*", "cache:ans:*", "budget:*", "srcq:*"):
            for k in r.scan_iter(pat):
                r.delete(k)
    wipe()
    yield
    wipe()


@pytest.fixture(scope="session")
def db():
    with psycopg.connect(DSN, autocommit=True) as con:
        yield con


class Client:
    def __init__(self, user, tnt="acme-motors", release=None):
        r = httpx.post(GATEWAY + "/v1/auth/login", json={"tnt_id": tnt, "user_id": user, "password": "pass"})
        r.raise_for_status()
        self.login = r.json()
        self.h = {"Authorization": "Bearer " + self.login["access_token"]}
        self.release = release or self.login["releases"][0]
        self.session = self.post("/v1/sessions", {"release_id": self.release}).json()

    def get(self, path, **kw):
        return httpx.get(GATEWAY + path, headers=self.h, timeout=90, **kw)

    def post(self, path, body):
        return httpx.post(GATEWAY + path, json=body, headers=self.h, timeout=90)

    def ask(self, q):
        r = self.post("/v1/query", {"session_id": self.session["session_id"], "query": q})
        return r.status_code, r.json()


@pytest.fixture
def client():
    return Client


def ctx_headers(user="alice", tnt="acme-motors", release="R25.2", roles="engineering", clearance="internal",
                programs="audi-q6"):
    return {"X-Tenant-Id": tnt, "X-User-Id": user, "X-Release-Id": release, "X-Session-Id": str(uuid.uuid4()),
            "X-Query-Id": str(uuid.uuid4()), "X-Roles": roles, "X-Clearance": clearance, "X-Programs": programs}


def script(r, node, value):
    r.set(f"fake:script:{node}", json.dumps(value))
````

#### `tests/integration/test_s01_database.py`

````python
"""Step 1: schemas, seed data, per-service roles and row-level security. Needs only Postgres and Redis."""
import psycopg
import pytest

from conftest import DSN


def as_role(role):
    return psycopg.connect(DSN.replace("ra:ra@", f"{role}:{role}@"), autocommit=True)


def test_seed_data(db):
    assert {r[0] for r in db.execute("SELECT tnt_id FROM core.tenants")} == {"acme-motors", "zenith-auto"}
    assert db.execute("SELECT count(*) FROM core.releases").fetchone()[0] == 5
    assert db.execute("SELECT count(*) FROM core.users").fetchone()[0] == 8
    assert db.execute("SELECT count(*) FROM core.web_sources WHERE policy='allow'").fetchone()[0] >= 10


def test_no_tenant_set_means_no_rows():
    with as_role("ra_gateway") as con:
        assert con.execute("SELECT count(*) FROM core.users").fetchone()[0] == 0


def test_tenant_isolation():
    with as_role("ra_gateway") as con:
        con.execute("SELECT set_config('app.tnt_id', 'zenith-auto', false)")
        assert {u for (u,) in con.execute("SELECT user_id FROM core.users")} == {"zoe", "zack"}


def test_least_privilege():
    with as_role("ra_retrieval") as con:
        con.execute("SELECT set_config('app.tnt_id', 'acme-motors', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("INSERT INTO vec.documents (tnt_id, doc_id, release_id) VALUES ('acme-motors','x','R25.2')")
    with as_role("ra_analyst") as con:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("SELECT query FROM core.queries")             # analysts never see question text


def test_websearch_role_may_only_write_public_web_chunks():
    with as_role("ra_websearch") as con:
        con.execute("SELECT set_config('app.tnt_id', 'acme-motors', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("INSERT INTO vec.documents (tnt_id, doc_id, release_id, source, classification) "
                        "VALUES ('acme-motors','w1','R25.2','wiki','internal')")
````

## Check

```bash
python build-guide/check.py 1
```

```text
  ok    all 16 files of step 1 match the guide
  ok    pytest tests/integration/test_s01_database.py: 5 passed
Step 1 passed.
```

Try it by hand: `psql -U ra research -c "set role ra_gateway; select count(*) from core.users"` prints 0, because no tenant is set.

## If something fails

| You see | Do |
|---|---|
| `extension "vector" is not available` | install `postgresql-16-pgvector` (or `brew install pgvector`) and restart Postgres |
| `relation ... already exists` | the migrations ran before: drop and recreate the database (above) |
| `connection refused` on 6379 | start Redis: `sudo service redis-server start` |
| `password authentication failed for user "ra"` | recreate the role with password `ra`, or set `TEST_DSN` and `DSN` |

---

[← Step 0: Read me first](00-READ-ME-FIRST.md) · [Step 2: Shared libraries: llmcore and common →](02-shared-libraries.md)
