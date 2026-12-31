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