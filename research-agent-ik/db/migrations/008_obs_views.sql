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