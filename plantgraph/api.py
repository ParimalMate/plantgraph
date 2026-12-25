"""Read-only API over the model.

    uvicorn plantgraph.api:app

Every query uses parameters, so input can never become part of the SQL text.
Lists are paged with a cursor: pass `next_cursor` from one page to get the next.
"""

import base64
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from plantgraph.config import database_url
from plantgraph.db import connect

app = FastAPI(
    title="PlantGraph",
    version="1.0",
    description="Equipment with its sensors, alarms and work orders. All data is simulated.",
)


def database() -> Iterator[psycopg.Connection]:
    """One read-only connection per request."""
    with connect(database_url(), read_only=True) as conn:
        yield conn


Database = Annotated[psycopg.Connection, Depends(database)]
Limit = Annotated[int, Query(ge=1, le=1000, description="Rows per page")]
Cursor = Annotated[str | None, Query(description="next_cursor of the previous page")]
AssetId = Annotated[str, Path(max_length=100, examples=["23-PT-92531"])]


@app.exception_handler(psycopg.OperationalError)
def database_problem(request: Request, error: psycopg.OperationalError) -> JSONResponse:
    return JSONResponse({"detail": "The database is not available"}, status_code=503)


# --- Shapes of the answers -------------------------------------------------------


def example(**values) -> ConfigDict:
    return ConfigDict(json_schema_extra={"example": values})


ASSET_EXAMPLE = {
    "asset_id": "23-PT-92531",
    "parent_id": "23-PA-92500",
    "level": "instrument",
    "type_code": "PT",
    "area": "23",
    "description": "Pressure transmitter on pump 92500",
}


class Asset(BaseModel):
    asset_id: str
    parent_id: str | None
    level: str
    type_code: str | None
    area: str | None
    description: str | None
    model_config = example(**ASSET_EXAMPLE)


class SubtreeAsset(Asset):
    depth: int
    model_config = example(**ASSET_EXAMPLE, depth=1)


class Subtree(BaseModel):
    items: list[SubtreeAsset]
    next_cursor: str | None


class Sensor(BaseModel):
    timeseries_id: int
    asset_id: str
    source_tag: str
    unit: str
    confidence: float
    latest_ts: datetime | None
    latest_value: float | None


class Alarm(BaseModel):
    event_id: str
    asset_id: str
    source_tag: str
    ts: datetime
    severity: str
    message: str | None
    confidence: float


class WorkOrder(BaseModel):
    order_id: str
    asset_id: str
    source_tag: str
    description: str | None
    status: str
    priority: int | None
    created_at: datetime
    confidence: float


class Context(BaseModel):
    asset: Asset
    sensors: list[Sensor]
    alarms: list[Alarm]
    work_orders: list[WorkOrder]


class Datapoint(BaseModel):
    ts: datetime
    value: float
    readings: int
    model_config = example(ts="2026-11-01T10:00:00Z", value=20.13, readings=60)


class Datapoints(BaseModel):
    timeseries_id: int
    source_tag: str
    unit: str
    agg: str
    granularity: str
    items: list[Datapoint]
    next_cursor: str | None


class SearchResult(BaseModel):
    kind: str
    id: str
    title: str
    asset_id: str | None
    model_config = example(kind="timeseries", id="17", title="23PT92531.PV", asset_id="23-PT-92531")


class SearchResults(BaseModel):
    items: list[SearchResult]
    next_cursor: str | None


class CheckCount(BaseModel):
    check_name: str
    count: int


class QualitySummary(BaseModel):
    datapoints_loaded: int
    late_datapoints: int
    quarantined_rows: list[CheckCount]
    open_incidents: list[CheckCount]
    tags_linked: int
    tags_in_review: int
    last_successful_run: datetime | None


# --- Cursors -----------------------------------------------------------------------


def encode_cursor(*values: Any) -> str:
    """Pack the position of the last row into an opaque text."""
    return base64.urlsafe_b64encode(json.dumps(values, default=str).encode()).decode()


def decode_cursor(cursor: str, *types: type) -> list:
    """Unpack a cursor, and check that it really is one of ours."""
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if not isinstance(values, list) or len(values) != len(types):
            raise ValueError
        if any(type(value) is not expected for value, expected in zip(values, types, strict=True)):
            raise ValueError
        return values
    except ValueError:
        raise HTTPException(400, "Invalid cursor") from None


# --- Endpoints ---------------------------------------------------------------------


@app.get("/health")
def health(db: Database) -> dict[str, str]:
    db.execute("SELECT 1")
    return {"status": "ok"}


def find_asset(db, asset_id: str) -> dict:
    asset = db.execute("SELECT * FROM model.assets WHERE asset_id = %s", (asset_id,)).fetchone()
    if asset is None:
        raise HTTPException(404, f"Asset '{asset_id}' does not exist")
    return asset


