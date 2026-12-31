# Step 3: Synthetic automotive and SDV corpus

**Goal:** a large, realistic, cross-referenced corpus on your laptop, with access rights on every record.

**Check:** `python build-guide/check.py 3`: a small test run writes every source type, and your corpus exists.

## How it works

`world.py` holds the shared world: domains and features (Infotainment, ADAS, Connectivity, EV, Platform and SDV Platform: zonal E/E, central compute, VSS, SOME/IP and DDS, feature-on-demand, digital twin, CI/CD and OTA, Kuksa, Velocitas, SOAFEE, UNECE R155/R156), nine initiatives such as `RECO-2` and `SDV-ZONAL`, two tenants with their releases. Renderers write one record each, and they reference each other: wiki pages and meetings cite Jira keys, SDV services list VSS signals, pipelines link tickets. That is what makes multi-source questions answerable.

Every record carries an ACL profile (`acl.py`): roles, classification (public, internal, confidential, restricted) and programs. Reports sometimes contain safety findings and products carry supplier prices; ingestion (step 4) splits those into restricted or finance-only chunks.

Layout: `<corpus>/<tenant>/<release>/<source>/<file>`, and `<tenant>/_shared/wiki-public/` for Wikipedia background (optional, needs internet). `--append --batch N` adds new files with new ids, to test incremental ingestion later.

## Do it

```bash
pip install -r datagen/requirements.txt
python datagen/generate.py --out ~/research-data --seed 42 --jira 300 --wiki 30 --meetings 45 --products 12 \
  --roadmaps 12 --reports 30 --signals 40 --services 12 --pipelines 30
```

That small corpus (about 1,000 files) ingests in a minute and is what the checks expect. The full size (`python datagen/generate.py --out ~/research-data --seed 42 --fetch-wikipedia`, about 14,000 files) is for when everything works.

## Files

6 files. Write them, or let the checker write the missing ones: `python build-guide/check.py 3 --write`.

| File | What it is |
|---|---|
| `datagen/acl.py` | ACL profiles stamped on every generated record (Stage 2 section 6, feeds the output ACL). |
| `datagen/fetch_wiki.py` | Public automotive background from Wikipedia (Stage 2 section 4). Needs internet access. |
| `datagen/generate.py` | Generate the synthetic automotive + SDV corpus (Stage 2). |
| `datagen/renderers.py` | One renderer per source type (Stage 2 section 3 and 5). Each returns (relative_path, content). |
| `datagen/world.py` | Shared world model: domains, features, initiatives, tenants, SDV signals (Stage 2). |
| `datagen/requirements.txt` | faker>=25 |

#### `datagen/acl.py`

````python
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
````

#### `datagen/fetch_wiki.py`

````python
"""Public automotive background from Wikipedia (Stage 2 section 4). Needs internet access."""
import re
from pathlib import Path

import httpx

TOPICS = ["Android Automotive", "AUTOSAR", "CAN bus", "Over-the-air update", "Advanced driver-assistance system",
          "Vehicle-to-everything", "Battery management system", "ISO 26262", "In-car entertainment",
          "Recommender system", "Driver monitoring system", "Telematics", "Unified Diagnostic Services",
          "Personalization", "Software-defined vehicle", "SOME/IP", "Data Distribution Service", "Hypervisor",
          "Digital twin", "Continuous delivery"]


