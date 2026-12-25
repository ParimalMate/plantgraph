"""Every endpoint against a real database: right answers, paging, and clear errors."""

import csv
import json
from datetime import datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from plantgraph import api
from plantgraph.build import build_model
from plantgraph.db import connect, start_run
from plantgraph.extract_alarms import store_messages
from tests.helpers import load_files, one

pytestmark = pytest.mark.integration
DAY = {"start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"}


@pytest.fixture(scope="module")
def api_url(postgres_server, small_data):
    """One loaded database for the whole file: the API only reads."""
    from plantgraph.config import load_config

    config = load_config()
    with connect(postgres_server) as conn:
        conn.execute("DROP DATABASE IF EXISTS api_test WITH (FORCE)")
        conn.execute("CREATE DATABASE api_test TEMPLATE template_plantgraph")
    url = postgres_server.rsplit("/", 1)[0] + "/api_test"
    with start_run(url, "load") as run:
        load_files(run, small_data[0], config)
        lines = (small_data[0] / "alarms.jsonl").read_text().splitlines()
        store_messages(run.conn, run.run_id, [("plant/alarms", line) for line in lines])
        build_model(run, config)
    return url


@pytest.fixture
def client(api_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", api_url)
    return TestClient(api.app)


@pytest.fixture
def db(api_url):
    with connect(api_url) as conn:
        yield conn


def all_pages(client, path, **params):
    items, cursor, pages = [], None, 0
    while True:
        page = client.get(path, params={**params, **({"cursor": cursor} if cursor else {})})
        assert page.status_code == 200, page.text
        items += page.json()["items"]
        cursor, pages = page.json()["next_cursor"], pages + 1
        if cursor is None:
            return items, pages


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_health_reports_a_missing_database(client, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/nothing")
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"detail": "The database is not available"}


# --- Assets ---


def test_asset(client):
    body = client.get("/assets/SITE-1").json()
    assert (body["asset_id"], body["level"], body["parent_id"]) == ("SITE-1", "site", None)


@pytest.mark.parametrize("path", ["/assets/NOPE", "/assets/NOPE/subtree", "/assets/NOPE/context"])
def test_unknown_asset_is_404(client, path):
    response = client.get(path)
    assert response.status_code == 404
    assert "NOPE" in response.json()["detail"]


def test_subtree_of_the_site_is_the_whole_register(client, small_data):
    with (small_data[0] / "functional_locations.csv").open() as file:
        expected = {row["FUNC_LOC"]: row["SUPERIOR"] or None for row in csv.DictReader(file)}
    items, _ = all_pages(client, "/assets/SITE-1/subtree")
    assert {i["asset_id"]: i["parent_id"] for i in items} == expected
    assert {i["depth"] for i in items} == {0, 1, 2, 3, 4}


def test_subtree_of_one_instrument_is_only_itself(client, db):
    leaf = one(db, "SELECT min(asset_id) FROM model.assets WHERE level = 'instrument'")
    items = client.get(f"/assets/{leaf}/subtree").json()["items"]
    assert [i["asset_id"] for i in items] == [leaf]


@pytest.mark.parametrize("limit", [1, 7, 103, 1000])
def test_subtree_pages_give_every_asset_once(client, limit):
    items, pages = all_pages(client, "/assets/SITE-1/subtree", limit=limit)
    ids = [i["asset_id"] for i in items]
    assert len(ids) == len(set(ids)) == 103
    assert pages == -(-103 // limit)


# --- Context: the reason this project exists ---


def test_context_brings_the_three_systems_together(client, db):
    """An asset that all three systems know, under three different spellings."""
    asset_id = one(
        db,
        """SELECT asset_id FROM model.relationships
           GROUP BY asset_id HAVING count(DISTINCT source_system) = 3 ORDER BY 1 LIMIT 1""",
    )
    body = client.get(f"/assets/{asset_id}/context", params={"limit": 200}).json()
    assert body["asset"]["asset_id"] == asset_id
    assert body["sensors"] and body["alarms"] and body["work_orders"]
    for name in ("sensors", "alarms", "work_orders"):
        assert {row["asset_id"] for row in body[name]} == {asset_id}
        assert all(0.8 <= row["confidence"] <= 1 for row in body[name])
    latest = one(
        db,
        "SELECT max(ts) FROM model.datapoints WHERE timeseries_id = %s",
        body["sensors"][0]["timeseries_id"],
    )
    assert datetime.fromisoformat(body["sensors"][0]["latest_ts"]) == latest


def test_context_of_the_site_includes_everything_that_is_linked(client, db):
    body = client.get("/assets/SITE-1/context", params={"limit": 200}).json()
    linked = one(db, "SELECT count(*) FROM model.relationships WHERE source_system = 'historian'")
    assert len(body["sensors"]) == linked
    times = [row["ts"] for row in body["alarms"]]
    assert times == sorted(times, reverse=True), "newest first"


def test_context_of_an_asset_without_data_is_empty_not_an_error(client, db):
    lonely = one(
        db,
        """SELECT min(asset_id) FROM model.assets AS a WHERE level = 'instrument'
           AND NOT EXISTS (SELECT 1 FROM model.relationships AS r WHERE r.asset_id = a.asset_id)""",
    )
    body = client.get(f"/assets/{lonely}/context").json()
    assert (body["sensors"], body["alarms"], body["work_orders"]) == ([], [], [])


# --- Datapoints ---


@pytest.fixture
def series(db):
    """The time series with the most readings, as (id, {minute: value})."""
    series_id = one(
        db,
        "SELECT timeseries_id FROM model.datapoints GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1",
    )
    rows = db.execute(
        "SELECT ts, value FROM model.datapoints WHERE timeseries_id = %s ORDER BY ts", (series_id,)
    )
    return series_id, {row["ts"]: row["value"] for row in rows}


@pytest.mark.parametrize("agg", ["avg", "min", "max"])
@pytest.mark.parametrize("granularity", ["1m", "1h", "1d"])
def test_aggregates_equal_a_calculation_in_python(client, series, agg, granularity):
    series_id, values = series
    cut = {"1m": 16, "1h": 13, "1d": 10}[granularity]
    groups = {}
    for ts, value in values.items():
        groups.setdefault(ts.isoformat()[:cut], []).append(value)
    calculate = {"avg": lambda v: sum(v) / len(v), "min": min, "max": max}[agg]

    items, _ = all_pages(
        client, f"/timeseries/{series_id}/datapoints", agg=agg, granularity=granularity, **DAY
    )
    assert [i["ts"][:cut] for i in items] == list(groups)
    assert [i["value"] for i in items] == pytest.approx([calculate(v) for v in groups.values()])
    assert [i["readings"] for i in items] == [len(v) for v in groups.values()]


@pytest.mark.parametrize("limit", [1, 5, 24, 100])
def test_datapoint_pages_equal_one_big_page(client, series, limit):
    path = f"/timeseries/{series[0]}/datapoints"
    whole, _ = all_pages(client, path, **DAY)
    paged, _ = all_pages(client, path, limit=limit, **DAY)
    assert paged == whole


def test_start_is_included_and_end_is_not(client, series):
    series_id, values = series
    first, second = list(values)[:2]
    body = client.get(
        f"/timeseries/{series_id}/datapoints",
        params={"start": first.isoformat(), "end": second.isoformat(), "granularity": "1m"},
    ).json()
    assert [datetime.fromisoformat(i["ts"]) for i in body["items"]] == [first]


def test_other_time_zones_are_understood(client, series):
    path = f"/timeseries/{series[0]}/datapoints"
    utc = client.get(path, params=DAY).json()
    india = {"start": "2026-11-01T05:30:00+05:30", "end": "2026-11-02T05:30:00+05:30"}
    assert client.get(path, params=india).json() == utc


def test_period_without_data_is_empty(client, series):
    period = {"start": "2020-01-01T00:00:00Z", "end": "2020-01-02T00:00:00Z"}
    body = client.get(f"/timeseries/{series[0]}/datapoints", params=period).json()
    assert body["items"] == [] and body["next_cursor"] is None


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"start": None}, 422),
        ({"start": "yesterday"}, 422),
        ({"start": "2026-11-01T00:00:00"}, 422),
        ({"end": "2026-10-01T00:00:00Z"}, 422),
        ({"end": DAY["start"]}, 422),
        ({"end": "2030-01-01T00:00:00Z"}, 422),
        ({"agg": "sum"}, 422),
        ({"agg": "avg(value); DROP TABLE model.assets"}, 422),
        ({"granularity": "5m"}, 422),
        ({"limit": 0}, 422),
        ({"limit": 1001}, 422),
        ({"cursor": "nonsense"}, 400),
        ({"cursor": api.encode_cursor("not a time")}, 400),
        ({"cursor": api.encode_cursor(1, 2, 3)}, 400),
    ],
    ids=str,
)
def test_bad_datapoint_requests_get_a_clear_error(client, series, change, status):
    params = {k: v for k, v in {**DAY, **change}.items() if v is not None}
    response = client.get(f"/timeseries/{series[0]}/datapoints", params=params)
    assert response.status_code == status
    assert response.json()["detail"]


