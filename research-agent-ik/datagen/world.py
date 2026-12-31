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