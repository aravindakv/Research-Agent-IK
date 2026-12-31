"""Step 9: gateway: JWT, refresh rotation, sessions, id propagation, rate limiting, orchestrator breaker.
Works with the orchestrator stub (step 9) and with the real orchestrator (step 10 on)."""
import time

import httpx

from conftest import GATEWAY


def test_login_and_bad_credentials():
    assert httpx.post(GATEWAY + "/v1/auth/login", json={"tnt_id": "acme-motors", "user_id": "alice",
                                                        "password": "nope"}).status_code == 401
    assert httpx.get(GATEWAY + "/v1/releases", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_refresh_rotation(client):
    c = client("alice")
    rt = c.login["refresh_token"]
    r1 = httpx.post(GATEWAY + "/v1/auth/refresh", json={"refresh_token": rt})
    assert r1.status_code == 200 and r1.json()["access_token"]
    assert httpx.post(GATEWAY + "/v1/auth/refresh", json={"refresh_token": rt}).status_code == 401   # reuse rejected


def test_session_requires_known_release(client):
    c = client("alice")
    assert c.post("/v1/sessions", {"release_id": "Z1.0"}).status_code == 404    # other tenant's release


def test_rate_limit_per_user(client, r):
    c = client("bob")
    codes = []
    for _ in range(12):
        codes.append(c.ask("What is the status of OTA-NEXT delta updates?")[0])
    assert 429 in codes and codes[0] == 200


def test_orchestrator_breaker_open_gives_friendly_503(client, r):
    c = client("alice")
    r.set("cb:gateway:orchestrator:open", time.time())
    code, out = c.ask("What is the status of RECO-2?")
    assert code == 503 and "temporarily unavailable" in out["answer_md"]


def test_ids_reach_the_orchestrator(client):
    code, out = client("alice").ask("What is the status of RECO-2?")
    assert code == 200 and out["query_id"] and out["session_id"]
    if "echo_headers" in out:                                  # the stub echoes what it received
        h = out["echo_headers"]
        assert h["x-tenant-id"] == "acme-motors" and h["x-user-id"] == "alice" and h["x-release-id"]
        assert h["x-query-id"] == out["query_id"] and h["x-session-id"] == out["session_id"]