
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