"""The measuring tools themselves, on the small data set."""

import json

import pytest

from evaluation.__main__ import compare
from evaluation.benchmark import run_benchmark
from evaluation.replay import fingerprint
from evaluation.report import render, write_report
from plantgraph.db import start_run
from tests.helpers import bulk, one

pytestmark = pytest.mark.integration


@pytest.fixture
def loaded(db_url, small_data, config):
    bulk(db_url, small_data[0], config)
    return db_url


def fingerprint_of(url):
    with start_run(url, "fingerprint") as run:
        return fingerprint(run)


def test_all_designs_give_the_same_answer_and_leave_nothing_behind(loaded, conn):
    before = one(conn, "SELECT count(*) FROM model.datapoints")
    benchmark = run_benchmark(conn, log=lambda text: None)
    designs = benchmark["designs"]
    assert list(designs) == ["a_plain", "b_partitions", "c_brin", "d_btree", "e_btree_by_time"]
    assert {d["all_days"]["rows_returned"] for d in designs.values()} == {24}
    for design in designs.values():
        assert design["table_mb"] > 0
        assert design["all_days"]["min_ms"] <= design["all_days"]["median_ms"]
        assert any("Buffers" in line for line in design["all_days"]["plan"])
    assert designs["a_plain"]["index_mb"] == designs["b_partitions"]["index_mb"] == 0
    assert designs["c_brin"]["index_mb"] > 0 and designs["d_btree"]["index_mb"] > 0
    assert one(conn, "SELECT to_regnamespace('bench') IS NULL")
    assert one(conn, "SELECT count(*) FROM model.datapoints") == before


@pytest.mark.parametrize(
    ("change", "table"),
    [
        (
            "UPDATE model.datapoints SET value = value + 0.001 WHERE ts = '2026-11-01 10:00+00'",
            "model.datapoints",
        ),
        ("DELETE FROM model.datapoints WHERE ts = '2026-11-01 10:00+00'", "model.datapoints"),
        ("UPDATE ops.quarantine SET reason = 'x' WHERE quarantine_id = 1", "ops.quarantine"),
        (
            "UPDATE model.work_orders SET status = 'LOST' WHERE order_id = '4000001'",
            "model.work_orders",
        ),
    ],
)
def test_fingerprint_notices_a_small_change(loaded, conn, change, table):
    before = fingerprint_of(loaded)
    assert fingerprint_of(loaded) == before
    if "quarantine" in change:
        change = "UPDATE ops.quarantine SET reason = 'x'"
    assert conn.execute(change).rowcount > 0
    replay = compare([before, fingerprint_of(loaded)])
    assert not replay["identical"]
    assert [name for name, t in replay["tables"].items() if not t["identical"]] == [table]


def test_report_can_be_written_and_read_back(tmp_path):
    """A complete, made-up result: every part of the page must render."""
    results = {
        "created_at": "now",
        "environment": {
            "commit": "abc",
            "host": "a computer",
            "docker_cpus": 1,
            "docker_memory_gb": 1,
            "python": "3",
            "postgres": "16",
            "postgres_settings": {"jit": "on"},
        },
        "data": {"profile": "small", "seed": 42, "sha256": "f", "nominal_readings": 10},
        "matching": {
            "labeled_pairs": 4,
            "pairs_with_asset": 3,
            "linked": 2,
            "linked_correctly": 2,
            "precision": 1.0,
            "recall": 2 / 3,
            "review_queue": 1,
            "ambiguous_pairs": 1,
            "highest_possible_recall": 2 / 3,
            "by_tag_format": {"typo": {"correct": 2, "review": 1}},
        },
        "detection": {
            "injected": 2,
            "detected": 1,
            "rate": 0.5,
            "by_type": {"gap": {"injected": 2, "detected": 1, "rate": 0.5}},
            "missed_stuck_on_steady_sensors": 0,
            "missed_orphans_in_review": 0,
        },
        "false_alarms": {
            "clean_sensor_days": 0,
            "wrongly_flagged": 0,
            "rate": None,
            "by_check": {},
        },
        "bulk_load": {
            "readings": 9,
            "datapoints": 8,
            "copy_seconds": 1,
            "insert_seconds": 1,
            "copy_plus_insert_seconds": 2,
            "other_seconds": 1,
            "total_seconds": 3,
            "workers": 1,
        },
        "replay": {
            "loads": 3,
            "identical": False,
            "tables": {"model.events": {"rows": 0, "checksum": None, "identical": True}},
        },
        "benchmark": None,
        "tests": None,
    }
    write_report(results, tmp_path)
    page = (tmp_path / "RESULTS.md").read_text()
    assert page == render(json.loads((tmp_path / "results.json").read_text()))
    assert "DIFFERENT" in page and "**missed**" in page, "problems must be easy to see"
    assert "tuning run" in page
