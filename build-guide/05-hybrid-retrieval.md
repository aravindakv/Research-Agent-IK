# Step 5: Retrieval service: hybrid search with ACL in SQL

**Goal:** one endpoint that returns the best chunks for a question, only from the user's tenant and release, and only what the user may see.

**Check:** `python build-guide/check.py 5`: release and entitlement filters, prices only for finance, tenant isolation, exact ids, new content searchable.

## How it works

`POST /search {query, k, sources?, since?}` with the context headers. The service embeds the query (cached), then runs `llmcore.rag.retrieval.pg_search`: one SQL statement with three legs, each filtered before ranking by tenant (RLS), release (the user's release plus `_shared` and `_web`) and ACL (roles, clearance, programs), fused with reciprocal rank fusion (k = 60):

1. **vector**: cosine distance on the HNSW index;
2. **keyword**: `websearch_to_tsquery` on the generated `tsv` column;
3. **exact id**: Jira keys, VSS paths, `SVC-`/`PIPE-` ids and part numbers found in the question, matched with the trigram index, weighted 2.0 so a named ticket always surfaces.

Filtering in SQL rather than after ranking means nothing the user may not see ever leaves the database, and `k` results are still returned.

## Do it

```bash
scripts/run_local.sh start retrieval
curl -s localhost:8200/search -H 'content-type: application/json' \
  -H 'X-Tenant-Id: acme-motors' -H 'X-User-Id: alice' -H 'X-Release-Id: R25.2' -H 'X-Session-Id: s1' \
  -H 'X-Roles: engineering' -H 'X-Clearance: internal' -H 'X-Programs: audi-q6' \
  -d '{"query": "RECO-2 open bugs", "k": 5}' | python -m json.tool | head -40
```

## Files

4 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 5 --write`.

| File | What it is |
|---|---|
| `services/retrieval/requirements.txt` |  |
| `services/retrieval/app/__init__.py` |  |
| `services/retrieval/app/main.py` | retrieval (port 8200): hybrid search over vec.chunks with tenant, release and ACL filters applied in SQL (Stag |
| `tests/integration/test_s05_retrieval.py` | Step 5: hybrid retrieval with tenant, release and ACL filters in SQL. |

#### `services/retrieval/requirements.txt`

````text
uvicorn[standard]>=0.30
````

#### `services/retrieval/app/__init__.py`

````python

````

#### `services/retrieval/app/main.py`

````python
"""retrieval (port 8200): hybrid search over vec.chunks with tenant, release and ACL filters applied in SQL (Stage 3)."""
import datetime as dt
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI
from pydantic import BaseModel

from common.context import current_ctx
from common.db import close_pool, init_pool, tenant_conn
from common.llm import embed_batch, get_provider
from common.middleware import ContextMiddleware
from common.obs.tracer import Tracer
from common.settings import settings
from llmcore.acl import User
from llmcore.rag.retrieval import pg_search


@asynccontextmanager
async def lifespan(app):
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    app.state.provider = get_provider(app.state.redis)
    app.state.tracer = Tracer(app.state.redis, "retrieval")
    await init_pool(settings.database_url)
    yield
    await close_pool()
    await app.state.redis.aclose()

app = FastAPI(title="retrieval", lifespan=lifespan)
app.add_middleware(ContextMiddleware)


class SearchReq(BaseModel):
    query: str
    k: int = 12
    sources: list[str] | None = None
    since: dt.datetime | None = None


def user_from_ctx(ctx) -> User:
    return User(ctx.tnt_id, ctx.user_id, ctx.release_id, tuple(ctx.roles), ctx.clearance, tuple(ctx.programs))


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    from common.db import pool
    async with pool().acquire() as con:
        await con.fetchval("SELECT 1")
    await app.state.redis.ping()
    return {"ok": True}


@app.post("/search")
async def search(req: SearchReq):
    ctx = current_ctx.get()
    user = user_from_ctx(ctx)
    async with app.state.tracer.span("retrieval.search", kind="server", k=req.k, sources=req.sources) as sp:
        qvec = (await embed_batch([req.query], app.state.provider, app.state.redis))[0]
        async with tenant_conn(ctx) as con:
            hits = await pg_search(con, user, req.query, qvec, k=min(req.k, 50), sources=req.sources, since=req.since)
        sp.attrs["hits"] = len(hits)
    for h in hits:
        h["score"] = float(h["score"])
        if isinstance(h.get("meta"), str):
            import json
            h["meta"] = json.loads(h["meta"])
    return {"hits": hits}
````

#### `tests/integration/test_s05_retrieval.py`

````python
"""Step 5: hybrid retrieval with tenant, release and ACL filters in SQL."""
import time
import uuid
from pathlib import Path

import httpx

from conftest import ADMIN, CORPUS, SVC, ctx_headers


def search(q, **h):
    return httpx.post(SVC["retrieval"] + "/search", json=q, headers=ctx_headers(**h)).json()["hits"]


def test_context_headers_required():
    assert httpx.post(SVC["retrieval"] + "/search", json={"query": "x"}).status_code == 400


def test_results_respect_release_and_entitlements():
    hits = search({"query": "RECO-2 context-aware recommendations", "k": 30})
    assert hits
    for h in hits:
        assert h["release_id"] in ("R25.2", "_shared", "_web")
        assert h["classification"] in ("public", "internal")
        assert not h["programs"] or "audi-q6" in h["programs"]


def test_pricing_only_for_finance():
    q = {"query": "spec sheet part_number supplier_unit_price_eur bom_cost_eur", "k": 50, "sources": ["products"]}
    assert not any("supplier_unit_price_eur" in h["text"] for h in search(q))
    fin = search(q, user="fiona", roles="engineering,finance", clearance="confidential", programs="")
    assert any("supplier_unit_price_eur" in h["text"] for h in fin)


def test_tenants_are_isolated():
    hits = search({"query": "status initiative", "k": 30}, user="zoe", tnt="zenith-auto", release="Z1.1", programs="")
    assert hits and all(not h["doc_id"].startswith("ACME") for h in hits)


def test_exact_id_is_found():
    key = search({"query": "status initiative", "k": 30, "sources": ["jira"]})[0]["doc_id"]
    hits = search({"query": key, "k": 5})
    assert key in [h["doc_id"] for h in hits]                     # the ticket itself, not only pages citing it
    assert key in hits[0]["text"]                                 # the exact-id leg ranks mentions first


def test_added_content_becomes_searchable():
    token = "QUANTUMFLUX" + uuid.uuid4().hex[:6].upper()
    p = Path(CORPUS) / "acme-motors" / "R25.2" / "wiki" / f"zz-{token.lower()}.md"
    p.write_text(f"---\ndoc_id: WIKI-{token}\nsource: wiki\ntitle: {token} capacitor notes\nacl_roles: [engineering]\n"
                 f"classification: internal\nprograms: []\n---\n\n# {token}\n\nThe {token} module buffers OTA payloads.\n")
    assert httpx.post(SVC["ingestion"] + "/admin/ingest/file", json={"path": str(p)}, headers=ADMIN).status_code == 200
    for _ in range(30):
        if any(h["doc_id"] == f"WIKI-{token}" for h in search({"query": f"{token} module", "k": 5})):
            return
        time.sleep(0.5)
    raise AssertionError("new document never became searchable")
````

## Check

```bash
python build-guide/check.py 5
```

Expected: `pytest tests/integration/test_s05_retrieval.py: 6 passed`.

---

[← Step 4: Ingestion API and worker](04-ingestion.md) · [Step 6: Tools service: live Jira and fault injection →](06-live-tools.md)
