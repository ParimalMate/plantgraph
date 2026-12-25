"""Load source files: SAP-style CSV exports and the historical readings."""

import csv
import logging
import time
from collections import Counter
from datetime import date
from pathlib import Path

from psycopg import sql
from psycopg.types.json import Jsonb

from plantgraph.columns import map_columns
from plantgraph.db import create_partitions, run_file

log = logging.getLogger("plantgraph")


# --- Small reference files ---------------------------------------------------


def load_csv(run, path: Path, source: str, spec: dict) -> int:
    """Load one CSV file into raw.records. Returns the number of new rows."""
    # utf-8-sig also accepts the invisible marker that Excel puts at the start.
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file)
        names = map_columns(path.name, next(reader, []), spec)
        rows = []
        for line in reader:
            if len(line) != len(names):
                raise ValueError(
                    f"{path.name}, line {reader.line_num}: "
                    f"expected {len(names)} values, found {len(line)}"
                )
            rows.append(dict(zip(names, line, strict=True)))
    return save_records(run, source, path.name, rows, spec["key"])


def save_records(run, source: str, origin: str, rows: list[dict], key: str) -> int:
    """Store records that are new, or that changed since we last received them."""
    copies = Counter()
    with run.conn.transaction():
        run.conn.execute(
            """CREATE TEMP TABLE landing_records
               (line_no int, record_key text, copy_no int, record jsonb) ON COMMIT DROP"""
        )
        with run.conn.cursor().copy("COPY landing_records FROM STDIN") as copy:
            for line_no, row in enumerate(rows, start=1):
                record_key = row[key].strip()
                copies[record_key] += 1
                copy.write_row((line_no, record_key, copies[record_key], Jsonb(row)))
        new = run_file(
            run.conn,
            "transform/raw_records_from_landing.sql",
            {"source": source, "origin": origin, "run_id": run.run_id},
        )
        run.step(f"load {source}", origin, len(rows), new)
    log.info("%-22s received %s, new %s", source, f"{len(rows):,}", f"{new:,}")
    return new


# --- Historical readings -----------------------------------------------------


def load_reading_files(run, folder: Path, spec: dict, workers: int) -> None:
    """Bulk load: one file per day, several files at the same time."""
    files = {date.fromisoformat(path.stem): path for path in sorted(folder.glob("*.csv"))}
    if not files:
        raise FileNotFoundError(f"No reading files in {folder}")
    create_partitions(run.conn, files)

    def load(conn, day):
        return _load_reading_file(run, conn, day, files[day], spec)

    with run.timed("copy readings to raw", f"{len(files)} files") as counts:
        results = run.parallel(load, files, workers)
        counts["received"] = sum(r["received"] for r in results)
        counts["new"] = sum(r["new"] for r in results)

    # Only now, with every file safely stored, move the watermarks. They may be
    # behind the data for a moment, but never ahead of it.
    newest = {}
    for result in results:
        for tag, ts in result["newest"].items():
            newest[tag] = max(ts, newest.get(tag, ts))
    with run.conn.transaction():
        save_watermarks(run.conn, run.run_id, newest)


def _load_reading_file(run, conn, day: date, path: Path, spec: dict) -> dict:
    began = time.perf_counter()
    with conn.transaction():
        with path.open("rb") as file:
            header = file.readline().decode("utf-8-sig").strip().split(",")
            names = map_columns(path.name, header, spec)
            create_landing(conn, names, day)
            received = _copy_csv(conn, file, names)
        params = {"day": day, "source": "file", "run_id": run.run_id}
        new = run_file(conn, "transform/raw_readings_from_landing.sql", params)
        newest = newest_per_tag(conn, day)
        # A delivered file always causes its day to be rebuilt, even if nothing
        # is new. That way a replay really exercises every step.
        queue_day(conn, run.run_id, day)
        run.step("copy file", path.name, received, new, time.perf_counter() - began, conn=conn)
    return {"received": received, "new": new, "newest": newest}


def create_landing(conn, names: list[str], day: date | None = None) -> None:
    """A temporary text table with the columns of the file, gone after the transaction."""
    columns = [sql.SQL('{} text COLLATE "C"').format(sql.Identifier(name)) for name in names]
    columns.append(sql.SQL("reading_day date DEFAULT {}").format(sql.Literal(day)))
    conn.execute(
        sql.SQL("CREATE TEMP TABLE landing ({}) ON COMMIT DROP").format(sql.SQL(", ").join(columns))
    )


def _copy_csv(conn, file, names: list[str]) -> int:
    """Stream the rest of an open CSV file into the landing table."""
    columns = sql.SQL(", ").join(map(sql.Identifier, names))
    # FORCE_NOT_NULL keeps an empty value as '' instead of NULL, so that rows
    # can be compared with "=" later.
    command = sql.SQL("COPY landing ({0}) FROM STDIN (FORMAT csv, FORCE_NOT_NULL ({0}))")
    cursor = conn.cursor()
    with cursor.copy(command.format(columns)) as copy:
        while block := file.read(1024 * 1024):
            copy.write(block)
    return cursor.rowcount


def newest_per_tag(conn, day: date) -> dict:
    """The latest valid timestamp of each tag within this day."""
    rows = conn.execute(
        """SELECT tag, max(ts) AS newest
           FROM (
               SELECT tag, CASE WHEN pg_input_is_valid(ts, 'timestamptz')
                                THEN ts::timestamptz END AS ts
               FROM landing
           ) AS typed
           WHERE ts >= %(day)s::date AND ts < %(day)s::date + 1
           GROUP BY tag""",
        {"day": day},
    )
    return {row["tag"]: row["newest"] for row in rows}


# --- Shared with the REST extractor --------------------------------------------


def queue_day(conn, run_id: int, day: date) -> None:
    """Mark a day for rebuilding, in the same transaction as its raw rows."""
    conn.execute(
        """INSERT INTO ops.day_queue (day, run_id) VALUES (%s, %s)
           ON CONFLICT (day) DO UPDATE SET is_loaded = false""",
        (day, run_id),
    )


def save_watermarks(conn, run_id: int, newest: dict) -> None:
    """Move watermarks forward. They never move back."""
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO ops.watermarks AS w (source, source_key, watermark, run_id)
               VALUES ('historian', %s, %s, %s)
               ON CONFLICT (source, source_key) DO UPDATE
               SET watermark = EXCLUDED.watermark, run_id = EXCLUDED.run_id
               WHERE EXCLUDED.watermark > w.watermark""",
            [(tag, ts, run_id) for tag, ts in sorted(newest.items())],
        )
