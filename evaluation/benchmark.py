"""Measure one query on different table designs.

All designs hold the same rows in the same physical order as the real table.
"""

import statistics
import time

RUNS = 10
COLUMNS = "timeseries_id, run_id, ts, value, is_late"

QUERY = """
    SELECT date_bin('1 hour', ts, '2000-01-01 00:00+00') AS hour, avg(value), count(*)
    FROM {table}
    WHERE timeseries_id = %(sensor)s AND ts >= %(start)s AND ts < %(end)s
    GROUP BY 1
    ORDER BY 1"""


def run_benchmark(conn, log=print) -> dict:
    """Build each design, time the queries on it, and remove it again."""
    span = conn.execute(
        """SELECT min(ts)::date AS first, max(ts)::date + 1 AS last
           FROM (SELECT min(ts) AS ts FROM model.datapoints
                 UNION ALL SELECT max(ts) FROM model.datapoints) AS t"""
    ).fetchone()
    # The sensor with the most readings, so the result does not profit from gaps.
    sensor = conn.execute(
        """SELECT timeseries_id FROM model.datapoints
           GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1"""
    ).fetchone()["timeseries_id"]
    last_day = conn.execute("SELECT %s::date - 1 AS day", (span["last"],)).fetchone()["day"]
    periods = {
        "all_days": {"sensor": sensor, "start": span["first"], "end": span["last"]},
        "one_day": {"sensor": sensor, "start": last_day, "end": span["last"]},
    }
    result = {"sensor": sensor, "days": (span["last"] - span["first"]).days, "designs": {}}

    def measure(name, title, table, index_size=None):
        log(f"  {title}")
        conn.execute(f"VACUUM ANALYZE {table}")
        result["designs"][name] = {
            "title": title,
            "table_mb": _size_mb(conn, table, "table"),
            "index_mb": _size_mb(conn, table, "indexes"),
            **{period: _time_query(conn, table, params) for period, params in periods.items()},
        }

    conn.execute("DROP SCHEMA IF EXISTS bench CASCADE")
    conn.execute("CREATE SCHEMA bench")
    try:
        conn.execute(f"CREATE TABLE bench.plain AS SELECT {COLUMNS} FROM model.datapoints")
        measure("a_plain", "(a) one table, no index", "bench.plain")
        conn.execute("DROP TABLE bench.plain")

        _create_partitioned(conn, "bench.daily", span)
        conn.execute(f"INSERT INTO bench.daily SELECT {COLUMNS} FROM model.datapoints")
        measure("b_partitions", "(b) daily partitions, no index", "bench.daily")
        conn.execute("CREATE INDEX ON bench.daily USING brin (ts)")
        measure("c_brin", "(c) daily partitions + BRIN on ts", "bench.daily")
        conn.execute("DROP TABLE bench.daily")

        measure(
            "d_btree",
            "(d) daily partitions + B-tree on (timeseries_id, ts), the real table",
            "model.datapoints",
        )

        # In a live plant, readings of all sensors arrive mixed, minute by
        # minute. Then one sensor's rows are spread over the whole partition.
        _create_partitioned(conn, "bench.by_time", span)
        conn.execute(
            f"""INSERT INTO bench.by_time SELECT {COLUMNS} FROM model.datapoints
                ORDER BY ts, timeseries_id"""
        )
        conn.execute("CREATE UNIQUE INDEX ON bench.by_time (timeseries_id, ts)")
        measure("e_btree_by_time", "(e) like (d), but rows stored in time order", "bench.by_time")
    finally:
        conn.execute("DROP SCHEMA bench CASCADE")
    return result


def _create_partitioned(conn, table: str, span: dict) -> None:
    conn.execute(
        f"""CREATE TABLE {table} (LIKE model.datapoints INCLUDING DEFAULTS)
            PARTITION BY RANGE (ts)"""
    )
    days = conn.execute(
        """SELECT d::date AS first, d::date + 1 AS last, to_char(d, 'YYYYMMDD') AS name
           FROM generate_series(%(first)s::date, %(last)s::date - 1, '1 day') AS d""",
        span,
    ).fetchall()
    for day in days:
        conn.execute(
            f"""CREATE TABLE {table}_{day["name"]} PARTITION OF {table}
                FOR VALUES FROM ('{day["first"]}') TO ('{day["last"]}')"""
        )


def _time_query(conn, table: str, params: dict) -> dict:
    query = QUERY.format(table=table)
    for _ in range(2):  # warm up: bring the pages into memory
        rows = conn.execute(query, params).fetchall()
    times = []
    for _ in range(RUNS):
        began = time.perf_counter()
        conn.execute(query, params).fetchall()
        times.append((time.perf_counter() - began) * 1000)
    plan = conn.execute(f"EXPLAIN (ANALYZE, BUFFERS) {query}", params).fetchall()
    return {
        "median_ms": statistics.median(times),
        "min_ms": min(times),
        "max_ms": max(times),
        "rows_returned": len(rows),
        "plan": [row["QUERY PLAN"] for row in plan],
    }


def _size_mb(conn, table: str, what: str) -> float:
    """Size of a table or its indexes, over all partitions if it has any."""
    row = conn.execute(
        f"""SELECT sum(pg_{what}_size(coalesce(part.relid, %(table)s::regclass)))::float8 AS bytes
            FROM (SELECT 1) AS always_one_row
            LEFT JOIN pg_partition_tree(%(table)s) AS part ON part.isleaf""",
        {"table": table},
    ).fetchone()
    return row["bytes"] / 1024 / 1024