@app.get("/assets/{asset_id}")
def get_asset(asset_id: AssetId, db: Database) -> Asset:
    return find_asset(db, asset_id)


# Start at one asset and keep adding the children of what was found so far.
SUBTREE = """
    WITH RECURSIVE subtree AS (
        SELECT asset_id, 0 AS depth FROM model.assets WHERE asset_id = %(asset_id)s
        UNION ALL
        SELECT child.asset_id, subtree.depth + 1
        FROM model.assets AS child
        JOIN subtree ON child.parent_id = subtree.asset_id
    )
"""


@app.get("/assets/{asset_id}/subtree")
def get_subtree(
    asset_id: AssetId, db: Database, limit: Limit = 200, cursor: Cursor = None
) -> Subtree:
    """The asset and everything below it, level by level."""
    find_asset(db, asset_id)
    depth, last_id = decode_cursor(cursor, int, str) if cursor else (-1, "")
    rows = db.execute(
        SUBTREE
        + """SELECT a.*, s.depth
             FROM subtree AS s JOIN model.assets AS a USING (asset_id)
             WHERE (s.depth, s.asset_id) > (%(depth)s, %(last_id)s)
             ORDER BY s.depth, s.asset_id
             LIMIT %(limit)s + 1""",
        {"asset_id": asset_id, "depth": depth, "last_id": last_id, "limit": limit},
    ).fetchall()
    return {"items": rows[:limit], "next_cursor": _next(rows, limit, "depth", "asset_id")}


def _next(rows: list[dict], limit: int, *columns: str) -> str | None:
    """We always ask for one row more than the page. If it is there, there is a next page."""
    if len(rows) <= limit:
        return None
    return encode_cursor(*(rows[limit - 1][column] for column in columns))


@app.get("/assets/{asset_id}/context")
def get_context(
    asset_id: AssetId,
    db: Database,
    limit: Annotated[int, Query(ge=1, le=200, description="Newest rows per list")] = 20,
) -> Context:
    """Sensors, alarms and work orders of the asset and everything below it."""
    asset = find_asset(db, asset_id)
    params = {"asset_id": asset_id, "limit": limit}
    links = (
        SUBTREE
        + """, links AS (
            SELECT r.* FROM model.relationships AS r JOIN subtree USING (asset_id)
        )"""
    )
    sensors = db.execute(
        links
        + """SELECT t.timeseries_id, l.asset_id, t.source_tag, t.unit, l.confidence,
                    latest.ts AS latest_ts, latest.value AS latest_value
             FROM links AS l
             JOIN model.timeseries AS t USING (source_tag)
             LEFT JOIN LATERAL (
                 SELECT ts, value FROM model.datapoints AS d
                 WHERE d.timeseries_id = t.timeseries_id
                 ORDER BY ts DESC LIMIT 1
             ) AS latest ON true
             WHERE l.source_system = 'historian'
             ORDER BY l.asset_id, t.source_tag
             LIMIT %(limit)s""",
        params,
    ).fetchall()
    alarms = db.execute(
        links
        + """SELECT e.*, l.asset_id, l.confidence
             FROM links AS l JOIN model.events AS e USING (source_tag)
             WHERE l.source_system = 'alarms'
             ORDER BY e.ts DESC, e.event_id
             LIMIT %(limit)s""",
        params,
    ).fetchall()
    work_orders = db.execute(
        links
        + """SELECT w.*, l.asset_id, l.confidence
             FROM links AS l JOIN model.work_orders AS w USING (source_tag)
             WHERE l.source_system = 'work_orders'
             ORDER BY w.created_at DESC, w.order_id
             LIMIT %(limit)s""",
        params,
    ).fetchall()
    return {"asset": asset, "sensors": sensors, "alarms": alarms, "work_orders": work_orders}


class Aggregate(StrEnum):
    avg = "avg"
    min = "min"
    max = "max"


class Granularity(StrEnum):
    minute = "1m"
    hour = "1h"
    day = "1d"


BUCKETS = {"1m": timedelta(minutes=1), "1h": timedelta(hours=1), "1d": timedelta(days=1)}
MAX_PERIOD = timedelta(days=366)

# The three allowed functions are written out here; user input never reaches the SQL text.
DATAPOINTS = {
    name: f"""
        SELECT date_bin(%(bucket)s, ts, '2000-01-01 00:00+00') AS ts,
               {name}(value) AS value,
               count(*) AS readings
        FROM model.datapoints
        WHERE timeseries_id = %(timeseries_id)s AND ts >= %(start)s AND ts < %(end)s
        GROUP BY 1
        ORDER BY 1
        LIMIT %(limit)s + 1"""
    for name in ("avg", "min", "max")
}


