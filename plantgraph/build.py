"""Turn raw data into the model: clean, check, quarantine, load, link.

Readings are rebuilt one day at a time from raw. Rebuilding a day always gives
the same result, so any step can safely run again after a crash or a replay.
"""

import logging
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time

from psycopg import sql

from plantgraph.db import create_partitions, partition, run_file
from plantgraph.linking import link_tags

log = logging.getLogger("plantgraph")
# The spike check uses the result of the unit check, so it comes last.
READING_CHECKS = ["duplicates", "stuck_values", "unit_mismatch", "spikes"]
SENSORS_PER_GAP_BATCH = 25


def build_model(run, config: dict) -> None:
    build_reference_data(run)
    build_readings(run, config)
    link_tags(run, config)


# --- Assets, sensors, work orders and alarms -----------------------------------


def build_reference_data(run) -> None:
    with run.timed("build reference data") as counts, run.conn.transaction():
        run.conn.execute(
            "TRUNCATE staging.assets, staging.work_orders, staging.events, staging.record_problems"
        )
        for table in ("assets", "work_orders", "events"):
            run_file(run.conn, f"transform/stage_{table}.sql")
        run_file(run.conn, "checks/duplicate_records.sql", {})
        run_file(run.conn, "checks/invalid_records.sql")
        run_file(run.conn, "checks/referential_integrity.sql", {})
        counts["new"] = sum(
            run_file(run.conn, f"transform/load_{table}.sql")
            for table in ("assets", "timeseries", "work_orders", "events")
        )
        run_file(run.conn, "transform/quarantine_records.sql", {"run_id": run.run_id})


# --- Readings --------------------------------------------------------------------


def build_readings(run, config: dict) -> None:
    quality, workers = config["quality"], config["database"]["workers"]
    if quality["context_minutes"] <= quality["stuck_min_readings"]:
        raise ValueError("context_minutes must be larger than stuck_min_readings")

    days = _days_to_build(run)
    if days:
        create_partitions(run.conn, days)

        def stage(conn, day):
            return stage_day(conn, day, quality)

        def check(conn, day):
            return check_day(conn, day, quality)

        def load(conn, day):
            return load_day(run, conn, day, quality)

        # Each phase finishes for all days before the next one starts: the
        # checks need every day's statistics to know what is normal.
        with run.timed("stage readings", f"{len(days)} days") as counts:
            counts["new"] = sum(run.parallel(stage, days, workers))
        with run.timed("check readings", f"{len(days)} days") as counts:
            counts["new"] = sum(run.parallel(check, days, workers))
        with run.timed("load datapoints", f"{len(days)} days") as counts:
            counts["new"] = sum(run.parallel(load, days, workers))
    # Includes days that an earlier run loaded just before it crashed.
    loaded = _queued_days(run, is_loaded=True)
    if loaded:
        find_gaps(run, loaded, quality, workers)
        run.conn.execute("DELETE FROM ops.day_queue WHERE is_loaded")
    with run.conn.transaction():
        run_file(
            run.conn,
            "checks/freshness.sql",
            {"stale_minutes": quality["stale_minutes"], "run_id": run.run_id},
        )


def _days_to_build(run) -> list[date]:
    """The queued days, plus their neighbors: a stuck sensor can cross midnight."""
    with run.conn.transaction():
        run.conn.execute(
            """INSERT INTO ops.day_queue (day, run_id)
               SELECT DISTINCT q.day + step, %s
               FROM ops.day_queue AS q CROSS JOIN (VALUES (-1), (1)) AS neighbor (step)
               WHERE NOT q.is_loaded
                 AND EXISTS (SELECT 1 FROM raw.historian_readings AS r
                             WHERE r.reading_day = q.day + step)
               ON CONFLICT (day) DO UPDATE SET is_loaded = false""",
            (run.run_id,),
        )
    return _queued_days(run, is_loaded=False)


def _queued_days(run, is_loaded: bool) -> list[date]:
    rows = run.conn.execute(
        "SELECT day FROM ops.day_queue WHERE is_loaded = %s ORDER BY day", (is_loaded,)
    )
    return [row["day"] for row in rows]


def stage_day(conn, day: date, quality: dict) -> int:
    """Raw text -> typed staging rows, and this day's statistics per sensor."""
    context = timedelta(minutes=quality["context_minutes"])
    midnight = datetime.combine(day, day_time(), UTC)
    params = {
        "day": day,
        "context_start": f"{midnight - context:%Y-%m-%dT%H:%M}",
        "context_end": f"{midnight + timedelta(days=1) + context:%Y-%m-%dT%H:%M}",
    }
    readings = partition("staging", "readings", day)
    flags = partition("staging", "flags", day)
    with conn.transaction():
        conn.execute(_with_tables("TRUNCATE {}, {}", readings, flags))
        staged = run_file(conn, "transform/stage_day.sql", params)
        run_file(conn, "transform/flag_unreadable_rows.sql", params)
        run_file(conn, "transform/sensor_day_stats.sql", params)
    # Fresh statistics help Postgres choose good plans for the next steps.
    conn.execute(_with_tables("ANALYZE {}", readings))
    return staged


def check_day(conn, day: date, quality: dict) -> int:
    """Run the reading checks. Returns the number of flags."""
    with conn.transaction():
        return sum(
            run_file(conn, f"checks/{check}.sql", {"day": day, **quality})
            for check in READING_CHECKS
        )


def load_day(run, conn, day: date, quality: dict) -> int:
    """Replace one day in the model. All of it commits, or none of it."""
    began = time.perf_counter()
    midnight = datetime.combine(day, day_time(), UTC)
    params = {
        "day": day,
        "day_start": midnight,
        "day_end": midnight + timedelta(days=1),
        "run_id": run.run_id,
        "late_minutes": quality["late_minutes"],
    }
    with conn.transaction():
        run_file(conn, "transform/release_from_quarantine.sql", params)
        quarantined = run_file(conn, "transform/quarantine_day.sql", params)
        run_file(conn, "transform/remove_datapoints.sql", params)
        loaded = run_file(conn, "transform/load_datapoints.sql", params)
        conn.execute("UPDATE ops.day_queue SET is_loaded = true WHERE day = %s", (day,))
        run.step(
            "load day",
            f"{day}, {quarantined} rows quarantined",
            None,
            loaded,
            time.perf_counter() - began,
            conn=conn,
        )
    return loaded


def find_gaps(run, days: list[date], quality: dict, workers: int) -> None:
    """Look for missing readings around the rebuilt days."""
    sensors = [
        row["timeseries_id"]
        for row in run.conn.execute("SELECT timeseries_id FROM model.timeseries ORDER BY 1")
    ]
    params = {
        "start": datetime.combine(min(days) - timedelta(days=1), day_time(), UTC),
        "end": datetime.combine(max(days) + timedelta(days=2), day_time(), UTC),
        "gap_minutes": quality["gap_minutes"],
        "run_id": run.run_id,
    }

    def find(conn, batch):
        with conn.transaction():
            run_file(conn, "checks/gaps.sql", {**params, "sensors": batch})
            run_file(conn, "transform/resolve_gaps.sql", {**params, "sensors": batch})
            return run_file(conn, "transform/save_gaps.sql", params)

    batches = [
        sensors[i : i + SENSORS_PER_GAP_BATCH]
        for i in range(0, len(sensors), SENSORS_PER_GAP_BATCH)
    ]
    with run.timed("find gaps") as counts:
        counts["new"] = sum(run.parallel(find, batches, workers))


def _with_tables(statement: str, *tables):
    return sql.SQL(statement).format(*tables)
