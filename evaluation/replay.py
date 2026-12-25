"""Fingerprint the curated data, to prove that loading a batch again changes nothing."""

import hashlib

# The columns that carry meaning. Ids, run ids and load times are left out.
TABLES = {
    "model.assets": "asset_id, parent_id, level, type_code, area, description",
    "model.timeseries": "source_tag, description, unit, type_code, area_hint",
    "model.events": "event_id, ts, source_tag, area_hint, severity, message",
    "model.work_orders": "order_id, order_type, source_tag, area_hint, description, priority, "
    "status, created_at, finished_at",
    "model.relationships": "source_system, source_tag, asset_id, confidence, method",
    "ops.quarantine": "source, check_name, reason, ts, record",
    "ops.incidents": "check_name, source, subject, start_ts, end_ts, reason, status",
    "ops.match_review": "source_system, source_tag, reason, candidates, status, decided_asset_id",
}


def fingerprint(run) -> dict:
    """{table: {"rows": count, "checksum": md5 of all rows in order}}"""
    result = {}
    for table, columns in TABLES.items():
        result[table] = run.conn.execute(
            f"""SELECT count(*) AS rows, md5(string_agg(line, '|' ORDER BY line)) AS checksum
                FROM (SELECT ROW({columns})::text AS line FROM {table}) AS t"""
        ).fetchone()
    result["model.datapoints"] = _datapoints(run)
    return result


def _datapoints(run) -> dict:
    """One checksum per day, then one over all days: 21 million rows at once are too many."""
    days = [
        row["day"]
        for row in run.conn.execute(
            """SELECT DISTINCT reading_day AS day FROM raw.historian_readings ORDER BY 1"""
        )
    ]

    def one_day(conn, day):
        return conn.execute(
            """SELECT count(*) AS rows,
                      md5(string_agg(ROW(t.source_tag, d.ts, d.value, d.is_late)::text, '|'
                                     ORDER BY t.source_tag, d.ts)) AS checksum
               FROM model.datapoints AS d JOIN model.timeseries AS t USING (timeseries_id)
               WHERE d.ts >= %(day)s::date AND d.ts < %(day)s::date + 1""",
            {"day": day},
        ).fetchone()

    parts = run.parallel(one_day, days, workers=4)
    combined = hashlib.md5("|".join(str(p["checksum"]) for p in parts).encode()).hexdigest()
    return {"rows": sum(p["rows"] for p in parts), "checksum": combined}
