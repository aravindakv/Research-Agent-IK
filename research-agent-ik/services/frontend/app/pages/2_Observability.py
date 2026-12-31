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