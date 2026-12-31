"""Step 7: web search for automotive topics only, with the egress guard and the domain lists."""
import time

import httpx

from conftest import SVC, ctx_headers


def test_off_topic_is_never_searched():
    off = httpx.post(SVC["websearch"] + "/search", json={"query": "best biryani in town"}, headers=ctx_headers()).json()
    assert off["skipped"] == "off_topic" and off["hits"] == []


def test_egress_guard_allowlist_and_injection(db):
    res = httpx.post(SVC["websearch"] + "/search", headers=ctx_headers(),
                     json={"query": "latest COVESA VSS standard for RECO-2 at acme"}).json()
    assert "RECO-2" not in res["query_sent"] and "acme" not in res["query_sent"].lower()
    assert res["hits"] and all(x["source"] == "web" and x["classification"] == "public" for x in res["hits"])
    urls = {x["meta"]["url"] for x in res["hits"]}
    assert not any("blocked-spam" in u or "example-automotive" in u for u in urls)      # denylist, injection
    n = db.execute("SELECT count(*) FROM vec.chunks WHERE source='web' AND release_id='_web'").fetchone()[0]
    assert n >= len(res["hits"])                                                        # stored for reuse


def test_web_fetches_are_logged_when_obs_writer_runs(db):
    httpx.post(SVC["websearch"] + "/search", headers=ctx_headers(), json={"query": "SOAFEE latest standard"})
    for _ in range(20):
        rows = db.execute("SELECT status FROM obs.web_fetches").fetchall()
        if rows:
            break
        time.sleep(0.5)
    else:
        import pytest
        pytest.skip("obs-writer not running yet (step 8)")
    assert {"ok"} <= {s for (s,) in rows}