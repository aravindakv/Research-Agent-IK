"""Entitlements: who may see which evidence (doc section 1, controls 4, 5 and 10)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

LEVELS = ["public", "internal", "confidential", "restricted"]


@dataclass(frozen=True)
class User:
    tnt_id: str
    user_id: str
    release_id: str
    roles: tuple[str, ...] = ("engineering",)
    clearance: str = "internal"
    programs: tuple[str, ...] = ()


def allowed_levels(clearance: str) -> list[str]:
    return LEVELS[: LEVELS.index(clearance) + 1]


def can_see(doc: dict, user: User) -> bool:
    """Visible = shares a role AND classification <= clearance AND (no program tag OR shares a program).
    Missing ACL fields count as restricted (deny by default)."""
    roles = doc.get("acl_roles")
    cls = doc.get("classification")
    if roles is None or cls is None:
        return False
    progs = doc.get("programs") or []
    return (bool(set(roles) & (set(user.roles) | {"all"}))
            and cls in allowed_levels(user.clearance)
            and (not progs or bool(set(progs) & set(user.programs))))


def entitlement_key(user: User) -> str:
    raw = f"{sorted(user.roles)}|{user.clearance}|{sorted(user.programs)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]