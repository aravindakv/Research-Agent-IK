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