"""Shorthands used by the integration tests."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from plantgraph.build import build_model
from plantgraph.db import start_run
from plantgraph.extract_files import load_csv, load_reading_files
from plantgraph.extract_historian import HistorianClient, load_new_readings

MASTER_FILES = ("functional_locations", "work_orders", "historian_tags")

# Every curated table, with the columns that carry meaning (no ids, no run ids).
BUSINESS_COLUMNS = {
    "model.assets": "asset_id, parent_id, level, type_code, area, description",
    "model.timeseries": "source_tag, description, unit, type_code, area_hint",
    "model.work_orders": "order_id, order_type, source_tag, area_hint, description, priority, "
    "status, created_at, finished_at",
    "model.events": "event_id, ts, source_tag, area_hint, severity, message",
    "model.relationships": "source_system, source_tag, asset_id, confidence, method",
    "ops.quarantine": "source, check_name, reason, ts, record",
    "ops.incidents": "check_name, source, subject, start_ts, end_ts, reason, status",
    "ops.match_review": "source_system, source_tag, reason, candidates, status, decided_asset_id",
}


def one(conn, query, *params):
    """The single value a query returns."""
    return next(iter(conn.execute(query, params or None).fetchone().values()))


def snapshot(conn) -> dict:
    """Row count and ordered checksum of the business columns of every curated table."""
    result = {}
    for table, columns in BUSINESS_COLUMNS.items():
        result[table] = tuple(
            conn.execute(
                f"""SELECT count(*) AS n, md5(string_agg(line, '|' ORDER BY line)) AS checksum
                    FROM (SELECT ROW({columns})::text AS line FROM {table}) AS t"""
            )
            .fetchone()
            .values()
        )
    result["model.datapoints"] = tuple(
        conn.execute(
            """SELECT count(*) AS n, md5(string_agg(line, '|' ORDER BY line)) AS checksum
               FROM (SELECT ROW(t.source_tag, d.ts, d.value, d.is_late)::text AS line
                     FROM model.datapoints AS d JOIN model.timeseries AS t USING (timeseries_id)
               ) AS t"""
        )
        .fetchone()
        .values()
    )
    return result


def load_files(run, folder: Path, config: dict) -> None:
    for name in MASTER_FILES:
        load_csv(run, folder / f"{name}.csv", name, config["files"][name])
    load_reading_files(run, folder / "readings", config["files"]["readings"], workers=2)


def bulk(url: str, folder: Path, config: dict) -> int:
    with start_run(url, "bulk") as run:
        load_files(run, folder, config)
        build_model(run, config)
        return run.run_id


def fake_historian(monkeypatch, folder: Path, fail_every: int = 0) -> TestClient:
    """The simulated historian, called directly instead of over the network."""
    from sources import historian_api

    monkeypatch.setenv("HISTORIAN_DATA", str(folder))
    monkeypatch.setenv("FAIL_EVERY", str(fail_every))
    historian_api.tag_positions.cache_clear()
    return TestClient(historian_api.app)


def incremental(url: str, http, config: dict, as_of: datetime, build: bool = True) -> int:
    with start_run(url, "incremental") as run:
        client = HistorianClient(http, config["historian"], sleep=lambda seconds: None)
        load_new_readings(run, client, config, as_of)
        if build:
            build_model(run, config)
        return run.run_id


def at(hour: int, minute: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 11, day, tzinfo=UTC) + timedelta(hours=hour, minutes=minute)


def make_source(folder, signals, unit="bar", day="2026-11-01"):
    """A complete, tiny source folder. signals: {tag: [(minute, value, minutes_late), ...]}"""
    (folder / "readings").mkdir(parents=True)
    (folder / "functional_locations.csv").write_text("FUNC_LOC,SUPERIOR,CATEGORY\nSITE-1,,SITE\n")
    (folder / "work_orders.csv").write_text("ORDER_ID,FUNC_LOC_REF,STATUS,CREATED_ON\n")
    (folder / "historian_tags.csv").write_text(
        "tag,description,unit,area\n" + "".join(f"{tag},,{unit},23\n" for tag in signals)
    )
    lines = ["tag,ts,value,unit,recorded_at"]
    for tag, rows in signals.items():
        for minute, value, late in rows:
            ts, stored = at(0, minute), at(0, minute + late)
            lines.append(
                f"{tag},{ts:%Y-%m-%dT%H:%M:%SZ},{value},{unit},{stored:%Y-%m-%dT%H:%M:%SZ}"
            )
    (folder / "readings" / f"{day}.csv").write_text("\n".join(lines) + "\n")
    return folder