def fetch(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    with httpx.Client(headers={"User-Agent": "research-agent-ik-datagen/1.0"}, timeout=20) as http:
        for t in TOPICS:
            try:
                r = http.get("https://en.wikipedia.org/w/api.php", params={
                    "action": "query", "prop": "extracts", "explaintext": 1, "format": "json", "redirects": 1, "titles": t})
                page = next(iter(r.json()["query"]["pages"].values()))
            except Exception as e:                     # network blocked or API change: skip, never fail generation
                print(f"  skip {t}: {e}")
                continue
            if "missing" in page or not page.get("extract"):
                continue
            slug = re.sub(r"\W+", "-", t.lower()).strip("-")
            text = page["extract"].replace("\n== ", "\n## ").replace(" ==\n", "\n")
            (out / f"{slug}.md").write_text(
                f"---\ndoc_id: wp-{slug}\nsource: wiki-public\ntitle: {t}\nacl_roles: [all]\n"
                f"classification: public\nprograms: []\n---\n\n# {t}\n\n{text}")
            n += 1
    return n
````

#### `datagen/generate.py`

````python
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
````

#### `datagen/renderers.py`

````python
"""One renderer per source type (Stage 2 section 3 and 5). Each returns (relative_path, content)."""
import json
import random
import re

from acl import acl, engineering_acl
from world import APPS, DOMAINS, INITIATIVES, VSS_BASE, ZONES, date_between, fake, front_matter, \
    pick_domain_feature_initiative


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


def jira_issue(tnt, rel, n):
    dom, feat, ini = pick_domain_feature_initiative()
    created = date_between()
    key = f"{tnt[:4].upper()}-{n}"
    d = {"doc_id": key, "source": "jira", "key": key, "type": random.choice(["Story", "Bug", "Epic", "Task", "Spike"]),
         "title": f"[{feat}] {fake.bs().capitalize()}",
         "description": f"As part of {ini[1]} ({ini[0]}), {fake.paragraph(nb_sentences=6)}",
         "status": random.choice(["Open", "In Progress", "In Review", "Done", "Blocked"]),
         "priority": random.choice(["P0", "P1", "P2", "P3"]), "component": dom, "feature": feat,
         "initiative": ini[0], "release_id": rel, "assignee": fake.name(), "reporter": fake.name(),
         "created_at": created.isoformat(), "updated_at": date_between(created).isoformat(),
         "comments": [{"author": fake.name(), "body": fake.sentence(14)} for _ in range(random.randint(0, 6))],
         "related_ids": [], **engineering_acl()}
    return f"jira/{key}.json", json.dumps(d, indent=1)


def wiki_page(tnt, rel, n, jira_keys):
    dom, feat, ini = pick_domain_feature_initiative()
    refs = random.sample(jira_keys, min(len(jira_keys), random.randint(2, 5)))
    title = f"{feat} design notes {n}"
    fm = {"doc_id": f"WIKI-{slug(feat)}-{n}", "source": "wiki", "title": title, "author": fake.name(),
          "created_at": date_between().isoformat(), "updated_at": date_between().isoformat(),
          "tags": [dom, ini[0]], "related_ids": refs, **engineering_acl()}
    body = (f"# {title}\n\n{feat} belongs to {dom} and supports {ini[1]} ({ini[0]}).\n\n"
            f"## Overview\n{fake.paragraph(nb_sentences=8)}\n\n"
            f"## Architecture\n{fake.paragraph(nb_sentences=10)} Related tickets: {', '.join(refs)}.\n\n"
            f"## Interfaces\n{fake.paragraph(nb_sentences=6)}\n\n## Known limitations\n{fake.paragraph(nb_sentences=5)}\n")
    return f"wiki/{slug(feat)}-{n}.md", front_matter(fm) + body


def meeting(tnt, rel, n, jira_keys):
    dom, feat, ini = pick_domain_feature_initiative()
    when = date_between()
    people = [fake.first_name() for _ in range(random.randint(3, 6))]
    refs = random.sample(jira_keys, min(len(jira_keys), 3))
    title = f"{dom} sync {when:%Y-%m-%d} #{n}"
    fm = {"doc_id": f"MEET-{n}", "source": "meetings", "title": title, "author": people[0],
          "created_at": when.isoformat(), "updated_at": when.isoformat(), "tags": [dom, ini[0]],
          "related_ids": refs, **engineering_acl()}
    turns = "\n".join(f"**{random.choice(people)}:** {fake.sentence(16)}" for _ in range(random.randint(10, 24)))
    body = (f"# {title}\n\nAttendees: {', '.join(people)}\n\n## Agenda\n- {ini[1]} ({ini[0]}) progress\n- {feat}\n\n"
            f"## Discussion\n{turns}\n\n## Decisions\n- For {ini[0]}, {fake.sentence(12)}\n"
            f"- {feat}: {fake.sentence(10)}\n\n## Action items\n"
            + "\n".join(f"- {k}: {fake.name()} to follow up by {date_between(when):%Y-%m-%d}" for k in refs) + "\n")
    return f"meetings/{when:%Y%m%d}-{n}.md", front_matter(fm) + body


def product(tnt, rel, n):
    ecu = f"HU-{500 + n}" if n % 2 else f"ECU-{300 + n}"
    d = {"doc_id": f"PROD-{ecu}", "source": "products", "title": f"{ecu} spec sheet", "ecu": ecu,
         "part_number": f"{random.randint(100, 999)}.{random.randint(100, 999)}.{random.randint(100, 999)}",
         "soc": random.choice(["Snapdragon SA8295P", "Exynos Auto V920", "TI TDA4VM", "NXP S32G3"]),
         "os": random.choice(["AAOS 13", "AAOS 14", "QNX 7.1", "AUTOSAR Adaptive R22-11"]),
         "markets": random.sample(["EU", "US", "CN", "IN", "JP"], 3),
         "feature_flags": random.sample([f for fs in DOMAINS.values() for f in fs], 4),
         "oem_programs": random.sample(["audi-q6", "bmw-nx", "porsche-taycan", "vw-id7"], 2),
         "supplier_unit_price_eur": round(random.uniform(150, 900), 2),
         "bom_cost_eur": round(random.uniform(180, 1100), 2),
         "updated_at": date_between().isoformat(), **engineering_acl()}
    return f"products/{ecu}.json", json.dumps(d, indent=1)


def roadmap(tnt, rel, dom, quarter):
    inis = [i for i in INITIATIVES if i[2] == dom] or INITIATIVES[:2]
    fm = {"doc_id": f"ROAD-{slug(dom)}-{quarter}", "source": "roadmaps", "title": f"{dom} roadmap {quarter}",
          "author": fake.name(), "created_at": date_between().isoformat(), "updated_at": date_between().isoformat(),
          "tags": [dom], **engineering_acl()}
    body = f"# {dom} roadmap {quarter} ({rel})\n\n" + "\n".join(
        f"## {i[0]} {i[1]}\nOwner: {fake.name()}. Status: {random.choice(['On track', 'At risk', 'Planned', 'Done'])}.\n"
        f"Milestones: {fake.sentence(10)} Dependencies: {random.choice(DOMAINS[dom])}.\n" for i in inis)
    return f"roadmaps/{slug(dom)}-{quarter}.md", front_matter(fm) + body


def report(tnt, rel, n, jira_keys):
    dom, feat, ini = pick_domain_feature_initiative()
    week = date_between()
    fm = {"doc_id": f"REP-{n}", "source": "reports", "title": f"{dom} weekly status {week:%Y-W%W}",
          "author": fake.name(), "created_at": week.isoformat(), "updated_at": week.isoformat(),
          "tags": [dom, ini[0]], "related_ids": random.sample(jira_keys, min(2, len(jira_keys))), **acl()}
    body = (f"# {fm['title']}\n\nRAG status: {random.choice(['Green', 'Amber', 'Red'])} for {ini[1]} ({ini[0]}).\n\n"
            f"## KPIs\n- Velocity {random.randint(20, 60)} points\n- Open P0 bugs {random.randint(0, 5)}\n\n"
            f"## Risks\n- {fake.sentence(12)}\n\n## Blockers\n- {', '.join(fm['related_ids'])}: {fake.sentence(8)}\n")
    if random.random() < 0.05:
        body += f"\n## Safety findings\n- ISO 26262 review: {fake.sentence(14)}\n"
    return f"reports/{week:%Y%W}-{n}.md", front_matter(fm) + body


def signal(tnt, rel, i):
    path, dtype, unit = VSS_BASE[i] if i < len(VSS_BASE) else random.choice(VSS_BASE)
    if i >= len(VSS_BASE):
        path = f"Vehicle.Private.{tnt.split('-')[0].capitalize()}.{fake.word().capitalize()}{i}"
    d = {"doc_id": f"VSS-{i}", "source": "signals", "title": path, "vss_path": path, "datatype": dtype, "unit": unit,
         "provider": random.choice(ZONES), "consumers": random.sample(APPS, random.randint(1, 4)),
         "update_rate_ms": random.choice([10, 50, 100, 1000]), "asil": random.choice(["QM", "A", "B", "C"]),
         "personal_data": "Location" in path or "Driver" in path, "release_introduced": rel,
         "updated_at": date_between().isoformat(), **engineering_acl()}
    return f"signals/VSS-{i}.json", json.dumps(d, indent=1)


def service(tnt, rel, i, signals, jira_keys):
    ini = random.choice([x for x in INITIATIVES if x[2] == "SDV Platform"])
    d = {"doc_id": f"SVC-{i}", "source": "sdv-services", "title": f"{random.choice(APPS)}-svc-{i}",
         "interface": random.choice(["SOME/IP", "gRPC", "DDS"]),
         "version": f"{random.randint(1, 4)}.{random.randint(0, 9)}.{random.randint(0, 20)}",
         "deployment": {"target": random.choice(ZONES),
                        "runtime": random.choice(["container", "hypervisor-partition", "AUTOSAR-adaptive"])},
         "signals": random.sample(signals, min(3, len(signals))), "initiative": ini[0],
         "related_ids": random.sample(jira_keys, min(2, len(jira_keys))),
         "updated_at": date_between().isoformat(), **engineering_acl()}
    return f"sdv-services/SVC-{i}.json", json.dumps(d, indent=1)


def pipeline(tnt, rel, i, jira_keys):
    stages = {s: random.choices(["pass", "fail"], [9, 1])[0] for s in ["build", "unit", "sil-virtual-ecu", "hil", "r155-scan"]}
    waves = [{"wave": w, "fleet_pct": p, "success_rate": round(random.uniform(0.9, 1.0), 3)}
             for w, p in enumerate([1, 10, 50, 100])]
    rolled_back = random.random() < 0.08
    d = {"doc_id": f"PIPE-{i}", "source": "pipelines", "title": f"Build {rel}-{i} ({random.choice(['EU', 'US', 'CN'])} variant)",
         "commit": fake.sha1()[:10], "stages": stages, "ota_waves": waves if all(v == "pass" for v in stages.values()) else [],
         "rolled_back": rolled_back, "rollback_reason": fake.sentence(10) if rolled_back else None,
         "initiative": random.choice(["SDV-CICD", "SDV-FOD", "OTA-NEXT"]),
         "related_ids": random.sample(jira_keys, min(2, len(jira_keys))),
         "updated_at": date_between().isoformat(), **engineering_acl()}
    return f"pipelines/PIPE-{i}.json", json.dumps(d, indent=1)
````

#### `datagen/world.py`

````python
"""Shared world model: domains, features, initiatives, tenants, SDV signals (Stage 2)."""
import datetime as dt
import random

from faker import Faker

fake = Faker()

DOMAINS = {
    "Infotainment": ["Voice assistant", "Media personalization", "Content recommendation engine",
                     "Driver profile sync", "App store (AAOS)", "Navigation POI ranking"],
    "ADAS": ["Lane keep assist", "Adaptive cruise control", "Driver monitoring camera", "Park assist"],
    "Connectivity": ["OTA updates", "Telematics control unit", "V2X messaging", "Remote climate"],
    "Powertrain/EV": ["Battery management", "Charging scheduler", "Range prediction ML", "Thermal management"],
    "Platform": ["AUTOSAR adaptive stack", "CAN gateway", "Cybersecurity ISO 21434", "Diagnostics UDS"],
    "SDV Platform": ["Zonal E/E architecture", "Central vehicle computer (HPC)", "Vehicle OS and hypervisor",
                     "COVESA VSS signal model", "SOME/IP and DDS service mesh", "Feature-on-demand (FoD)",
                     "Digital twin and virtual ECU", "Vehicle CI/CD and OTA pipeline", "Eclipse Kuksa databroker",
                     "Eclipse Velocitas vehicle apps", "SOAFEE containerized workloads",
                     "UNECE R155/R156 compliance (CSMS/SUMS)"],
}
INITIATIVES = [   # seeded so the assignment's example query has answers
    ("PERSO-1", "In-car personalization 2.0", "Infotainment"),
    ("RECO-2", "Context-aware recommendations", "Infotainment"),
    ("EV-RANGE", "ML range estimation", "Powertrain/EV"),
    ("OTA-NEXT", "Delta OTA with A/B partitions", "Connectivity"),
    ("DMS-L2", "Driver monitoring for L2+", "ADAS"),
    ("SDV-ZONAL", "Zonal architecture migration", "SDV Platform"),
    ("SDV-FOD", "Feature-on-demand store", "SDV Platform"),
    ("SDV-TWIN", "Virtual ECU and digital-twin test pipeline", "SDV Platform"),
    ("SDV-CICD", "Commit-to-car CI/CD with staged OTA", "SDV Platform"),
]
TENANTS = {"acme-motors": ["R24.3", "R25.1", "R25.2"], "zenith-auto": ["Z1.0", "Z1.1"]}
ZONES = ["Zone-FL", "Zone-FR", "Zone-RL", "Zone-RR", "HPC-Central"]
VSS_BASE = [
    ("Vehicle.Speed", "float", "km/h"), ("Vehicle.Powertrain.TractionBattery.StateOfCharge.Current", "float", "percent"),
    ("Vehicle.Powertrain.Range", "uint32", "m"), ("Vehicle.Cabin.Seat.Row1.DriverSide.Position", "uint16", "mm"),
    ("Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature", "float", "celsius"), ("Vehicle.ADAS.ABS.IsEngaged", "boolean", None),
    ("Vehicle.Body.Lights.Beam.Low.IsOn", "boolean", None), ("Vehicle.CurrentLocation.Latitude", "double", "degrees"),
    ("Vehicle.Driver.AttentiveProbability", "float", "percent"), ("Vehicle.Cabin.Infotainment.Media.Played.Source", "string", None)]
APPS = ["seat-comfort-app", "eco-route-app", "driver-profile-sync", "media-recommender", "range-assist",
        "remote-climate", "fod-store-client", "dms-alert"]

START = dt.datetime(2024, 11, 1)      # fixed window keeps output deterministic for a given seed
END = dt.datetime(2026, 11, 1)


def seed(n: int):
    random.seed(n)
    Faker.seed(n)


def date_between(start=START, end=END) -> dt.datetime:
    return fake.date_time_between(start_date=start, end_date=end)


def pick_domain_feature_initiative():
    ini = random.choice(INITIATIVES)
    dom = ini[2] if random.random() < 0.6 else random.choice(list(DOMAINS))
    return dom, random.choice(DOMAINS[dom]), ini if ini[2] == dom else random.choice(
        [i for i in INITIATIVES if i[2] == dom] or INITIATIVES)


def front_matter(d: dict) -> str:
    import yaml
    return "---\n" + yaml.safe_dump(d, sort_keys=False, default_flow_style=None) + "---\n\n"
````

#### `datagen/requirements.txt`

````text
faker>=25
pyyaml>=6
httpx>=0.27
````

## Check

```bash
python build-guide/check.py 3
```

```text
  ok    datagen writes a corpus (164 files in a small test run)
  ok    every source type is generated
  ok    your corpus exists in /home/you/research-data (make data-small)
Step 3 passed.
```

Look at a few records: `ls ~/research-data/acme-motors/R25.2/` and `grep -l RECO-2 -r ~/research-data/acme-motors | head`.

---

[← Step 2: Shared libraries: llmcore and common](02-shared-libraries.md) · [Step 4: Ingestion API and worker →](04-ingestion.md)