@pytest.mark.parametrize(
    ("series_id", "status"), [("999999", 404), ("0", 422), ("abc", 422), ("99999999999", 422)]
)
def test_unknown_or_impossible_series(client, series_id, status):
    response = client.get(f"/timeseries/{series_id}/datapoints", params=DAY)
    assert response.status_code == status


# --- Search ---


def test_search_ignores_separators_and_capitals(client, db):
    asset_id = one(db, "SELECT min(asset_id) FROM model.assets WHERE level = 'instrument'")
    spellings = [asset_id, asset_id.lower(), asset_id.replace("-", ""), asset_id.replace("-", " ")]
    for text in spellings:
        found = client.get("/search", params={"q": text}).json()["items"]
        assert asset_id in [item["id"] for item in found]


def test_search_finds_sensors_with_their_asset(client, db):
    link = db.execute(
        "SELECT * FROM model.relationships WHERE source_system = 'historian' ORDER BY 1 LIMIT 1"
    ).fetchone()
    found = client.get("/search", params={"q": link["source_tag"]}).json()["items"]
    match = next(i for i in found if i["title"] == link["source_tag"])
    assert (match["kind"], match["asset_id"]) == ("timeseries", link["asset_id"])


def test_search_pages_give_every_result_once(client):
    whole, _ = all_pages(client, "/search", q="transmitter", limit=1000)
    paged, _ = all_pages(client, "/search", q="transmitter", limit=9)
    assert paged == whole
    assert len(whole) == 80


