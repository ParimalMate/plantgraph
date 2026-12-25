"""Incremental load: read new and late readings from the historian's REST API."""

import logging
import time
from datetime import UTC, datetime, timedelta
from datetime import time as day_time

import httpx

from plantgraph.columns import map_columns
from plantgraph.db import create_partitions, days_between, run_file
from plantgraph.extract_files import (
    create_landing,
    queue_day,
    save_records,
    save_watermarks,
)

log = logging.getLogger("plantgraph")
READING_COLUMNS = ["tag", "ts", "value", "unit", "recorded_at"]


class HistorianClient:
    """Reads all pages of an endpoint, and retries when the server has a problem."""

    def __init__(self, http: httpx.Client, settings: dict, sleep=time.sleep):
        self.http, self.settings, self.sleep = http, settings, sleep
        self.retries = 0

    def get(self, path: str, params: dict) -> dict:
        wait = self.settings["backoff_seconds"]
        for attempt in range(1, self.settings["max_attempts"] + 1):
            try:
                response = self.http.get(path, params=params)
                if response.status_code < 500 and response.status_code != 429:
                    # A 4xx error is our own mistake. Trying again will not help.
                    response.raise_for_status()
                    return response.json()
                problem = f"HTTP {response.status_code}"
            except httpx.TransportError as error:
                problem = type(error).__name__
            if attempt == self.settings["max_attempts"]:
                raise RuntimeError(f"Historian {path} failed {attempt} times, last: {problem}")
            log.warning("historian %s: %s, retry in %.1fs", path, problem, wait)
            self.retries += 1
            self.sleep(wait)
            wait *= 2

    def pages(self, path: str, params: dict):
        cursor = 0
        while cursor is not None:
            page = self.get(path, {**params, "cursor": cursor})
            yield from page["items"]
            cursor = page["next_cursor"]


def load_new_readings(run, client: HistorianClient, config: dict, as_of: datetime) -> None:
    """Fetch the tag list, then everything since each sensor's watermark."""
    settings = config["historian"]
    tags = list(client.pages("/tags", {}))
    spec = config["files"]["historian_tags"]
    if not tags:
        raise RuntimeError("The historian returned no tags")
    names = map_columns("historian /tags", list(tags[0]), spec)
    records = [dict(zip(names, tag.values(), strict=True)) for tag in tags]
    save_records(run, "historian_tags", "rest", records, spec["key"])

    known = {
        row["source_key"]: row["watermark"]
        for row in run.conn.execute("SELECT * FROM ops.watermarks WHERE source = 'historian'")
    }
    lookback = timedelta(hours=settings["lookback_hours"])
    beginning = datetime.combine(settings["first_day"], day_time(), UTC)
    starts = {
        record["tag"]: max(beginning, known[record["tag"]] - lookback)
        if record["tag"] in known
        else beginning
        for record in records
    }
    if as_of <= beginning:
        raise ValueError(f"--as-of must be later than {beginning}")
    create_partitions(run.conn, days_between(min(starts.values()).date(), as_of.date()))

    batch_size = settings["sensors_per_batch"]
    names = list(starts)
    with run.timed("fetch readings by REST", f"as of {as_of:%Y-%m-%d %H:%M}") as counts:
        counts["received"] = counts["new"] = 0
        for position in range(0, len(names), batch_size):
            batch = names[position : position + batch_size]
            received, new = _load_batch(run, client, settings, batch, starts, as_of)
            counts["received"] += received
            counts["new"] += new


def _load_batch(run, client, settings, tags, starts, as_of) -> tuple[int, int]:
    """Save some sensors: their rows, queue entries and watermarks commit together."""
    rows, newest = [], {}
    for tag in tags:
        params = {
            "tag": tag,
            "start": starts[tag].isoformat(),
            "end": as_of.isoformat(),
            "as_of": as_of.isoformat(),
            "limit": settings["page_size"],
        }
        for item in client.pages("/readings", params):
            ts = _parse(item["ts"])
            day = ts.astimezone(UTC).date() if ts else as_of.date()
            rows.append((*(item[column] for column in READING_COLUMNS), day))
            if ts:
                newest[tag] = max(ts, newest.get(tag, ts))

    new = 0
    with run.conn.transaction():
        create_landing(run.conn, READING_COLUMNS)
        with run.conn.cursor().copy("COPY landing FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)
        for day in sorted({row[-1] for row in rows}):
            params = {"day": day, "source": "rest", "run_id": run.run_id}
            added = run_file(run.conn, "transform/raw_readings_from_landing.sql", params)
            if added:
                queue_day(run.conn, run.run_id, day)
            new += added
        save_watermarks(run.conn, run.run_id, newest)
    return len(rows), new


def _parse(text: str) -> datetime | None:
    """A time zone aware timestamp, or None if the text is not one."""
    try:
        ts = datetime.fromisoformat(text)
    except ValueError:
        return None
    return ts if ts.tzinfo else None


def as_of_or_now(text: str | None) -> datetime:
    if text is None:
        return datetime.now(UTC)
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=UTC)
