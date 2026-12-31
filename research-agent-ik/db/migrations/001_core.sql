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