"""ACL profiles stamped on every generated record (Stage 2 section 6, feeds the output ACL)."""
import random

ACL_PROFILES = [  # weight, acl_roles, classification, programs
    (55, ["engineering"], "internal", []),
    (12, ["engineering"], "internal", ["audi-q6"]),
    (10, ["engineering"], "confidential", ["bmw-nx"]),
    (8, ["program-mgmt", "finance"], "confidential", []),     # budgets, supplier pricing
    (5, ["legal", "safety"], "restricted", []),               # homologation, ISO 26262 findings
    (10, ["all"], "public", []),
]


def acl() -> dict:
    p = random.choices(ACL_PROFILES, weights=[x[0] for x in ACL_PROFILES])[0]
    return {"acl_roles": list(p[1]), "classification": p[2], "programs": list(p[3])}


def engineering_acl() -> dict:
    """Most engineering content stays readable by engineers; used for documents that tests rely on."""
    p = random.choices(ACL_PROFILES[:3] + ACL_PROFILES[5:], weights=[55, 12, 10, 10])[0]
    return {"acl_roles": list(p[1]), "classification": p[2], "programs": list(p[3])}