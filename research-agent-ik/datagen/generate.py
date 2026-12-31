"""Generate the synthetic automotive + SDV corpus (Stage 2).

    python datagen/generate.py --out ~/research-data --seed 42 \
      --jira 4000 --wiki 400 --meetings 600 --products 120 --roadmaps 24 --reports 300 \
      --signals 800 --services 150 --pipelines 500 --fetch-wikipedia

Counts are totals per tenant, split across that tenant's releases. --append --batch N adds new files
(new ids, never overwriting) to test incremental ingestion.
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import renderers as R  # noqa: E402
from world import DOMAINS, TENANTS, seed  # noqa: E402


def split(total: int, parts: int) -> list[int]:
    base = [total // parts] * parts
    for i in range(total % parts):
        base[i] += 1
    return base


def write(root: Path, rel_path: str, content: str):
    p = root / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)


def existing_max(root: Path, tnt: str) -> int:
    nums = [int(p.stem.split("-")[1]) for p in root.glob(f"{tnt}/*/jira/*.json") if p.stem.split("-")[1].isdigit()]
    return max(nums or [0])


def generate(a) -> dict:
    out = Path(a.out).expanduser()
    counts = {}
    for tnt, releases in TENANTS.items():
        seed(a.seed + (a.batch if a.append else 0) * 1000 + sum(map(ord, tnt)))
        offset = existing_max(out, tnt) if a.append else 0
        n_jira = split(a.jira, len(releases))
        jira_counter = offset
        all_keys: dict[str, list[str]] = {}
        for rel, nj in zip(releases, n_jira):
            root = out / tnt / rel
            keys = []
            for _ in range(nj):
                jira_counter += 1
                path, body = R.jira_issue(tnt, rel, jira_counter)
                write(root, path, body)
                keys.append(f"{tnt[:4].upper()}-{jira_counter}")
            all_keys[rel] = keys or [f"{tnt[:4].upper()}-1"]
        tag = f"b{a.batch}-" if a.append else ""
        for rel, nw, nm, np_, nr, ns, nv, npl in zip(
                releases, split(a.wiki, len(releases)), split(a.meetings, len(releases)), split(a.products, len(releases)),
                split(a.reports, len(releases)), split(a.signals, len(releases)), split(a.services, len(releases)),
                split(a.pipelines, len(releases))):
            root, keys = out / tnt / rel, all_keys[rel]
            for i in range(nw):
                p, b = R.wiki_page(tnt, rel, f"{tag}{i}", keys); write(root, p, b)
            for i in range(nm):
                p, b = R.meeting(tnt, rel, f"{tag}{rel}-{i}", keys); write(root, p, b)
            for i in range(np_):
                p, b = R.product(tnt, rel, i + (1000 * a.batch if a.append else 0)); write(root, p, b)
            for i in range(nr):
                p, b = R.report(tnt, rel, f"{tag}{rel}-{i}", keys); write(root, p, b)
            sigs = []
            for i in range(ns):
                p, b = R.signal(tnt, rel, i); write(root, p, b)
                sigs.append(json.loads(b)["vss_path"])
            for i in range(nv):
                p, b = R.service(tnt, rel, f"{tag}{i}", sigs or ["Vehicle.Speed"], keys); write(root, p, b)
            for i in range(npl):
                p, b = R.pipeline(tnt, rel, f"{tag}{rel}-{i}", keys); write(root, p, b)
        quarters = ["2025Q1", "2025Q2", "2025Q3", "2025Q4", "2026Q1", "2026Q2"]
        domains = list(DOMAINS)
        for j in range(a.roadmaps if not a.append else 0):
            rel = releases[j % len(releases)]
            p, b = R.roadmap(tnt, rel, domains[j % len(domains)], quarters[(j // len(domains)) % len(quarters)])
            write(out / tnt / rel, p, b)
        counts[tnt] = sum(1 for _ in (out / tnt).rglob("*") if _.is_file())
    if a.fetch_wikipedia and not a.append:
        from fetch_wiki import fetch
        for tnt in TENANTS:
            counts[f"{tnt}:wikipedia"] = fetch(out / tnt / "_shared" / "wiki-public")
    manifest = {"seed": a.seed, "created_at": dt.datetime.now(dt.timezone.utc).isoformat(), "counts": counts,
                "args": vars(a)}
    (out / "_manifest.json").write_text(json.dumps(manifest, indent=1, default=str))
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="~/research-data")
    ap.add_argument("--seed", type=int, default=42)
    for k, v in {"jira": 4000, "wiki": 400, "meetings": 600, "products": 120, "roadmaps": 24, "reports": 300,
                 "signals": 800, "services": 150, "pipelines": 500}.items():
        ap.add_argument(f"--{k}", type=int, default=v)
    ap.add_argument("--fetch-wikipedia", action="store_true")
    ap.add_argument("--append", action="store_true")
    ap.add_argument("--batch", type=int, default=1)
    a = ap.parse_args(argv)
    print(json.dumps(generate(a), indent=1))


if __name__ == "__main__":
    main()