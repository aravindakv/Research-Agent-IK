
"""Step 4: ingestion API + worker. A new file becomes chunks; an unchanged file is skipped."""
import time
import uuid
from pathlib import Path

import httpx
from conftest import ADMIN, CORPUS, SVC


def wait_for(db, sql, args, tries=40):
    for _ in range(tries):
        row = db.execute(sql, args).fetchone()
        if row and row[0]:
            return row
        time.sleep(0.5)
    return None


def test_admin_token_required():
    assert httpx.post(SVC["ingestion"] + "/admin/ingest/scan", json={}).status_code == 401


def test_new_file_is_ingested_with_its_acl(db):
    token = "INGESTTEST" + uuid.uuid4().hex[:6].upper()
    p = Path(CORPUS) / "acme-motors" / "R25.2" / "wiki" / f"zz-{token.lower()}.md"
    p.write_text(f"---\ndoc_id: WIKI-{token}\ntitle: {token} notes\nacl_roles: [engineering]\nclassification: confidential\n"
                 f"programs: [bmw-nx]\n---\n\n# {token}\n\nThe {token} module buffers OTA payloads.\n")
    assert httpx.post(SVC["ingestion"] + "/admin/ingest/file", json={"path": str(p)}, headers=ADMIN).status_code == 200
    row = wait_for(db, "SELECT count(*), max(classification), max(programs::text) FROM vec.chunks WHERE doc_id=%s",
                   (f"WIKI-{token}",))
    assert row and row[1] == "confidential" and "bmw-nx" in row[2]
    sha = db.execute("SELECT ingested_at FROM vec.documents WHERE doc_id=%s", (f"WIKI-{token}",)).fetchone()[0]
    httpx.post(SVC["ingestion"] + "/admin/ingest/file", json={"path": str(p)}, headers=ADMIN)   # unchanged: skipped
    time.sleep(2)
    assert db.execute("SELECT ingested_at FROM vec.documents WHERE doc_id=%s", (f"WIKI-{token}",)).fetchone()[0] == sha


def test_status_counts():
    s = httpx.get(SVC["ingestion"] + "/admin/ingest/status", headers=ADMIN).json()
    assert s["done"] >= 1 and "length" in s