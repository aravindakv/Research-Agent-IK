"""Entitlement checks shared by retrieval (filter) and the orchestrator (pre-generation filter, output ACL)."""
import hashlib

LEVELS = ["public", "internal", "confidential", "restricted"]


def allowed_levels(clearance: str) -> list[str]:
    return LEVELS[: LEVELS.index(clearance if clearance in LEVELS else "public") + 1]


def can_see(doc: dict, ctx) -> bool:
    """Shares a role AND classification <= clearance AND (no program tag OR shares a program).
    Missing ACL fields count as restricted (deny by default)."""
    roles, cls = doc.get("acl_roles"), doc.get("classification")
    if roles is None or cls is None:
        return False
    progs = doc.get("programs") or []
    return (bool(set(roles) & (set(ctx.roles) | {"all"}))
            and cls in allowed_levels(ctx.clearance)
            and (not progs or bool(set(progs) & set(ctx.programs))))


def entitlement_key(ctx) -> str:
    raw = f"{sorted(ctx.roles)}|{ctx.clearance}|{sorted(ctx.programs)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]