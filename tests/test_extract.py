"""Loading raw data: nothing lost, nothing twice, and a crash leaves no half-done work."""

import csv
import shutil

import pytest

from plantgraph.columns import MissingColumnError
from plantgraph.db import start_run
from plantgraph.extract_files import load_csv, load_reading_files
from plantgraph.extract_historian import HistorianClient, load_new_readings
from tests.helpers import at, fake_historian, incremental, one

pytestmark = pytest.mark.integration


def csv_rows(path):
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


def write_readings(folder, rows, day="2026-11-01", header="tag,ts,value,unit,recorded_at"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.csv").write_text("\n".join([header, *rows]) + "\n")
    return folder


# --- Files ---


def test_every_row_of_a_reading_file_reaches_raw_unchanged(db_url, conn, small_data, config):
    folder = small_data[0] / "readings"
    with start_run(db_url, "test") as run:
        load_reading_files(run, folder, config["files"]["readings"], workers=2)
    expected = sorted(tuple(r.values()) for r in csv_rows(folder / "2026-11-01.csv"))
    actual = sorted(
        tuple(r.values())
        for r in conn.execute(
            "SELECT tag, ts, value, unit, recorded_at FROM raw.historian_readings"
        )
    )
    assert actual == expected


def test_loading_the_same_file_again_adds_nothing(db_url, conn, small_data, config):
    for _ in range(3):
        with start_run(db_url, "test") as run:
            load_reading_files(run, small_data[0] / "readings", config["files"]["readings"], 2)
    in_file = len(csv_rows(small_data[0] / "readings" / "2026-11-01.csv"))
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == in_file
    assert one(conn, "SELECT count(DISTINCT run_id) FROM raw.historian_readings") == 1


def test_identical_rows_in_one_file_are_both_kept_for_the_duplicate_check(
    db_url, conn, tmp_path, config
):
    row = "A,2026-11-01T00:00:00Z,1,bar,2026-11-01T00:00:01Z"
    folder = write_readings(tmp_path / "r", [row, row])
    for _ in range(2):
        with start_run(db_url, "test") as run:
            load_reading_files(run, folder, config["files"]["readings"], 1)
    copies = conn.execute("SELECT copy_no FROM raw.historian_readings ORDER BY 1").fetchall()
    assert [c["copy_no"] for c in copies] == [1, 2]


def test_empty_values_do_not_break_replay(db_url, conn, tmp_path, config):
    folder = write_readings(tmp_path / "r", ["A,2026-11-01T00:00:00Z,,bar,2026-11-01T00:00:01Z"])
    for _ in range(2):
        with start_run(db_url, "test") as run:
            load_reading_files(run, folder, config["files"]["readings"], 1)
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == 1


def test_reading_file_without_a_required_column_fails_and_stores_nothing(
    db_url, conn, tmp_path, config
):
    folder = write_readings(tmp_path / "r", ["A,x,1,bar"], header="tag,ts,value,unit")
    with (
        pytest.raises(MissingColumnError, match="recorded_at"),
        start_run(db_url, "test") as run,
    ):
        load_reading_files(run, folder, config["files"]["readings"], 1)
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == 0
    assert one(conn, "SELECT count(*) FROM ops.day_queue") == 0
    last = conn.execute("SELECT status, message FROM ops.run_log").fetchone()
    assert last["status"] == "failed" and "recorded_at" in last["message"]


def test_reading_file_with_new_and_renamed_columns_loads(db_url, conn, tmp_path, config):
    folder = write_readings(
        tmp_path / "r",
        ["good,A,2026-11-01T00:00:00Z,1,bar,2026-11-01T00:00:01Z"],
        header="quality,tag,timestamp,value,unit,recorded_at",
    )
    with start_run(db_url, "test") as run:
        load_reading_files(run, folder, config["files"]["readings"], 1)
    row = conn.execute("SELECT tag, ts, value FROM raw.historian_readings").fetchone()
    assert row == {"tag": "A", "ts": "2026-11-01T00:00:00Z", "value": "1"}


def test_one_broken_file_does_not_undo_the_other_days(db_url, conn, tmp_path, config):
    good = "A,2026-11-0{}T00:00:00Z,1,bar,2026-11-01T00:00:01Z"
    folder = tmp_path / "r"
    write_readings(folder, [good.format(1)], "2026-11-01")
    write_readings(folder, ["only,three,columns"], "2026-11-02")
    write_readings(folder, [good.format(3)], "2026-11-03")
    with pytest.raises(Exception, match="missing data"), start_run(db_url, "test") as run:
        load_reading_files(run, folder, config["files"]["readings"], 2)
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == 2
    assert one(conn, "SELECT count(*) FROM ops.watermarks") == 0, "watermarks must wait"

    write_readings(folder, [good.format(2)], "2026-11-02")
    with start_run(db_url, "test") as run:
        load_reading_files(run, folder, config["files"]["readings"], 2)
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == 3
    assert one(conn, "SELECT watermark FROM ops.watermarks") == at(0, day=3)


# --- SAP-style files ---


def load(db_url, path, source, config):
    with start_run(db_url, "test") as run:
        return load_csv(run, path, source, config["files"][source])


def test_csv_replay_adds_nothing_and_a_change_adds_a_version(
    db_url, conn, small_data, tmp_path, config
):
    path = tmp_path / "work_orders.csv"
    shutil.copy(small_data[0] / "work_orders.csv", path)
    assert load(db_url, path, "work_orders", config) == 50
    assert load(db_url, path, "work_orders", config) == 0

    original = path.read_text()
    path.write_text(original.replace("OPEN", "CLOSED", 1))
    assert load(db_url, path, "work_orders", config) == 1
    path.write_text(original)
    assert load(db_url, path, "work_orders", config) == 1, "changing back is also a change"


def test_new_csv_column_is_kept_in_raw(db_url, conn, tmp_path, config):
    path = tmp_path / "w.csv"
    path.write_text("AUFNR,TPLNR,STATUS,ERDAT,COST\n1,PT-1,OPEN,2026-11-01,950\n")
    assert load(db_url, path, "work_orders", config) == 1
    record = one(conn, "SELECT record FROM raw.records")
    assert record["COST"] == "950"
    assert record["order_id"] == "1", "renamed columns get our name"


def test_csv_line_with_missing_values_says_which_line(db_url, tmp_path, config):
    path = tmp_path / "w.csv"
    path.write_text("ORDER_ID,FUNC_LOC_REF,STATUS,CREATED_ON\n1,PT-1,OPEN,2026-11-01\n2,PT-2\n")
    with pytest.raises(ValueError, match="line 3"):
        load(db_url, path, "work_orders", config)


def test_excel_byte_order_mark_is_accepted(db_url, tmp_path, config):
    path = tmp_path / "w.csv"
    path.write_text(
        "ORDER_ID,FUNC_LOC_REF,STATUS,CREATED_ON\n1,PT-1,OPEN,2026-11-01\n", encoding="utf-8-sig"
    )
    assert load(db_url, path, "work_orders", config) == 1


# --- REST ---


def test_incremental_runs_load_only_new_and_late_rows(
    db_url, conn, small_data, config, monkeypatch
):
    http = fake_historian(monkeypatch, small_data[0])
    everything = csv_rows(small_data[0] / "readings" / "2026-11-01.csv")

    def arrived(as_of):
        limit = f"{as_of:%Y-%m-%dT%H:%M:%SZ}"
        return sum(r["ts"] < limit and r["recorded_at"] <= limit for r in everything)

    totals = []
    for as_of in (at(12), at(18), at(48), at(48)):
        incremental(db_url, http, config, as_of, build=False)
        totals.append(one(conn, "SELECT count(*) FROM raw.historian_readings"))
        assert totals[-1] == arrived(as_of), "exactly what had arrived, nothing twice"
    assert totals[3] == totals[2], "the last run had nothing new to load"

    late_first_seen = one(
        conn,
        """SELECT count(*) FROM raw.historian_readings
           WHERE ts < '2026-11-01T12:00' AND recorded_at > '2026-11-01T12:00:00Z' AND run_id > 1""",
    )
    assert late_first_seen > 0, "this data set must contain late rows for the test to mean much"


def test_rest_and_files_deliver_the_same_rows(db_url, conn, small_data, config, monkeypatch):
    with start_run(db_url, "test") as run:
        load_reading_files(run, small_data[0] / "readings", config["files"]["readings"], 2)
    before = one(conn, "SELECT count(*) FROM raw.historian_readings")
    incremental(db_url, fake_historian(monkeypatch, small_data[0]), config, at(48), build=False)
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == before


def test_server_errors_do_not_lose_rows(db_url, conn, small_data, config, monkeypatch):
    http = fake_historian(monkeypatch, small_data[0], fail_every=3)
    incremental(db_url, http, config, at(48), build=False)
    in_file = len(csv_rows(small_data[0] / "readings" / "2026-11-01.csv"))
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == in_file


def test_each_sensor_has_its_own_watermark(db_url, conn, small_data, config, monkeypatch):
    incremental(db_url, fake_historian(monkeypatch, small_data[0]), config, at(12), build=False)
    expected = {}
    for row in csv_rows(small_data[0] / "readings" / "2026-11-01.csv"):
        if row["ts"] < "2026-11-01T12" and row["recorded_at"] <= "2026-11-01T12:00:00Z":
            expected[row["tag"]] = max(row["ts"], expected.get(row["tag"], ""))
    actual = {
        r["source_key"]: f"{r['watermark']:%Y-%m-%dT%H:%M:%SZ}"
        for r in conn.execute("SELECT * FROM ops.watermarks")
    }
    assert actual == expected


def test_crash_between_batches_keeps_watermarks_and_rows_together(
    db_url, conn, small_data, config, monkeypatch
):
    """The historian dies halfway. Saved sensors stay, the others start over."""
    config["historian"]["sensors_per_batch"] = 4
    http = fake_historian(monkeypatch, small_data[0])
    calls = {"n": 0}
    real_get = http.get

    def dies_halfway(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] > 12:
            raise KeyboardInterrupt  # like pressing Ctrl+C
        return real_get(*args, **kwargs)

    monkeypatch.setattr(http, "get", dies_halfway)
    with pytest.raises(KeyboardInterrupt), start_run(db_url, "test") as run:
        client = HistorianClient(http, config["historian"])
        load_new_readings(run, client, config, at(48))

    with_rows = {r["tag"] for r in conn.execute("SELECT DISTINCT tag FROM raw.historian_readings")}
    with_mark = {r["source_key"] for r in conn.execute("SELECT source_key FROM ops.watermarks")}
    assert with_rows == with_mark
    assert 0 < len(with_rows) < 20, "the crash must happen in the middle"
    assert one(conn, "SELECT status FROM ops.run_log") == "failed"

    monkeypatch.setattr(http, "get", real_get)
    incremental(db_url, http, config, at(48), build=False)
    in_file = len(csv_rows(small_data[0] / "readings" / "2026-11-01.csv"))
    assert one(conn, "SELECT count(*) FROM raw.historian_readings") == in_file


def test_watermark_never_moves_back(db_url, conn, small_data, config, monkeypatch):
    http = fake_historian(monkeypatch, small_data[0])
    incremental(db_url, http, config, at(18), build=False)
    before = conn.execute("SELECT source_key, watermark FROM ops.watermarks ORDER BY 1").fetchall()
    incremental(db_url, http, config, at(6), build=False)
    after = conn.execute("SELECT source_key, watermark FROM ops.watermarks ORDER BY 1").fetchall()
    assert after == before


def test_only_one_run_at_a_time(db_url):
    with (
        start_run(db_url, "first"),
        pytest.raises(RuntimeError, match="in progress"),
        start_run(db_url, "second"),
    ):
        pass


def test_a_run_whose_process_died_is_marked_failed_by_the_next(db_url, conn):
    conn.execute("INSERT INTO ops.run_log (command) VALUES ('died without a word')")
    with start_run(db_url, "next"):
        pass
    statuses = [r["status"] for r in conn.execute("SELECT status FROM ops.run_log ORDER BY run_id")]
    assert statuses == ["failed", "succeeded"]
