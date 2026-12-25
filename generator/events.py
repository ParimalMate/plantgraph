"""Alarms and work orders. Each one mentions a tag in its system's own spelling."""

import random
from datetime import timedelta

ALARM_TEXT = {
    "PT": "Pressure",
    "TT": "Temperature",
    "FT": "Flow",
    "LT": "Level",
    "VT": "Vibration",
}
WORK_TEXT = {
    "PT": ["Calibrate pressure transmitter", "Replace pressure transmitter"],
    "TT": ["Calibrate temperature transmitter", "Check temperature element"],
    "FT": ["Calibrate flow transmitter", "Clean flow element"],
    "LT": ["Calibrate level transmitter", "Check level reading"],
    "VT": ["Check vibration sensor mounting", "Replace vibration sensor"],
    "PA": ["Replace pump seal", "Lubricate pump bearings"],
    "KA": ["Inspect compressor", "Replace compressor filter"],
    "HA": ["Clean heat exchanger", "Test heat exchanger for leaks"],
    "VA": ["Inspect vessel", "Test vessel relief valve"],
}


def _spread(rng, references, count: int) -> list:
    """Use every reference at least once, and some of them much more often."""
    weights = [rng.paretovariate(1.5) for _ in references]
    picks = list(references) + rng.choices(references, weights, k=count - len(references))
    rng.shuffle(picks)
    return picks


def build_alarms(profile, seed: int, labeled_tags, start) -> list[dict]:
    rng = random.Random(f"{seed}:alarms")
    references = [t for t in labeled_tags if t.system == "alarms"]
    seconds = sorted(rng.randrange(profile.days * 86_400) for _ in range(profile.alarms))
    alarms = []
    for number, (second, ref) in enumerate(
        zip(seconds, _spread(rng, references, profile.alarms), strict=True), start=1
    ):
        alarms.append(
            {
                "event_id": f"ALM-{number:06d}",
                "ts": (start + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tag": ref.tag,
                "area": ref.area_hint,
                "severity": rng.choices(["LOW", "MEDIUM", "HIGH", "CRITICAL"], [5, 3, 2, 1])[0],
                "message": f"{ALARM_TEXT[ref.type_code]} {rng.choice(['high', 'low'])}",
            }
        )
    return alarms


def build_work_orders(profile, seed: int, labeled_tags, start) -> list[dict]:
    rng = random.Random(f"{seed}:work_orders")
    references = [t for t in labeled_tags if t.system == "work_orders"]
    orders = []
    for number, ref in enumerate(_spread(rng, references, profile.work_orders), start=1):
        created = start + timedelta(minutes=rng.randrange(profile.days * 1440))
        status = rng.choice(["OPEN", "IN_PROGRESS", "CLOSED", "CLOSED"])
        finished = created + timedelta(hours=rng.randint(2, 200)) if status == "CLOSED" else None
        orders.append(
            {
                "ORDER_ID": f"{4_000_000 + number}",
                "ORDER_TYPE": rng.choice(["PM01", "PM02", "PM03"]),
                "FUNC_LOC_REF": ref.tag,
                "PLANT_SECTION": ref.area_hint,
                "DESCRIPTION": rng.choice(WORK_TEXT[ref.type_code]),
                "PRIORITY": rng.randint(1, 4),
                "STATUS": status,
                "CREATED_ON": created.strftime("%Y-%m-%d %H:%M:%S"),
                "FINISHED_ON": finished.strftime("%Y-%m-%d %H:%M:%S") if finished else "",
            }
        )
    return orders
