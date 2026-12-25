"""Write one complete data set: source files, ground truth and a manifest."""

import csv
import hashlib
import json
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from pathlib import Path

from generator.assets import build_assets
from generator.events import build_alarms, build_work_orders
from generator.profiles import PROFILES
from generator.signals import UNITS, build_sensors, plan_incidents, sensor_day_rows
from generator.tags import build_labeled_tags

START = datetime(2026, 11, 1, tzinfo=UTC)
READING_COLUMNS = "tag,ts,value,unit,recorded_at\n"


@cache
def stamp(minute: int, seconds: int = 0) -> str:
    return (START + timedelta(minutes=minute, seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_day(profile_name: str, seed: int, folder: Path, day: int) -> int:
    """Write one day of readings and return the number of rows."""
    profile = PROFILES[profile_name]
    tags = build_labeled_tags(profile, seed, build_assets(profile, seed))
    sensors = build_sensors(profile, seed, tags)
    defects, lookalikes = plan_incidents(profile, seed, sensors)
    by_sensor = {}
    for incident in defects + lookalikes:
        by_sensor.setdefault(incident.sensor, []).append(incident)

    count = 0
    path = folder / f"{(START + timedelta(days=day)).date()}.csv"
    with path.open("w") as file:
        file.write(READING_COLUMNS)
        for index, sensor in enumerate(sensors):
            rows = sensor_day_rows(seed, index, sensor, day, by_sensor.get(index, []), stamp)
            file.writelines(rows)
            count += len(rows)
    stamp.cache_clear()
    return count


def digest_folder(folder: Path) -> str:
    """One checksum over every file name and its contents."""
    total = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != "manifest.json"):
        total.update(str(path.relative_to(folder)).encode())
        with path.open("rb") as file:
            total.update(hashlib.file_digest(file, "sha256").digest())
    return total.hexdigest()


def generate(profile_name: str, seed: int, data_root: Path, truth_root: Path, workers=1) -> dict:
    profile = PROFILES[profile_name]
    data = data_root / f"{profile_name}-{seed}"
    truth = truth_root / f"{profile_name}-{seed}"
    for folder in (data, truth):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
    (data / "readings").mkdir()

    assets = build_assets(profile, seed)
    tags = build_labeled_tags(profile, seed, assets)
    sensors = build_sensors(profile, seed, tags)
    defects, lookalikes = plan_incidents(profile, seed, sensors)

    # --- What the source systems expose ---
    write_csv(
        data / "functional_locations.csv",
        [
            {
                "FUNC_LOC": a.asset_id,
                "SUPERIOR": a.parent_id,
                "CATEGORY": a.level.upper(),
                "OBJECT_TYPE": a.type_code,
                "PLANT_SECTION": a.area,
                "DESCRIPTION": a.description,
            }
            for a in assets
        ],
    )
    write_csv(data / "work_orders.csv", build_work_orders(profile, seed, tags, START))
    with (data / "alarms.jsonl").open("w") as file:
        for alarm in build_alarms(profile, seed, tags, START):
            file.write(json.dumps(alarm) + "\n")

    historian_tags = [t for t in tags if t.system == "historian"]
    write_csv(
        data / "historian_tags.csv",
        [
            {
                "tag": s.tag,
                "description": f"{t.type_code} measurement",
                "unit": UNITS[s.kind][1 if s.uses_other_unit else 0],
                "area": t.area_hint,
            }
            for s, t in zip(sensors, historian_tags, strict=True)
        ],
    )
    write_one = partial(write_day, profile_name, seed, data / "readings")
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            row_counts = list(pool.map(write_one, range(profile.days)))
    else:
        row_counts = [write_one(day) for day in range(profile.days)]

    # --- What only the evaluation may know ---
    write_csv(
        truth / "tag_pairs.csv",
        [
            {
                "source_system": t.system,
                "source_tag": t.tag,
                "true_asset": t.true_asset,
                "style": t.style,
                "ambiguous": int(t.ambiguous),
            }
            for t in tags
        ],
    )
    incident_rows = [
        {
            "incident_id": f"D{number:05d}",
            "defect": i.kind,
            "source_system": "historian",
            "source_tag": sensors[i.sensor].tag,
            "start_ts": stamp(i.start),
            "end_ts": stamp(i.end),  # first minute after the incident
            "steady_sensor": int(sensors[i.sensor].steady),
        }
        for number, i in enumerate(defects, start=1)
    ]
    incident_rows += [
        {
            "incident_id": f"O{number:05d}",
            "defect": "orphan_tag",
            "source_system": t.system,
            "source_tag": t.tag,
            "start_ts": "",
            "end_ts": "",
            "steady_sensor": 0,
        }
        for number, t in enumerate((t for t in tags if not t.true_asset), start=1)
    ]
    write_csv(truth / "incidents.csv", incident_rows)
    write_csv(
        truth / "lookalikes.csv",
        [
            {
                "kind": i.kind,
                "source_tag": sensors[i.sensor].tag,
                "start_ts": stamp(i.start),
                "end_ts": stamp(i.end),
            }
            for i in lookalikes
        ]
        + [
            {"kind": "steady_sensor", "source_tag": s.tag, "start_ts": "", "end_ts": ""}
            for s in sensors
            if s.steady
        ],
    )

    manifest = {
        "profile": profile_name,
        "seed": seed,
        "start": stamp(0),
        "end": stamp(profile.days * 1440),
        "assets": len(assets),
        "sensors": len(sensors),
        "nominal_readings": profile.nominal_readings,
        "actual_readings": sum(row_counts),
        "alarms": profile.alarms,
        "work_orders": profile.work_orders,
        "sha256": digest_folder(data),
    }
    (data / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    stamp.cache_clear()
    return manifest
