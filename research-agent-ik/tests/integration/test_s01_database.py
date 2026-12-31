"""Step 1: schemas, seed data, per-service roles and row-level security. Needs only Postgres and Redis."""
import psycopg
import pytest
from conftest import DSN


def as_role(role):
    return psycopg.connect(DSN.replace("ra:ra@", f"{role}:{role}@"), autocommit=True)


def test_seed_data(db):
    assert {r[0] for r in db.execute("SELECT tnt_id FROM core.tenants")} == {"acme-motors", "zenith-auto"}
    assert db.execute("SELECT count(*) FROM core.releases").fetchone()[0] == 5
    assert db.execute("SELECT count(*) FROM core.users").fetchone()[0] == 8
    assert db.execute("SELECT count(*) FROM core.web_sources WHERE policy='allow'").fetchone()[0] >= 10


def test_no_tenant_set_means_no_rows():
    with as_role("ra_gateway") as con:
        assert con.execute("SELECT count(*) FROM core.users").fetchone()[0] == 0


def test_tenant_isolation():
    with as_role("ra_gateway") as con:
        con.execute("SELECT set_config('app.tnt_id', 'zenith-auto', false)")
        assert {u for (u,) in con.execute("SELECT user_id FROM core.users")} == {"zoe", "zack"}


def test_least_privilege():
    with as_role("ra_retrieval") as con:
        con.execute("SELECT set_config('app.tnt_id', 'acme-motors', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("INSERT INTO vec.documents (tnt_id, doc_id, release_id) VALUES ('acme-motors','x','R25.2')")
    with as_role("ra_analyst") as con:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("SELECT query FROM core.queries")             # analysts never see question text


def test_websearch_role_may_only_write_public_web_chunks():
    with as_role("ra_websearch") as con:
        con.execute("SELECT set_config('app.tnt_id', 'acme-motors', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("INSERT INTO vec.documents (tnt_id, doc_id, release_id, source, classification) "
                        "VALUES ('acme-motors','w1','R25.2','wiki','internal')")