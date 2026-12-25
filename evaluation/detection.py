"""Score the data quality checks against the injected defects.

Definitions
-----------
Detected:     the RIGHT check marked at least half of the incident's minutes.
Clean day:    a sensor-day that no injected defect touches.
False alarm:  a clean sensor-day on which any check marked anything.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta

MINUTE = timedelta(minutes=1)
MIN_SHARE_MARKED = 0.5

# Which check is responsible for which injected defect
CHECK_FOR_DEFECT = {
    "spike": "spikes",
    "stuck": "stuck_values",
    "duplicate": "duplicates",
    "unit_mixup": "unit_mismatch",
    "gap": "gaps",
    "late": "late_rows",
    "orphan_tag": "orphan_tags",
}


def read_marks(conn) -> dict:
    """Every minute that a check marked: {(check, tag): {minute, ...}}"""
    marks = defaultdict(set)
    for row in conn.execute(
        """SELECT q.check_name, t.source_tag, q.ts
           FROM ops.quarantine AS q JOIN model.timeseries AS t USING (timeseries_id)
           WHERE q.source = 'historian' AND q.ts IS NOT NULL
           UNION ALL
           SELECT 'late_rows', t.source_tag, d.ts
           FROM model.datapoints AS d JOIN model.timeseries AS t USING (timeseries_id)
           WHERE d.is_late"""
    ):
        marks[row["check_name"], row["source_tag"]].add(row["ts"])
    for row in conn.execute(
        """SELECT i.check_name, i.subject, i.start_ts,
                  coalesce(i.end_ts, (SELECT max(watermark) FROM ops.watermarks)) AS end_ts
           FROM ops.incidents AS i
           WHERE i.check_name IN ('gaps', 'freshness') AND i.status = 'open'
             AND i.start_ts IS NOT NULL"""
    ):
        # start and end are the readings on either side; the gap is between them
        marks[row["check_name"], row["subject"]].update(
            minutes(row["start_ts"] + MINUTE, row["end_ts"])
        )
    return dict(marks)


def read_orphans(conn) -> set[tuple[str, str]]:
    return {
        (row["source"], row["subject"])
        for row in conn.execute(
            """SELECT source, subject FROM ops.incidents
               WHERE check_name = 'orphan_tags' AND status = 'open'"""
        )
    }


def minutes(start: datetime, end: datetime) -> list[datetime]:
    """All minutes with start <= minute < end."""
    return [start + n * MINUTE for n in range(max(0, round((end - start) / MINUTE)))]


def is_detected(incident: dict, marks: dict, orphans: set) -> bool:
    if incident["defect"] == "orphan_tag":
        return (incident["source_system"], incident["source_tag"]) in orphans
    affected = minutes(incident["start_ts"], incident["end_ts"])
    marked = marks.get((CHECK_FOR_DEFECT[incident["defect"]], incident["source_tag"]), set())
    return sum(m in marked for m in affected) >= MIN_SHARE_MARKED * len(affected)


def score_detection(incidents: list[dict], marks: dict, orphans: set) -> dict:
    injected, detected = Counter(), Counter()
    for incident in incidents:
        injected[incident["defect"]] += 1
        detected[incident["defect"]] += is_detected(incident, marks, orphans)
    return {
        "injected": sum(injected.values()),
        "detected": sum(detected.values()),
        "rate": sum(detected.values()) / sum(injected.values()),
        "by_type": {
            kind: {
                "injected": injected[kind],
                "detected": detected[kind],
                "rate": detected[kind] / injected[kind],
            }
            for kind in sorted(injected)
        },
    }


def score_false_alarms(incidents: list[dict], marks: dict, tags: list[str], days: list) -> dict:
    """`days` are the dates covered by the data, `tags` all historian tags."""
    touched = set()
    for incident in incidents:
        if incident["start_ts"]:
            touched.update(
                (incident["source_tag"], m.date())
                for m in minutes(incident["start_ts"], incident["end_ts"])
            )
    clean = {(tag, day) for tag in tags for day in days} - touched

    by_check = defaultdict(set)
    for (check, tag), marked in marks.items():
        by_check[check].update({(tag, m.date()) for m in marked} & clean)
    flagged = set().union(*by_check.values()) if by_check else set()
    return {
        "clean_sensor_days": len(clean),
        "wrongly_flagged": len(flagged),
        "rate": len(flagged) / len(clean) if clean else None,
        "by_check": {check: len(found) for check, found in sorted(by_check.items()) if found},
    }
