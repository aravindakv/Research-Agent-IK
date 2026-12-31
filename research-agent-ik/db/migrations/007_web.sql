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