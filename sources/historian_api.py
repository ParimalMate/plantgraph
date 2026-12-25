"""A stand-in for a plant historian: serves the generated readings over REST.

    HISTORIAN_DATA=data/small-42 uvicorn sources.historian_api:app --port 8001

`as_of` is the simulated clock. The server only shows rows that had arrived by
then, so late rows appear in a later request, as they would in real life.
Set FAIL_EVERY=25 to make every 25th request fail, to exercise the retries.
"""

import csv
import itertools
import os
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

app = FastAPI(title="Simulated plant historian")
request_numbers = itertools.count(1)


def data_folder() -> Path:
    return Path(os.environ["HISTORIAN_DATA"])


def maybe_fail() -> None:
    fail_every = int(os.environ.get("FAIL_EVERY", "0"))
    if fail_every and next(request_numbers) % fail_every == 0:
        raise HTTPException(503, "Simulated outage, please retry")


@lru_cache(maxsize=40)
def tag_positions(path: Path) -> dict[str, tuple[int, int]]:
    """Where each tag's block starts and ends in a day file (bytes)."""
    positions, offset = {}, 0
    with path.open("rb") as file:
        for line in file:
            tag = line.split(b",", 1)[0].decode()
            start, _ = positions.get(tag, (offset, offset))
            offset += len(line)
            positions[tag] = (start, offset)
    return positions


def read_day(tag: str, day: date) -> list[dict]:
    path = data_folder() / "readings" / f"{day}.csv"
    if not path.exists() or tag not in tag_positions(path):
        return []
    start, end = tag_positions(path)[tag]
    with path.open("rb") as file:
        file.seek(start)
        lines = file.read(end - start).decode().splitlines()
    names = ("tag", "ts", "value", "unit", "recorded_at")
    return [dict(zip(names, row, strict=True)) for row in csv.reader(lines)]


def page(rows: list, cursor: int, limit: int) -> dict:
    following = cursor + limit
    return {
        "items": rows[cursor:following],
        "next_cursor": following if following < len(rows) else None,
    }


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/tags")
def tags(cursor: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000)) -> dict:
    maybe_fail()
    with (data_folder() / "historian_tags.csv").open(newline="") as file:
        return page(list(csv.DictReader(file)), cursor, limit)


@app.get("/readings")
def readings(
    tag: str,
    start: datetime,
    end: datetime,
    as_of: datetime | None = None,
    cursor: int = Query(0, ge=0),
    limit: int = Query(1000, ge=1, le=5000),
) -> dict:
    """Readings of one tag with start <= ts < end that had arrived by `as_of`."""
    maybe_fail()
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(422, "start and end need a time zone")
    first, last = start.astimezone(UTC), end.astimezone(UTC)
    low, high = (f"{t:%Y-%m-%dT%H:%M:%SZ}" for t in (first, last))
    arrived_by = f"{as_of.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}" if as_of else "9999"

    rows, day = [], first.date()
    while day <= last.date():
        rows += [r for r in read_day(tag, day) if low <= r["ts"] < high]
        day += timedelta(days=1)
    rows = [r for r in rows if r["recorded_at"] <= arrived_by]
    rows.sort(key=lambda r: (r["ts"], r["recorded_at"]))
    return page(rows, cursor, limit)