@pytest.mark.parametrize("text", ["%%", "__", "';--", "a", ""])
def test_search_needs_two_letters_or_digits(client, text):
    assert client.get("/search", params={"q": text}).status_code == 422


def test_search_text_is_never_run_as_sql(client, db):
    response = client.get("/search", params={"q": "x'; DROP TABLE model.assets; --"})
    assert response.status_code == 200 and response.json()["items"] == []
    assert one(db, "SELECT count(*) FROM model.assets") == 103


# --- Quality ---


def test_quality_summary_agrees_with_the_database(client, db):
    body = client.get("/quality/summary").json()
    assert body["datapoints_loaded"] == one(db, "SELECT count(*) FROM model.datapoints")
    assert body["late_datapoints"] == one(db, "SELECT count(*) FROM model.datapoints WHERE is_late")
    counts = {c["check_name"]: c["count"] for c in body["quarantined_rows"]}
    assert sum(counts.values()) == one(db, "SELECT count(*) FROM ops.quarantine")
    assert {"duplicates", "spikes", "stuck_values", "unit_mismatch"} <= set(counts)
    assert {"gaps", "orphan_tags"} <= {c["check_name"] for c in body["open_incidents"]}
    assert body["last_successful_run"]


# --- The API as a whole ---


@pytest.mark.parametrize(
    "statement",
    ["DELETE FROM model.datapoints", "DROP TABLE model.events", "CREATE TABLE model.x (y int)"],
)
def test_api_connection_cannot_write(client, statement):
    connections = api.database()
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        next(connections).execute(statement)
    connections.close()


def test_only_get_is_allowed(client):
    assert client.post("/assets/SITE-1").status_code == 405
    assert client.delete("/assets/SITE-1").status_code == 405


def test_openapi_documents_every_endpoint_with_examples(client):
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]) == {
        "/health",
        "/assets/{asset_id}",
        "/assets/{asset_id}/subtree",
        "/assets/{asset_id}/context",
        "/timeseries/{timeseries_id}/datapoints",
        "/search",
        "/quality/summary",
    }
    assert json.dumps(spec).count('"example') >= 8
