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