@app.get("/timeseries/{timeseries_id}/datapoints")
def get_datapoints(
    timeseries_id: Annotated[int, Path(ge=1, le=2**31 - 1, examples=[17])],
    start: Annotated[datetime, Query(examples=["2026-11-01T00:00:00Z"])],
    end: Annotated[datetime, Query(examples=["2026-11-02T00:00:00Z"])],
    db: Database,
    agg: Aggregate = Aggregate.avg,
    granularity: Granularity = Granularity.hour,
    limit: Limit = 1000,
    cursor: Cursor = None,
) -> Datapoints:
    """Readings with start <= ts < end, combined per minute, hour or day (UTC)."""
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(422, "start and end need a time zone, e.g. 2026-11-01T00:00:00Z")
    if end <= start:
        raise HTTPException(422, "end must be later than start")
    if end - start > MAX_PERIOD:
        raise HTTPException(422, f"The period may be at most {MAX_PERIOD.days} days")
    series = db.execute(
        "SELECT * FROM model.timeseries WHERE timeseries_id = %s", (timeseries_id,)
    ).fetchone()
    if series is None:
        raise HTTPException(404, f"Time series {timeseries_id} does not exist")

    bucket = BUCKETS[granularity]
    first = start
    if cursor:
        [last_bucket] = decode_cursor(cursor, str)
        try:
            first = max(start, datetime.fromisoformat(last_bucket) + bucket)
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(400, "Invalid cursor") from None
    rows = db.execute(
        DATAPOINTS[agg],
        {
            "bucket": bucket,
            "timeseries_id": timeseries_id,
            "start": first.astimezone(UTC),
            "end": end.astimezone(UTC),
            "limit": limit,
        },
    ).fetchall()
    return {
        "timeseries_id": timeseries_id,
        "source_tag": series["source_tag"],
        "unit": series["unit"],
        "agg": agg,
        "granularity": granularity,
        "items": rows[:limit],
        "next_cursor": _next(rows, limit, "ts"),
    }


@app.get("/search")
def search(
    db: Database,
    q: Annotated[str, Query(min_length=2, max_length=100, examples=["92531"])],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> SearchResults:
    """Find assets and time series. Spaces, dashes, dots and capitals do not matter."""
    text = "".join(char for char in q.upper() if char.isalnum())
    if len(text) < 2:
        raise HTTPException(422, "q needs at least two letters or digits")
    kind, last_id = decode_cursor(cursor, str, str) if cursor else ("", "")
    rows = db.execute(
        r"""SELECT * FROM (
                SELECT 'asset' AS kind, asset_id AS id,
                       coalesce(description, asset_id) AS title, asset_id,
                       asset_id || ' ' || coalesce(description, '') AS haystack
                FROM model.assets
                UNION ALL
                SELECT 'timeseries', t.timeseries_id::text, t.source_tag, r.asset_id, t.source_tag
                FROM model.timeseries AS t
                LEFT JOIN model.relationships AS r
                       ON r.source_system = 'historian' AND r.source_tag = t.source_tag
            ) AS everything
            WHERE strpos(regexp_replace(upper(haystack), '[^[:alnum:]]', '', 'g'), %(text)s) > 0
              AND (kind, id) > (%(kind)s, %(last_id)s)
            ORDER BY kind, id
            LIMIT %(limit)s + 1""",
        {"text": text, "kind": kind, "last_id": last_id, "limit": limit},
    ).fetchall()
    return {"items": rows[:limit], "next_cursor": _next(rows, limit, "kind", "id")}


@app.get("/quality/summary")
def quality_summary(db: Database) -> QualitySummary:
    """What was loaded, what was rejected and why, and what still needs a person."""
    totals = db.execute(
        """SELECT
               (SELECT count(*) FROM model.datapoints) AS datapoints_loaded,
               (SELECT count(*) FROM model.datapoints WHERE is_late) AS late_datapoints,
               (SELECT count(*) FROM model.relationships) AS tags_linked,
               (SELECT count(*) FROM ops.match_review WHERE status = 'pending') AS tags_in_review,
               (SELECT max(finished_at) FROM ops.run_log WHERE status = 'succeeded')
                   AS last_successful_run"""
    ).fetchone()
    quarantined = db.execute(
        "SELECT check_name, count(*) FROM ops.quarantine GROUP BY 1 ORDER BY 1"
    ).fetchall()
    incidents = db.execute(
        """SELECT check_name, count(*) FROM ops.incidents
           WHERE status = 'open' GROUP BY 1 ORDER BY 1"""
    ).fetchall()
    return {**totals, "quarantined_rows": quarantined, "open_incidents": incidents}
