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