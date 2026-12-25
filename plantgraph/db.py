"""Small helpers around psycopg: connections, SQL files, run log, partitions."""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

SQL_FOLDER = Path(__file__).parent.parent / "sql"
LOCK_NUMBER = 7_526_841  # any fixed number; only one pipeline run may hold it
log = logging.getLogger("plantgraph")


def connect(url: str, read_only: bool = False) -> psycopg.Connection:
    """Every statement commits on its own, unless inside `with conn.transaction()`."""
    options = "-c timezone=UTC"
    if read_only:
        # Postgres itself then refuses every write on this connection.
        options += " -c default_transaction_read_only=on"
    return psycopg.connect(
        url,
        autocommit=True,
        row_factory=dict_row,
        # Always plan with the real parameter values, so Postgres can skip
        # the partitions of other days.
        prepare_threshold=None,
        options=options,
    )


def run_file(conn, name: str, params: dict | None = None) -> int:
    """Run one .sql file from sql/ and return the number of affected rows."""
    return conn.execute((SQL_FOLDER / name).read_text(), params).rowcount


def create_schema(conn) -> None:
    """Safe to run again: everything is CREATE ... IF NOT EXISTS."""
    with conn.transaction():
        conn.execute("SET LOCAL client_min_messages = warning")
        for path in sorted((SQL_FOLDER / "schema").glob("*.sql")):
            conn.execute(path.read_text())


def drop_schema(conn) -> None:
    """Delete everything PlantGraph stored in this database."""
    with conn.transaction():
        conn.execute("SET LOCAL client_min_messages = warning")
        conn.execute("DROP SCHEMA IF EXISTS raw, staging, model, ops CASCADE")


def days_between(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def create_partitions(conn, days) -> None:
    """Make sure each day has its partitions. Done before loading, in its own
    short transaction, because it briefly locks the parent tables."""
    with conn.transaction():
        conn.execute("SET LOCAL client_min_messages = warning")
        for day in sorted(days):
            following = day + timedelta(days=1)
            for parent, bounds in (
                (("raw", "historian_readings"), "FROM ({day}) TO ({following})"),
                (("model", "datapoints"), "FROM ({day}) TO ({following})"),
                (("staging", "readings"), "IN ({day})"),
                (("staging", "flags"), "IN ({day})"),
            ):
                schema, table = parent
                unlogged = "UNLOGGED " if schema == "staging" else ""
                conn.execute(
                    sql.SQL(
                        "CREATE " + unlogged + "TABLE IF NOT EXISTS {child} "
                        "PARTITION OF {parent} FOR VALUES " + bounds
                    ).format(
                        child=partition(schema, table, day),
                        parent=sql.Identifier(schema, table),
                        day=sql.Literal(day.isoformat()),
                        following=sql.Literal(following.isoformat()),
                    )
                )


def partition(schema: str, table: str, day: date) -> sql.Identifier:
    return sql.Identifier(schema, f"{table}_{day:%Y%m%d}")


class Run:
    """One pipeline run. Its id is stored with every row it adds."""

    def __init__(self, conn, url: str, run_id: int):
        self.conn, self.url, self.run_id = conn, url, run_id

    def step(self, name, detail=None, received=None, new=None, seconds=None, conn=None) -> None:
        """Record what a step did. Pass `conn` to do so in that connection's transaction."""
        (conn or self.conn).execute(
            """INSERT INTO ops.run_steps (run_id, step, detail, rows_received, rows_new, seconds)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (self.run_id, name, detail, received, new, seconds),
        )

    @contextmanager
    def timed(self, name: str, detail: str | None = None):
        """Time a whole phase and record it. Set counts["new"] etc. inside the block."""
        counts = {"received": None, "new": None}
        began = time.perf_counter()
        yield counts
        seconds = time.perf_counter() - began
        self.step(name, detail, counts["received"], counts["new"], seconds)
        log.info("%-22s %7.1fs  %s", name, seconds, _describe(counts))

    def parallel(self, function, items, workers: int) -> list:
        """Call function(conn, item) for every item, each worker with its own connection.

        If one item fails, the others still finish, then the error is raised.
        Finished items are committed, so a re-run only has to complete the rest.
        """

        def work(item):
            with connect(self.url) as conn:
                return function(conn, item)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(work, item) for item in items]
        return [future.result() for future in futures]


def _describe(counts: dict) -> str:
    return ", ".join(f"{name} {value:,}" for name, value in counts.items() if value is not None)


@contextmanager
def start_run(url: str, command: str):
    """Open a run, and mark it succeeded or failed at the end."""
    with connect(url) as conn:
        got_lock = conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_NUMBER,)).fetchone()[
            "ok"
        ]
        if not got_lock:
            raise RuntimeError("Another pipeline run is in progress.")
        # We hold the lock, so a run still marked "running" must have crashed.
        conn.execute(
            """UPDATE ops.run_log SET status = 'failed', finished_at = clock_timestamp(),
                      message = 'Process died before it could finish'
               WHERE status = 'running'"""
        )
        run_id = conn.execute(
            "INSERT INTO ops.run_log (command) VALUES (%s) RETURNING run_id", (command,)
        ).fetchone()["run_id"]
        run = Run(conn, url, run_id)
        try:
            yield run
        except BaseException as error:
            _finish(conn, run_id, "failed", f"{type(error).__name__}: {error}"[:1000])
            raise
        _finish(conn, run_id, "succeeded", None)


def _finish(conn, run_id: int, status: str, message: str | None) -> None:
    if conn.broken:
        return  # the next run will mark this one as failed
    conn.execute(
        """UPDATE ops.run_log SET status = %s, message = %s, finished_at = clock_timestamp()
           WHERE run_id = %s""",
        (status, message, run_id),
    )
