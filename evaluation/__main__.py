"""Run the whole pipeline on fresh data, score it, and write the results.

    python -m evaluation --profile full --seed 2027

Works in its own database (plantgraph_eval), so other data is not touched.
This is the only place where pipeline output and ground truth meet.
"""

import argparse
import json
import logging
import os
import platform
import time
import xml.etree.ElementTree as ElementTree
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from evaluation.benchmark import run_benchmark
from evaluation.detection import (
    is_detected,
    read_marks,
    read_orphans,
    score_detection,
    score_false_alarms,
)
from evaluation.matching import read_links, score_matching
from evaluation.replay import fingerprint
from evaluation.report import summary_rows, write_report
from evaluation.truth import read_truth
from generator.build import generate
from plantgraph.build import build_model
from plantgraph.config import database_url, load_config, mqtt_host, mqtt_port
from plantgraph.db import connect, create_schema, start_run
from plantgraph.extract_alarms import AlarmReceiver, forget_waiting_alarms
from plantgraph.extract_files import load_csv, load_reading_files
from sources.alarm_publisher import publish

DATABASE = "plantgraph_eval"
MASTER_FILES = ("functional_locations", "work_orders", "historian_tags")
LOADS = 3


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure PlantGraph")
    parser.add_argument("--profile", default="full", choices=["small", "full"])
    parser.add_argument("--seed", type=int, default=2027)
    parser.add_argument("--out", type=Path, default=Path("results"))
    parser.add_argument("--tests", type=Path, help="JUnit XML report of the test run")
    parser.add_argument("--benchmark-only", action="store_true", help="reuse the last run")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="  %(message)s")

    if args.benchmark_only:
        with connect(eval_url()) as conn:
            print_benchmark(run_benchmark(conn))
        return

    print(f"1. Generating data: {args.profile}, seed {args.seed}")
    manifest = generate(
        args.profile, args.seed, Path("data"), Path("ground_truth"), workers=os.cpu_count() or 1
    )
    name = f"{args.profile}-{args.seed}"
    data, truth = Path("data") / name, read_truth(Path("ground_truth") / name)

    url = create_empty_database()
    config = load_config()
    config["mqtt"]["client_id"] += "-evaluation"

    print("2. Sending the alarms through MQTT")
    alarm_counts = load_alarms(url, config, data)

    fingerprints = []
    for number in range(1, LOADS + 1):
        print(f"3. Loading the batch, {number} of {LOADS}")
        seconds, run_id = load_batch(url, config, data)
        if number == 1:
            load = read_load_times(url, run_id, seconds, config)
            print("4. Comparing with the ground truth")
            scores = score(url, truth, manifest)
        with start_run(url, "fingerprint") as run:
            fingerprints.append(fingerprint(run))

    with connect(url) as conn:
        benchmark = None
        if args.profile == "full":
            print("5. Benchmarking the table designs")
            benchmark = run_benchmark(conn)
        results = {
            "created_at": f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
            "environment": read_environment(conn),
            "data": manifest,
            "alarms_over_mqtt": alarm_counts,
            **scores,
            "bulk_load": load,
            "replay": compare(fingerprints),
            "benchmark": benchmark,
            "tests": read_test_report(args.tests),
        }
    write_report(results, args.out)
    print()
    for metric, target, measured, met in summary_rows(results):
        print(f"{metric:<40} {target:>12}   {measured}   {met.strip('*')}")
    print(f"\nWritten: {args.out}/results.json and {args.out}/RESULTS.md")


def eval_url() -> str:
    return database_url().rsplit("/", 1)[0] + f"/{DATABASE}"


def create_empty_database() -> str:
    with connect(database_url()) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {DATABASE}")
    with connect(eval_url()) as conn:
        create_schema(conn)
    return eval_url()


def load_alarms(url: str, config: dict, data: Path) -> dict:
    def receive(idle_seconds):
        with start_run(url, "alarms") as run:
            receiver = AlarmReceiver(run, config["mqtt"], mqtt_host(), mqtt_port())
            return receiver.receive(idle_seconds)

    forget_waiting_alarms(config["mqtt"], mqtt_host(), mqtt_port())
    receive(idle_seconds=1)  # makes the broker remember us
    lines = (data / "alarms.jsonl").read_text().splitlines()
    sent = publish(mqtt_host(), mqtt_port(), lines, repeat_every=100)
    return {"different_alarms": len(lines), "messages_sent": sent, **receive(idle_seconds=3)}


