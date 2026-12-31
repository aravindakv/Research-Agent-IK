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