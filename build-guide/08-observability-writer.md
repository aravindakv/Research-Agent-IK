# Step 8: Observability writer

**Goal:** structured observability in Postgres without external tools (requirement 10): every span, LLM call, tool call, checkpoint, evaluation and guardrail event becomes a row you can query.

**Check:** `python build-guide/check.py 8`: events become rows, a later event for the same run updates it, unknown tables are ignored, and step 7's web fetch log now fills.

## How it works

Services never write observability rows themselves. `common/obs/tracer.py` (step 2) puts `{"t": table, "row": json}` events on the Redis stream `obs:events`, which costs a fraction of a millisecond and cannot slow or break a request. The obs-writer:

- reads the stream in a consumer group, 500 events at a time;
- writes only to tables of the `obs` schema and only columns that exist there, so a malformed event cannot write elsewhere;
- converts epoch seconds in `*_at` columns to timestamps and JSON columns to `jsonb`;
- upserts `runs` and `checkpoints`, keeping earlier values for missing fields (a run's start and end arrive as two events);
- writes parents first, so a run exists before its tool calls;
- every minute rolls tool calls into `obs.source_health` and opens an alert when a source fails more than half its calls.

It logs in as `ra_obs_writer`, the only role with the `writer_all` policy across tenants.

The ids that tie it together: `trace_id` (one question across services), `run_id` (one orchestrator run), `thread_id` (LangGraph's conversation thread plus the query), `session_id`, `query_id`, `span_id`/`parent_span_id`, and `checkpoint_id` (step 10).

## Files

4 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 8 --write`.

| File | What it is |
|---|---|
| `services/obs_writer/requirements.txt` |  |
| `services/obs_writer/app/__init__.py` |  |
| `services/obs_writer/app/main.py` | obs-writer: drains the obs:events Redis stream into the obs.* tables in batches (Stage 9, requirement 10). |
| `tests/integration/test_s08_obs_writer.py` | Step 8: the obs-writer drains obs:events into the obs tables. |

#### `services/obs_writer/requirements.txt`

````text
uvicorn[standard]>=0.30
````

#### `services/obs_writer/app/__init__.py`

````python

````

#### `services/obs_writer/app/main.py`

````python
"""obs-writer: drains the obs:events Redis stream into the obs.* tables in batches (Stage 9, requirement 10).

Each event is {"t": <table>, "row": <json>}. Only whitelisted tables and columns are written; epoch floats in
*_at columns become timestamps. Runs as ra_obs_writer, which has the writer_all RLS policy.
Also rolls source health into obs.source_health and raises simple alerts every minute.
"""
import asyncio
import datetime as dt
import json
import logging
import os
import socket

import asyncpg
import redis.asyncio as aioredis

from common.settings import settings

STREAM, GROUP = "obs:events", "obs-writer"
log = logging.getLogger("obs-writer")
CONFLICT = {"runs": "(run_id)", "checkpoints": "(thread_id, checkpoint_id)"}
JSONB = {"attrs", "args", "detail", "state_digest"}
UUIDS = {"run_id", "query_id", "session_id", "call_id", "eval_id", "event_id", "fetch_id"}
_cols: dict[str, list[str]] = {}


async def columns(con, table: str) -> list[str]:
    if table not in _cols:
        _cols[table] = [r["column_name"] for r in await con.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='obs' AND table_name=$1", table)]
    return _cols[table]


def coerce(k: str, v):
    if v is None:
        return None
    if k.endswith("_at") and isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v, dt.timezone.utc)
    if k.endswith("_at") and isinstance(v, str):
        return dt.datetime.fromisoformat(v)
    if k in JSONB:
        return json.dumps(v, default=str)
    if k == "cost_usd":
        return float(v)
    return v


async def write(con, table: str, rows: list[dict]):
    cols = await columns(con, table)
    if not cols:
        return
    for row in rows:
        keys = [k for k in row if k in cols]
        vals = [coerce(k, row[k]) for k in keys]
        ph = ", ".join(f"${i + 1}" + ("::jsonb" if k in JSONB else "") for i, k in enumerate(keys))
        upd = ", ".join(f"{k}=COALESCE(EXCLUDED.{k}, obs.{table}.{k})" for k in keys)
        tail = f"ON CONFLICT {CONFLICT[table]} DO UPDATE SET {upd}" if table in CONFLICT else "ON CONFLICT DO NOTHING"
        try:
            await con.execute(f"INSERT INTO obs.{table} ({', '.join(keys)}) VALUES ({ph}) {tail}", *vals)
        except Exception as e:                      # one bad row never blocks the batch
            log.warning("obs write %s failed: %s", table, e)


async def rollup(con):
    """Per-tenant source health for the last 5 minutes (feeds the planner's routing), plus alerts."""
    await con.execute("""
        INSERT INTO obs.source_health (tnt_id, source, window_start, calls, errors, p95_ms)
        SELECT tnt_id, tool, date_trunc('minute', now()) - interval '5 min', count(*),
               count(*) FILTER (WHERE status <> 'ok'),
               percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)::int
        FROM obs.tool_calls WHERE created_at > now() - interval '5 min' GROUP BY 1, 2
        ON CONFLICT (tnt_id, source, window_start) DO UPDATE SET calls=EXCLUDED.calls, errors=EXCLUDED.errors,
          p95_ms=EXCLUDED.p95_ms""")
    await con.execute("""
        INSERT INTO obs.alerts (tnt_id, rule, detail)
        SELECT tnt_id, 'source_error_rate', jsonb_build_object('source', source, 'errors', errors, 'calls', calls)
        FROM obs.source_health WHERE window_start = date_trunc('minute', now()) - interval '5 min'
          AND calls >= 5 AND errors::real / calls > 0.5
          AND NOT EXISTS (SELECT 1 FROM obs.alerts a WHERE a.rule='source_error_rate' AND a.status='open'
                          AND a.created_at > now() - interval '15 min' AND a.detail->>'source' = source_health.source)""")


async def run(stop: asyncio.Event | None = None):
    r = aioredis.from_url(settings.redis_url, decode_responses=True)
    pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=4)
    try:
        await r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception:
        pass
    name = f"{socket.gethostname()}-{os.getpid()}"
    last_roll = 0.0
    loop = asyncio.get_running_loop()
    while not (stop and stop.is_set()):
        resp = await r.xreadgroup(GROUP, name, {STREAM: ">"}, count=500, block=500)
        batch: dict[str, list[dict]] = {}
        ids = []
        for _, msgs in resp or []:
            for mid, f in msgs:
                ids.append(mid)
                try:
                    batch.setdefault(f["t"], []).append(json.loads(f["row"]))
                except Exception:
                    pass
        if batch:
            async with pool.acquire() as con:
                for t in ("runs", *[x for x in batch if x != "runs"]):   # parents first
                    if t in batch:
                        await write(con, t, batch[t])
            await r.xack(STREAM, GROUP, *ids)
        if loop.time() - last_roll > 60:
            last_roll = loop.time()
            try:
                async with pool.acquire() as con:
                    await rollup(con)
            except Exception as e:
                log.warning("rollup failed: %s", e)
    await pool.close()
    await r.aclose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
````

#### `tests/integration/test_s08_obs_writer.py`

````python
"""Step 8: the obs-writer drains obs:events into the obs tables."""
import json
import time
import uuid


def test_events_become_rows(r, db):
    run = str(uuid.uuid4())
    r.xadd("obs:events", {"t": "runs", "row": json.dumps({"run_id": run, "tnt_id": "acme-motors", "status": "running",
                                                          "started_at": time.time()})})
    r.xadd("obs:events", {"t": "runs", "row": json.dumps({"run_id": run, "status": "answered", "latency_ms": 1234,
                                                          "ended_at": time.time()})})
    r.xadd("obs:events", {"t": "tool_calls", "row": json.dumps({"call_id": str(uuid.uuid4()), "run_id": run,
                          "tnt_id": "acme-motors", "tool": "jira_search", "status": "ok", "args": {"jql": "x"},
                          "latency_ms": 12, "created_at": time.time()})})
    r.xadd("obs:events", {"t": "nope; DROP TABLE x", "row": "{}"})                       # unknown table: ignored
    for _ in range(20):
        row = db.execute("SELECT status, latency_ms, tnt_id FROM obs.runs WHERE run_id=%s", (run,)).fetchone()
        if row and row[0] == "answered":
            break
        time.sleep(0.5)
    assert row == ("answered", 1234, "acme-motors")                                      # upsert kept tnt_id
    assert db.execute("SELECT args->>'jql' FROM obs.tool_calls WHERE run_id=%s", (run,)).fetchone()[0] == "x"
````

## Check

```bash
python build-guide/check.py 8
```

Expected: `test_s08_obs_writer.py` and `test_s07_websearch.py` pass with nothing skipped.

`psql -U ra research -c "select tool, status, count(*) from obs.tool_calls group by 1,2"` is empty for now; from step 10 on it fills with every question.

---

[← Step 7: Web search ingestion for automotive topics](07-web-search.md) · [Step 9: Gateway: JWT, sessions, rate limits, breaker and id propagation →](09-gateway.md)
