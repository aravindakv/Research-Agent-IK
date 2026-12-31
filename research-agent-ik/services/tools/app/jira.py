"""Mock Jira with a small JQL subset (Stage 4). Reads the generated jira/*.json files of the tenant.

Supported: field = value, field != value, field in (a, b), text ~ "words", AND / OR (AND binds tighter),
ORDER BY updated DESC|ASC. Fields: key, status, priority, component, initiative, assignee, type, release.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

FIELDS = {"key", "status", "priority", "component", "initiative", "assignee", "type", "release", "release_id"}
COND = re.compile(r'\s*(\w+)\s*(!=|=|~|\bin\b|\bnot in\b)\s*(\([^)]*\)|"[^"]*"|\S+)', re.I)


class JQLError(ValueError):
    pass


def _val(v: str):
    v = v.strip()
    if v.startswith("("):
        return [x.strip().strip('"') for x in v[1:-1].split(",") if x.strip()]
    return v.strip('"')


def _cond(field: str, op: str, value, issue: dict) -> bool:
    field = field.lower()
    if field == "text":
        blob = f"{issue.get('title', '')} {issue.get('description', '')}".lower()
        return all(w in blob for w in str(value).lower().split())
    if field not in FIELDS:
        raise JQLError(f"unknown field {field}")
    actual = str(issue.get("release_id" if field.startswith("release") else field, "")).lower()
    op = op.lower()
    if op == "=":
        return actual == str(value).lower()
    if op == "!=":
        return actual != str(value).lower()
    if op == "in":
        return actual in [x.lower() for x in value]
    if op == "not in":
        return actual not in [x.lower() for x in value]
    if op == "~":
        return str(value).lower() in actual
    raise JQLError(f"unsupported operator {op}")


def compile_jql(jql: str):
    order = None
    m = re.search(r"\border by\s+(\w+)(?:\s+(asc|desc))?\s*$", jql, re.I)
    if m:
        order = (m.group(1).lower(), (m.group(2) or "asc").lower())
        jql = jql[:m.start()]
    ors = []
    for part in re.split(r"\s+OR\s+", jql.strip(), flags=re.I) if jql.strip() else []:
        ands = []
        for c in re.split(r"\s+AND\s+", part, flags=re.I):
            mm = COND.fullmatch(c.strip()) or COND.match(c.strip())
            if not mm:
                raise JQLError(f"cannot parse: {c}")
            ands.append((mm.group(1), mm.group(2), _val(mm.group(3))))
        ors.append(ands)

    def pred(issue):
        return not ors or any(all(_cond(f, o, v, issue) for f, o, v in ands) for ands in ors)
    return pred, order


class JiraStore:
    """Caches the tenant's issues in memory; reloads at most every 30 s so new generated files show up."""

    def __init__(self, root: Path):
        self.root, self.cache = root, {}

    def issues(self, tnt: str) -> list[dict]:
        hit = self.cache.get(tnt)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        items = [json.loads(p.read_text()) for p in sorted((self.root / tnt).glob("*/jira/*.json"))]
        self.cache[tnt] = (time.time(), items)
        return items

    def search(self, tnt: str, jql: str, release: str | None = None, limit: int = 50) -> tuple[int, list[dict]]:
        pred, order = compile_jql(jql)
        out = [i for i in self.issues(tnt) if pred(i) and (release is None or "release" in jql.lower()
                                                           or i.get("release_id") == release)]
        if order:
            key = "updated_at" if order[0] in ("updated", "updated_at") else order[0]
            out.sort(key=lambda i: str(i.get(key, "")), reverse=order[1] == "desc")
        return len(out), out[:limit]

    def get(self, tnt: str, key: str) -> dict | None:
        return next((i for i in self.issues(tnt) if i["key"] == key), None)