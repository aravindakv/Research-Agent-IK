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