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