"""Checks one step of the research-agent-ik build guide in your project folder.

    python build-guide/check.py 4              run step 4's checks (starts the services built so far)
    python build-guide/check.py 4 --files      only compare your files with the guide's
    python build-guide/check.py 4 --write      write step 4's files that are missing (keeps yours)
    python build-guide/check.py 4 --update     also overwrite files that differ (yours go to .before-guide/)
    python build-guide/check.py all            every step's checks, 1 to 14

Run it from the project folder (the one that will hold libs/, services/, ...), or pass --project DIR.
Needs Postgres 16 with pgvector and Redis 7 on localhost (step 1 explains), and LLM_PROVIDER=fake unless
a step says otherwise. Environment: CORPUS_ROOT (default ~/research-data), TEST_DSN, REDIS_URL.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

GUIDE = Path(__file__).resolve().parent
FILE_BLOCK = re.compile(r"^#### `([^`]+)`\n\n````[\w.+-]*\n(.*?)\n````$", re.M | re.S)
CORPUS = os.path.expanduser(os.environ.get("CORPUS_ROOT", "~/research-data"))
os.environ.setdefault("CORPUS_ROOT", CORPUS)
PY = sys.executable

# services each step's checks need running (scripts/run_local.sh names)
SERVICES = {
    4: ["ingestion", "ingestion-worker"],
    5: ["ingestion", "ingestion-worker", "retrieval"],
    6: ["ingestion", "ingestion-worker", "retrieval", "tools"],
    7: ["ingestion", "ingestion-worker", "retrieval", "tools", "websearch"],
    8: ["ingestion", "ingestion-worker", "retrieval", "tools", "websearch", "obs-writer"],
    9: ["ingestion", "ingestion-worker", "retrieval", "tools", "websearch", "obs-writer", "gateway", "orchestrator-stub"],
}
ALL = ["ingestion", "ingestion-worker", "retrieval", "tools", "websearch", "obs-writer", "gateway", "orchestrator"]
for n in (10, 11, 12, 13, 14):
    SERVICES[n] = ALL

TESTS = {
    1: ["tests/integration/test_s01_database.py"],
    2: ["libs/llmcore/tests", "tests/unit/test_common.py"],
    4: ["tests/unit/test_parsers.py", "tests/integration/test_s04_ingestion.py"],
    5: ["tests/integration/test_s05_retrieval.py"],
    6: ["tests/unit/test_jql.py", "tests/integration/test_s06_tools.py"],
    7: ["tests/integration/test_s07_websearch.py"],
    8: ["tests/integration/test_s08_obs_writer.py", "tests/integration/test_s07_websearch.py"],
    9: ["tests/integration/test_s09_gateway.py"],
    10: ["tests/integration/test_s09_gateway.py", "tests/integration/test_s10_research_flow.py"],
    11: ["tests/integration/test_s11_review_obs.py"],
    12: ["tests/integration/test_s12_frontend.py"],
    13: [["libs/llmcore/tests", "tests/unit"], ["tests/integration"]],   # two runs: each folder has a conftest
    14: ["tests/unit/test_claude_providers.py", "tests/contract", "tests/integration/test_s14_claude_plan.py"],
}


def say(ok: bool, text: str):
    print(("  ok    " if ok else "  FAIL  ") + text, flush=True)
    return ok


def step_files(n: int) -> dict[str, str]:
    doc = next(GUIDE.glob(f"{n:02d}-*.md"), None)
    if not doc:
        sys.exit(f"no guide file for step {n}")
    return {p: (body + "\n" if body else "") for p, body in FILE_BLOCK.findall(doc.read_text(encoding="utf-8"))}


def compare(project: Path, n: int, write: bool, update: bool) -> bool:
    ok = True
    for rel, text in step_files(n).items():
        p = project / rel
        if p.exists() and p.read_text(encoding="utf-8") == text:
            continue
        if not p.exists() and (write or update):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
            if rel.endswith(".sh"):
                p.chmod(0o755)
            say(True, f"wrote {rel}")
            continue
        if p.exists() and update:
            keep = project / ".before-guide" / rel
            keep.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, keep)
            p.write_text(text, encoding="utf-8")
            say(True, f"updated {rel} (yours kept in .before-guide/)")
            continue
        if not p.exists():
            ok = say(False, f"missing {rel}  (write it, or run with --write)")
        else:
            diff = list(difflib.unified_diff(p.read_text(encoding="utf-8").splitlines(), text.splitlines(), lineterm="", n=0))
            changed = sum(1 for d in diff if d[:1] in "+-" and not d.startswith(("+++", "---")))
            ok = say(False, f"differs {rel} ({changed} lines; --update replaces it)")
    if ok:
        say(True, f"all {len(step_files(n))} files of step {n} match the guide")
    return ok


def run(cmd, project: Path, timeout=600, env=None) -> tuple[int, str]:
    p = subprocess.run(cmd, cwd=project, capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, **(env or {})}, shell=isinstance(cmd, str))
    return p.returncode, p.stdout + p.stderr


def pytest(project: Path, paths: list[str], env=None) -> bool:
    paths = [x for x in paths if (project / x).exists()]
    code, out = run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", *paths], project, env=env)
    last = [l for l in out.strip().splitlines() if l.strip()][-1:] or ["no output"]
    ok = code == 0 or (code == 5 and "no tests ran" in out)
    say(ok, f"pytest {' '.join(paths)}: {last[0]}")
    if not ok:
        print("\n".join("        " + l for l in out.strip().splitlines()[-40:]))
    return ok


def services(project: Path, names: list[str]) -> bool:
    run(["bash", "scripts/run_local.sh", "stop"], project)
    code, out = run(["bash", "scripts/run_local.sh", "start", *names], project, timeout=180)
    return say(code == 0, f"started {', '.join(names)}" + ("" if code == 0 else f"\n{out}"))


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def post(url, body, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def ingest_corpus() -> bool:
    """Queue the corpus and wait until the worker has drained the stream."""
    admin = {"X-Admin-Token": os.environ.get("ADMIN_TOKEN", "dev-admin")}
    before = get("http://127.0.0.1:8400/admin/ingest/status", admin)
    q = post("http://127.0.0.1:8400/admin/ingest/scan", {}, admin)["queued"]
    t0 = time.time()
    while time.time() - t0 < 900:
        s = get("http://127.0.0.1:8400/admin/ingest/status", admin)
        handled = s["done"] + s["failed"] - before["done"] - before["failed"]
        if handled >= q:
            failed = s["failed"] - before["failed"]
            return say(failed == 0, f"ingested the corpus ({q} files, {failed} failed; unchanged files are skipped)")
        time.sleep(2)
    return say(False, "ingestion did not finish within 15 minutes; see .run/ingestion-worker.log")


def prerequisites() -> bool:
    import socket
    ok = True
    for name, port in (("Postgres", 5432), ("Redis", 6379)):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
        except OSError:
            ok = say(False, f"{name} is not running on localhost:{port} (step 1)")
    return ok


def check(project: Path, n: int) -> bool:
    print(f"\nStep {n}", flush=True)
    ok = compare(project, n, False, False)
    if n == 0:
        return ok
    if n >= 1 and not prerequisites():
        return False
    if n == 2:
        code, out = run([PY, "libs/llmcore/examples/demo.py"], project)
        ok &= say(code == 0, "libs/llmcore/examples/demo.py runs" + ("" if code == 0 else "\n" + out[-800:]))
        code, out = run([PY, "-c", "import common.db, common.llm, llmcore.pipeline"], project)
        ok &= say(code == 0, "common and llmcore are installed (pip install -e libs/llmcore -e libs/common)")
    if n == 3:
        tmp = project / ".run" / "corpus-check"
        shutil.rmtree(tmp, ignore_errors=True)
        code, out = run([PY, "datagen/generate.py", "--out", str(tmp), "--seed", "1", "--jira", "30", "--wiki", "6",
                         "--meetings", "6", "--products", "4", "--roadmaps", "6", "--reports", "6", "--signals", "12",
                         "--services", "3", "--pipelines", "6"], project)
        files = list(tmp.rglob("*.*")) if code == 0 else []
        ok &= say(code == 0 and len(files) > 100, f"datagen writes a corpus ({len(files)} files in a small test run)")
        kinds = {p.parts[-2] for p in files}
        ok &= say({"jira", "wiki", "meetings", "products", "signals", "sdv-services", "pipelines"} <= kinds,
                  "every source type is generated")
        ok &= say(any(Path(CORPUS).glob("*/*/jira/*.json")), f"your corpus exists in {CORPUS} (make data-small)")
        shutil.rmtree(tmp, ignore_errors=True)
    if n in SERVICES:
        ok &= services(project, SERVICES[n])
        if ok and n in (4, 13):
            ok &= ingest_corpus()
    env = None
    if n == 14:
        env = {"CLAUDE_BIN": os.environ.get("CLAUDE_BIN") or shutil.which("claude") or ""}
    groups = TESTS.get(n, [])
    for paths in (groups if groups and isinstance(groups[0], list) else [groups]):
        if paths:
            ok &= pytest(project, paths, env)
    if n == 13:
        code, out = run("docker compose config -q", project)
        print("  ok    docker compose config is valid" if code == 0 else
              "  skip  docker compose config could not run here (no Docker?); run `make up` on your machine")
    print(("Step %d passed." % n) if ok else ("Step %d has failures (above)." % n), flush=True)
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step")
    ap.add_argument("--project", default=".")
    ap.add_argument("--files", action="store_true", help="only compare files")
    ap.add_argument("--write", action="store_true", help="write missing files of the step")
    ap.add_argument("--update", action="store_true", help="write missing files and overwrite differing ones")
    a = ap.parse_args()
    project = Path(a.project).resolve()
    steps = list(range(1, 15)) if a.step == "all" else [int(a.step)]
    ok = True
    for n in steps:
        if a.write or a.update:
            print(f"\nStep {n}: files")
            compare(project, n, a.write or a.update, a.update)
            continue
        ok &= compare(project, n, False, False) if a.files else check(project, n)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
