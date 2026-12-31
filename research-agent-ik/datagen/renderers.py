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