def load_batch(url: str, config: dict, data: Path) -> tuple[float, int]:
    """The same steps as `plantgraph files --readings` and `plantgraph build`."""
    began = time.perf_counter()
    with start_run(url, "evaluation load") as run:
        for source in MASTER_FILES:
            load_csv(run, data / f"{source}.csv", source, config["files"][source])
        load_reading_files(
            run, data / "readings", config["files"]["readings"], config["database"]["workers"]
        )
        build_model(run, config)
        return time.perf_counter() - began, run.run_id


def read_load_times(url: str, run_id: int, total: float, config: dict) -> dict:
    with connect(url) as conn:
        steps = {
            row["step"]: row
            for row in conn.execute("SELECT * FROM ops.run_steps WHERE run_id = %s", (run_id,))
        }
    copy, insert = steps["copy readings to raw"], steps["load datapoints"]
    return {
        "readings": copy["rows_new"],
        "datapoints": insert["rows_new"],
        "copy_seconds": copy["seconds"],
        "insert_seconds": insert["seconds"],
        "copy_plus_insert_seconds": copy["seconds"] + insert["seconds"],
        "other_seconds": total - copy["seconds"] - insert["seconds"],
        "total_seconds": total,
        "workers": config["database"]["workers"],
    }


def score(url: str, truth: dict, manifest: dict) -> dict:
    with connect(url) as conn:
        marks, orphans = read_marks(conn), read_orphans(conn)
        links, reviews = read_links(conn)
        tags = [r["source_tag"] for r in conn.execute("SELECT source_tag FROM model.timeseries")]
    first = datetime.fromisoformat(manifest["start"]).date()
    last = datetime.fromisoformat(manifest["end"]).date()
    days: list[date] = [first + timedelta(days=n) for n in range((last - first).days)]

    incidents, pairs = truth["incidents"], truth["tag_pairs"]
    matching = score_matching(pairs, links, reviews)
    ambiguous = sum(pair["ambiguous"] == "1" for pair in pairs)
    matching["ambiguous_pairs"] = ambiguous
    matching["highest_possible_recall"] = 1 - ambiguous / matching["pairs_with_asset"]

    detection = score_detection(incidents, marks, orphans)
    missed = [i for i in incidents if not is_detected(i, marks, orphans)]
    detection["missed_stuck_on_steady_sensors"] = sum(
        i["defect"] == "stuck" and i["steady_sensor"] == "1" for i in missed
    )
    detection["missed_orphans_in_review"] = sum(
        i["defect"] == "orphan_tag" and (i["source_system"], i["source_tag"]) in reviews
        for i in missed
    )
    return {
        "matching": matching,
        "detection": detection,
        "false_alarms": score_false_alarms(incidents, marks, tags, days),
    }


def compare(fingerprints: list[dict]) -> dict:
    first = fingerprints[0]
    tables = {
        name: {**first[name], "identical": all(f[name] == first[name] for f in fingerprints)}
        for name in first
    }
    return {
        "loads": len(fingerprints),
        "identical": all(t["identical"] for t in tables.values()),
        "tables": tables,
    }


def read_environment(conn) -> dict:
    names = ("shared_buffers", "work_mem", "max_wal_size", "synchronous_commit", "fsync", "jit")
    memory = next(
        int(line.split()[1])
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemTotal")
    )
    return {
        "commit": os.environ.get("GIT_COMMIT", "unknown"),
        "host": os.environ.get("HOST_HARDWARE", "unknown"),
        "docker_cpus": os.cpu_count(),
        "docker_memory_gb": round(memory / 1024 / 1024, 1),
        "python": platform.python_version(),
        "postgres": conn.execute("SHOW server_version").fetchone()["server_version"].split()[0],
        "postgres_settings": {n: conn.execute(f"SHOW {n}").fetchone()[n] for n in names},
    }


def read_test_report(path: Path | None) -> dict | None:
    """Count the tests of the last run. One function can run with several inputs."""
    if path is None or not path.exists():
        return None
    cases = list(ElementTree.parse(path).iter("testcase"))
    failed = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
    skipped = [c for c in cases if c.find("skipped") is not None]
    functions = {(c.get("classname"), c.get("name").split("[")[0]) for c in cases}
    return {
        "functions": len(functions),
        "cases": len(cases),
        "passed": len(cases) - len(failed) - len(skipped),
        "failed": len(failed),
        "skipped": len(skipped),
    }


def print_benchmark(benchmark: dict) -> None:
    print(json.dumps({"sensor": benchmark["sensor"], "days": benchmark["days"]}))
    for design in benchmark["designs"].values():
        print(
            f"{design['title']:<72} {design['all_days']['median_ms']:>8.1f} ms (all days) "
            f"{design['one_day']['median_ms']:>8.1f} ms (one day)"
        )


if __name__ == "__main__":
    main()
