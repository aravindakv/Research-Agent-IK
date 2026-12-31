# Step 12: Streamlit frontend

**Goal:** the chat window (requirement 1), a review queue for reviewers and an observability page for admins.

**Check:** `python build-guide/check.py 12`: the chat signs in and answers; the review and observability pages render for the right roles. It uses Streamlit's AppTest, so no browser is needed.

## How it works

- `api.py`: a thin client for the gateway; a friendly 503 is shown as an answer, not an error.
- `app.py`: sign-in, release picker (a new session per release), source health line, chat with citations, confidence and thumbs up/down; answers waiting for review get a "Check review status" button.
- `pages/1_Reviews.py`: approve, approve with edits, or reject.
- `pages/2_Observability.py`: daily summary, tool health, alerts, runs, and one run's spans, LLM calls, tool calls, evaluations, guardrails and checkpoints.

## Do it

```bash
pip install -r services/frontend/requirements.txt
cd services/frontend && streamlit run app/app.py         # http://localhost:8501, sign in as alice / pass
```

Ask *"What is the status of RECO-2 and its open bugs?"*, then sign in as rita to see the review queue and as adam for observability.

## Files

6 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 12 --write`.

| File | What it is |
|---|---|
| `services/frontend/requirements.txt` | streamlit>=1.38 |
| `services/frontend/app/api.py` | Thin client for the gateway, used by every Streamlit page. |
| `services/frontend/app/app.py` | research-agent-ik chat (Streamlit, port 8501). Run: streamlit run app/app.py |
| `services/frontend/app/pages/1_Reviews.py` | Human-in-the-loop review queue (reviewer role). |
| `services/frontend/app/pages/2_Observability.py` | Observability (admin role): runs, a run's trace, LLM and tool calls, evaluations, guardrails, checkpoints. |
| `tests/integration/test_s12_frontend.py` | Step 12: the Streamlit pages render and talk to the gateway (streamlit's AppTest, no browser). |

#### `services/frontend/requirements.txt`

````text
streamlit>=1.38
httpx>=0.27
pandas>=2
````

#### `services/frontend/app/api.py`

````python
"""Thin client for the gateway, used by every Streamlit page."""
import os

import httpx

GATEWAY = os.getenv("GATEWAY_URL", "http://localhost:8000")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message
        super().__init__(message)


def _call(method: str, path: str, token: str | None = None, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        r = httpx.request(method, GATEWAY + path, headers=headers, timeout=200, **kw)
    except httpx.HTTPError:
        raise ApiError(0, "Can't reach the research service. Is the gateway running?")
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 503 and "answer_md" in body:      # friendly failure from the gateway
        return body
    if r.status_code >= 400:
        raise ApiError(r.status_code, body.get("detail") or f"HTTP {r.status_code}")
    return body


def login(tnt, user, password):
    return _call("POST", "/v1/auth/login", json={"tnt_id": tnt, "user_id": user, "password": password})


def new_session(token, release):
    return _call("POST", "/v1/sessions", token, json={"release_id": release})


def ask(token, session_id, query):
    return _call("POST", "/v1/query", token, json={"session_id": session_id, "query": query})


def get_query(token, query_id):
    return _call("GET", f"/v1/queries/{query_id}", token)


def feedback(token, query_id, rating, reason=None):
    return _call("POST", "/v1/feedback", token, json={"query_id": query_id, "rating": rating, "reason": reason})


def health(token):
    return _call("GET", "/v1/health", token)


def reviews(token):
    return _call("GET", "/v1/reviews", token)


def decide(token, review_id, decision, edited_md=None):
    return _call("POST", f"/v1/reviews/{review_id}/decision", token, json={"decision": decision, "edited_md": edited_md})


def runs(token, status=None):
    return _call("GET", "/v1/admin/obs/runs", token, params={"status": status} if status else None)


def run_detail(token, run_id):
    return _call("GET", f"/v1/admin/obs/runs/{run_id}", token)


def summary(token):
    return _call("GET", "/v1/admin/obs/summary", token)
````

#### `services/frontend/app/app.py`

````python
"""research-agent-ik chat (Streamlit, port 8501). Run: streamlit run app/app.py"""
import streamlit as st

import api

st.set_page_config(page_title="research-agent-ik", page_icon="🔎", layout="wide")
TENANTS = ["acme-motors", "zenith-auto"]


def sidebar():
    with st.sidebar:
        st.title("research-agent-ik")
        if "token" not in st.session_state:
            with st.form("login"):
                tnt = st.selectbox("Tenant", TENANTS)
                user = st.text_input("User", "alice")
                pw = st.text_input("Password", "pass", type="password")
                if st.form_submit_button("Sign in"):
                    try:
                        r = api.login(tnt, user, pw)
                        st.session_state.update(token=r["access_token"], user=r["user_id"], roles=r["roles"],
                                                releases=r["releases"], tnt=tnt, messages=[])
                        st.rerun()
                    except api.ApiError as e:
                        st.error(e.message)
            st.caption("Seed users: alice, bob, rita (reviewer), adam (admin), fiona (finance), sam (safety); zoe, zack. Password: pass")
            st.stop()
        st.write(f"**{st.session_state.user}** · {st.session_state.tnt}")
        st.caption("Roles: " + ", ".join(st.session_state.roles))
        rel = st.selectbox("Release", st.session_state.releases, key="release")
        if st.session_state.get("session_release") != rel:
            s = api.new_session(st.session_state.token, rel)
            st.session_state.update(session_id=s["session_id"], session_release=rel, messages=[])
        if st.button("New conversation"):
            s = api.new_session(st.session_state.token, rel)
            st.session_state.update(session_id=s["session_id"], messages=[])
        try:
            h = api.health(st.session_state.token)["sources"]
            st.caption("Sources: " + " · ".join(f"{k}: {'✅' if v == 'closed' else '⚠️ ' + v}" for k, v in h.items()))
        except api.ApiError:
            pass
        if st.button("Sign out"):
            st.session_state.clear()
            st.rerun()


def show_answer(m):
    st.markdown(m["answer_md"])
    meta = []
    if m.get("confidence"):
        meta.append(f"Confidence: **{m['confidence']}**")
    if m.get("source") in ("cache", "memory"):
        meta.append(f"served from {m['source']}")
    if m.get("status") not in (None, "answered"):
        meta.append(f"status: {m['status']}")
    if meta:
        st.caption(" · ".join(meta))
    if m.get("citations"):
        with st.expander(f"Sources ({len(m['citations'])})"):
            for c in m["citations"]:
                link = f" — [{c['url']}]({c['url']})" if c.get("url") else ""
                st.markdown(f"**[{c['marker']}]** `{c['source']}` {c.get('title') or c['doc_id']} "
                            f"({c.get('release_id')}){link}")
                if c.get("snippet"):
                    st.caption(c["snippet"])


sidebar()
st.header(f"Research · {st.session_state.release}")
for i, m in enumerate(st.session_state.messages):
    with st.chat_message(m["role"]):
        if m["role"] == "user":
            st.markdown(m["content"])
            continue
        show_answer(m)
        if m.get("query_id") and m.get("status") == "awaiting_review":
            if st.button("Check review status", key=f"chk{i}"):
                q = api.get_query(st.session_state.token, m["query_id"])
                if q["status"] != "awaiting_review":
                    m.update(answer_md=q["answer_md"], status=q["status"], citations=q["citations"],
                             confidence=q.get("confidence"))
                    st.rerun()
        elif m.get("query_id") and m.get("status") == "answered":
            c1, c2, _ = st.columns([1, 1, 10])
            if c1.button("👍", key=f"up{i}"):
                api.feedback(st.session_state.token, m["query_id"], 1)
                st.toast("Thanks for the feedback")
            if c2.button("👎", key=f"down{i}"):
                api.feedback(st.session_state.token, m["query_id"], -1, "not helpful")
                st.toast("Thanks — this answer won't be reused")

if q := st.chat_input("Ask about programs, releases, tickets, meetings, SDV signals…"):
    st.session_state.messages.append({"role": "user", "content": q})
    with st.chat_message("user"):
        st.markdown(q)
    with st.chat_message("assistant"):
        with st.spinner("Planning, searching and checking sources…"):
            try:
                out = api.ask(st.session_state.token, st.session_state.session_id, q)
            except api.ApiError as e:
                out = {"answer_md": e.message, "status": "failed", "citations": []}
        show_answer(out)
    st.session_state.messages.append({"role": "assistant", **out})
    st.rerun()
````

#### `services/frontend/app/pages/1_Reviews.py`

````python
"""Human-in-the-loop review queue (reviewer role)."""
import streamlit as st

import api

st.set_page_config(page_title="Reviews · research-agent-ik", layout="wide")
if "token" not in st.session_state:
    st.info("Sign in on the main page first.")
    st.stop()
if "reviewer" not in st.session_state.roles:
    st.warning("You need the reviewer role to see this page.")
    st.stop()

st.header("Answers waiting for review")
items = api.reviews(st.session_state.token)["reviews"]
if not items:
    st.success("Nothing waiting. 🎉")
for r in items:
    with st.container(border=True):
        st.markdown(f"**{r['query']}**")
        st.caption(f"asked by {r['user_id']} · release {r['release_id']} · reason: {r['reason']} · "
                   f"highest classification cited: {r['max_classification']}")
        edited = st.text_area("Draft", r["draft_md"], height=220, key=f"d{r['review_id']}")
        c1, c2, c3 = st.columns(3)
        if c1.button("Approve", key=f"a{r['review_id']}"):
            api.decide(st.session_state.token, r["review_id"], "approve")
            st.rerun()
        if c2.button("Approve with edits", key=f"e{r['review_id']}"):
            api.decide(st.session_state.token, r["review_id"], "edit", edited)
            st.rerun()
        if c3.button("Reject", key=f"r{r['review_id']}"):
            api.decide(st.session_state.token, r["review_id"], "reject")
            st.rerun()
````

#### `services/frontend/app/pages/2_Observability.py`

````python
"""Observability (admin role): runs, a run's trace, LLM and tool calls, evaluations, guardrails, checkpoints."""
import pandas as pd
import streamlit as st

import api

st.set_page_config(page_title="Observability · research-agent-ik", layout="wide")
if "token" not in st.session_state:
    st.info("Sign in on the main page first.")
    st.stop()
if "admin" not in st.session_state.roles:
    st.warning("You need the admin role to see this page.")
    st.stop()

tok = st.session_state.token
s = api.summary(tok)
st.header("Tenant overview")
if s["daily"]:
    st.dataframe(pd.DataFrame(s["daily"]), width="stretch", hide_index=True)
if s["alerts"]:
    st.error(f"{len(s['alerts'])} open alerts")
    st.dataframe(pd.DataFrame(s["alerts"]), hide_index=True)
if s["tools"]:
    st.subheader("Tool health (hourly)")
    st.dataframe(pd.DataFrame(s["tools"]), width="stretch", hide_index=True)

st.header("Runs")
status = st.selectbox("Status", ["", "answered", "refused", "failed", "awaiting_review", "running"])
runs = api.runs(tok, status or None)["runs"]
if not runs:
    st.info("No runs yet.")
    st.stop()
df = pd.DataFrame(runs)
st.dataframe(df[[c for c in ("started_at", "status", "release_id", "latency_ms", "cost_usd", "iterations", "tool_errors",
                             "judge_overall", "memory_hit", "run_id") if c in df]], width="stretch", hide_index=True)
rid = st.selectbox("Open run", df["run_id"])
d = api.run_detail(tok, rid)
st.json(d["run"], expanded=False)
for name in ("spans", "llm_calls", "tool_calls", "evaluations", "guardrails", "checkpoints"):
    st.subheader(name.replace("_", " ").title())
    if d[name]:
        st.dataframe(pd.DataFrame(d[name]), width="stretch", hide_index=True)
    else:
        st.caption("none")
````

#### `tests/integration/test_s12_frontend.py`

````python
"""Step 12: the Streamlit pages render and talk to the gateway (streamlit's AppTest, no browser)."""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "services" / "frontend" / "app"
pytestmark = pytest.mark.skipif(importlib.util.find_spec("streamlit") is None, reason="pip install streamlit")


@pytest.fixture(autouse=True)
def on_path(monkeypatch):
    monkeypatch.syspath_prepend(str(APP))
    monkeypatch.setenv("GATEWAY_URL", os.getenv("GATEWAY", "http://127.0.0.1:8000"))
    sys.modules.pop("api", None)


def test_login_and_ask():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(APP / "app.py"), default_timeout=60)
    at.run()
    for b in at.sidebar.get("form_submit_button"):
        b.click()                                  # the form is pre-filled with alice / pass
    at.run()
    assert not at.exception and at.header[0].value.startswith("Research")
    at.chat_input[0].set_value("What is the status of RECO-2 and open bugs?").run()
    assert not at.exception and len(at.chat_message) == 2


@pytest.mark.parametrize("user,page,header", [("rita", "1_Reviews.py", "Answers waiting for review"),
                                              ("adam", "2_Observability.py", "Tenant overview")])
def test_role_pages(user, page, header):
    import api
    from streamlit.testing.v1 import AppTest
    r = api.login("acme-motors", user, "pass")
    at = AppTest.from_file(str(APP / "pages" / page), default_timeout=60)
    at.session_state["token"], at.session_state["roles"] = r["access_token"], r["roles"]
    at.run()
    assert not at.exception and at.header[0].value == header
````

## Check

```bash
python build-guide/check.py 12
```

Expected: `pytest tests/integration/test_s12_frontend.py: 3 passed`.

---

[← Step 11: Human review, feedback loop and observability API](11-review-feedback-observability.md) · [Step 13: Docker images, Compose, Makefile and the whole suite →](13-docker-compose.md)
