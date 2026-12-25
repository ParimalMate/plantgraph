"""Raw to model: replay, crash and re-run, late rows, and lineage."""

import shutil

import pytest

from plantgraph import build
from plantgraph.build import build_model
from plantgraph.db import start_run
from tests.helpers import at, bulk, fake_historian, incremental, load_files, one, snapshot

pytestmark = pytest.mark.integration


def test_loading_the_same_batch_three_times_changes_nothing(db_url, conn, small_data, config):
    snapshots, raw_rows = [], []
    for _ in range(3):
        bulk(db_url, small_data[0], config)
        snapshots.append(snapshot(conn))
        raw_rows.append(one(conn, "SELECT count(*) FROM raw.historian_readings"))
    assert snapshots[0] == snapshots[1] == snapshots[2]
    assert raw_rows[0] == raw_rows[1] == raw_rows[2]
    assert snapshots[0]["model.datapoints"][0] > 20_000
    assert snapshots[0]["ops.quarantine"][0] > 0


def test_every_received_row_is_either_loaded_or_quarantined(db_url, conn, small_data, config):
    bulk(db_url, small_data[0], config)
    lost = one(
        conn,
        """SELECT count(*)
           FROM raw.historian_readings AS r
           LEFT JOIN model.timeseries AS t ON t.source_tag = r.tag
           LEFT JOIN model.datapoints AS d
                  ON d.timeseries_id = t.timeseries_id AND d.ts = r.ts::timestamptz
           LEFT JOIN ops.quarantine AS q ON q.source = 'historian' AND q.raw_id = r.raw_id
           WHERE d.ts IS NULL AND q.raw_id IS NULL""",
    )
    assert lost == 0
    received = one(conn, "SELECT count(*) FROM raw.historian_readings")
    loaded = one(conn, "SELECT count(*) FROM model.datapoints")
    rejected = one(
        conn, "SELECT count(DISTINCT raw_id) FROM ops.quarantine WHERE source = 'historian'"
    )
    assert loaded + rejected == received


def test_many_small_loads_give_the_same_readings_as_one_big_load(
    db_url, conn, small_data, config, monkeypatch, postgres_server
):
    """Late rows arrive in later runs. The end result must not depend on that."""
    http = fake_historian(monkeypatch, small_data[0])
    for as_of in (at(7), at(13, 30), at(20), at(48)):
        incremental(db_url, http, config, as_of)
    in_steps = snapshot(conn)
    for table in ("model.datapoints", "ops.quarantine"):
        conn.execute(f"TRUNCATE {table}")
    conn.execute("DELETE FROM ops.incidents")
    conn.execute("INSERT INTO ops.day_queue VALUES ('2026-11-01', 1)")
    with start_run(db_url, "rebuild") as run:
        build_model(run, config)
    at_once = snapshot(conn)
    assert in_steps["model.datapoints"] == at_once["model.datapoints"]
    assert in_steps["ops.quarantine"] == at_once["ops.quarantine"]


def test_late_rows_are_loaded_marked_and_close_the_gap_they_left(
    db_url, conn, tmp_path, config, monkeypatch
):
    folder = make_source(
        tmp_path,
        # Minutes 60-79 arrive four hours late.
        {"23-PT-10001": [(m, 10 + m % 3, 240 if 60 <= m < 80 else 0) for m in range(240)]},
    )
    http = fake_historian(monkeypatch, folder)
    incremental(db_url, http, config, at(4))
    assert one(conn, "SELECT count(*) FROM model.datapoints") == 220
    gap = conn.execute("SELECT * FROM ops.incidents WHERE check_name = 'gaps'").fetchone()
    assert (gap["start_ts"], gap["end_ts"], gap["status"]) == (at(0, 59), at(1, 20), "open")

    incremental(db_url, http, config, at(12))
    assert one(conn, "SELECT count(*) FROM model.datapoints") == 240
    late = conn.execute("SELECT ts FROM model.datapoints WHERE is_late ORDER BY ts").fetchall()
    assert [r["ts"] for r in late] == [at(1, m) for m in range(20)]
    assert one(conn, "SELECT status FROM ops.incidents WHERE check_name = 'gaps'") == "resolved"


# --- Crashes ---


@pytest.mark.parametrize(
    "step", ["stage_day", "check_day", "load_day", "find_gaps", "build_reference_data"]
)
def test_crash_in_any_step_then_rerun_gives_the_normal_result(
    db_url, conn, small_data, config, monkeypatch, step
):
    real = getattr(build, step)

    def works_then_crashes(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(build, step, works_then_crashes)
    with pytest.raises(RuntimeError, match="simulated crash"), start_run(db_url, "bulk") as run:
        load_files(run, small_data[0], config)
        build_model(run, config)
    assert one(conn, "SELECT status FROM ops.run_log") == "failed"

    monkeypatch.setattr(build, step, real)
    with start_run(db_url, "rerun") as run:
        build_model(run, config)
    after_crash = snapshot(conn)

    # Rebuild everything once more, without a crash, and compare.
    bulk(db_url, small_data[0], config)
    assert snapshot(conn) == after_crash
    assert one(conn, "SELECT count(*) FROM ops.day_queue") == 0


def test_error_inside_the_load_transaction_leaves_no_partial_day(
    db_url, conn, small_data, config, monkeypatch
):
    real = build.run_file

    def fails_at_datapoints(connection, name, params=None):
        result = real(connection, name, params)
        if name == "transform/load_datapoints.sql":
            raise RuntimeError("power cut")
        return result

    monkeypatch.setattr(build, "run_file", fails_at_datapoints)
    with pytest.raises(RuntimeError, match="power cut"), start_run(db_url, "bulk") as run:
        load_files(run, small_data[0], config)
        build_model(run, config)
    assert one(conn, "SELECT count(*) FROM model.datapoints") == 0
    assert one(conn, "SELECT count(*) FROM ops.quarantine WHERE source = 'historian'") == 0
    assert one(conn, "SELECT count(*) FROM ops.day_queue") == 1, "the day is still marked as to do"


# --- Lineage ---


def test_every_curated_row_leads_back_to_its_raw_row_and_run(db_url, conn, small_data, config):
    bulk(db_url, small_data[0], config)
    assert (
        one(
            conn,
            """SELECT count(*)
               FROM model.datapoints AS d
               JOIN model.timeseries AS t USING (timeseries_id)
               WHERE NOT EXISTS (
                   SELECT 1 FROM raw.historian_readings AS r
                   JOIN ops.run_log AS l ON l.run_id = r.run_id
                   WHERE r.reading_day = '2026-11-01' AND r.tag = t.source_tag
                     AND r.ts::timestamptz = d.ts AND r.run_id = d.run_id)""",
        )
        == 0
    )
    for table in ("assets", "timeseries", "work_orders"):
        assert one(conn, f"SELECT count(*) FROM model.{table}") > 0
        assert (
            one(
                conn,
                f"""SELECT count(*) FROM model.{table} AS m
                    LEFT JOIN raw.records AS r ON r.raw_id = m.raw_id AND r.run_id = m.run_id
                    WHERE r.raw_id IS NULL""",
            )
            == 0
        )


def test_run_log_records_steps_and_counts(db_url, conn, small_data, config):
    run_id = bulk(db_url, small_data[0], config)
    steps = {
        r["step"]: r
        for r in conn.execute("SELECT * FROM ops.run_steps WHERE run_id = %s", (run_id,))
    }
    received = one(conn, "SELECT count(*) FROM raw.historian_readings")
    assert steps["copy readings to raw"]["rows_new"] == received
    assert steps["load datapoints"]["rows_new"] == one(
        conn, "SELECT count(*) FROM model.datapoints"
    )
    assert one(conn, "SELECT status FROM ops.run_log WHERE run_id = %s", run_id) == "succeeded"


# --- Reference data ---


def rejected(conn, source):
    return {
        (r["check_name"], r["key"])
        for r in conn.execute(
            """SELECT q.check_name, r.record_key AS key FROM ops.quarantine AS q
               JOIN raw.records AS r USING (raw_id) WHERE q.source = %s""",
            (source,),
        )
    }


def test_broken_assets_are_quarantined_and_the_rest_loads(
    db_url, conn, small_data, tmp_path, config
):
    folder = tmp_path / "source"
    shutil.copytree(small_data[0], folder)
    with (folder / "functional_locations.csv").open("a") as file:
        file.write("99-PT-00001,99-PA-00000,INSTRUMENT,PT,99,parent does not exist\n")
        file.write("99-PA-1,SITE-1,PIPE,PA,99,unknown level\n")
        file.write("99-PT-00002,99-PA-1,INSTRUMENT,PT,99,parent was rejected\n")
        file.write("LOOP-A,LOOP-B,AREA,,99,loop\nLOOP-B,LOOP-A,AREA,,99,loop\n")
        file.write("SITE-1,,SITE,,,second copy of the site\n")
    bulk(db_url, folder, config)
    assert rejected(conn, "functional_locations") == {
        ("referential_integrity", "99-PT-00001"),
        ("invalid_format", "99-PA-1"),
        ("referential_integrity", "99-PT-00002"),
        ("referential_integrity", "LOOP-A"),
        ("referential_integrity", "LOOP-B"),
        ("duplicates", "SITE-1"),
    }
    assert one(conn, "SELECT count(*) FROM model.assets") == 103


def test_quarantined_asset_is_released_once_its_parent_arrives(
    db_url, conn, small_data, tmp_path, config
):
    folder = tmp_path / "source"
    shutil.copytree(small_data[0], folder)
    path = folder / "functional_locations.csv"
    original = path.read_text()
    path.write_text(original + "NEW-CHILD,NEW-PARENT,SYSTEM,,99,child\n")
    bulk(db_url, folder, config)
    assert rejected(conn, "functional_locations") == {("referential_integrity", "NEW-CHILD")}

    path.write_text(
        original + "NEW-CHILD,NEW-PARENT,SYSTEM,,99,child\nNEW-PARENT,SITE-1,AREA,,99,p\n"
    )
    bulk(db_url, folder, config)
    assert rejected(conn, "functional_locations") == set()
    assert (
        one(conn, "SELECT parent_id FROM model.assets WHERE asset_id = 'NEW-CHILD'") == "NEW-PARENT"
    )


def test_bad_work_orders_are_quarantined_and_updates_are_applied(
    db_url, conn, small_data, tmp_path, config
):
    folder = tmp_path / "source"
    shutil.copytree(small_data[0], folder)
    path = folder / "work_orders.csv"
    good = "5000001,PM01,23-PT-1,23,ok,1,{},2026-11-02 10:00:00,\n"
    path.write_text(
        path.read_text()
        + good.format("OPEN")
        + "5000002,PM01,23-PT-1,23,bad date,1,OPEN,31/11/2026,\n"
        + "5000003,PM01, ,23,no tag,1,OPEN,2026-11-02 10:00:00,\n"
        + "5000001,PM01,23-PT-1,23,same number again,1,OPEN,2026-11-02 10:00:00,\n"
    )
    bulk(db_url, folder, config)
    assert rejected(conn, "work_orders") == {
        ("invalid_format", "5000002"),
        ("invalid_format", "5000003"),
        ("duplicates", "5000001"),
    }
    assert one(conn, "SELECT count(*) FROM model.work_orders") == 51

    path.write_text(path.read_text().replace(good.format("OPEN"), good.format("CLOSED")))
    bulk(db_url, folder, config)
    status = one(conn, "SELECT status FROM model.work_orders WHERE order_id = '5000001'")
    assert status == "CLOSED"
    assert one(conn, "SELECT count(*) FROM model.work_orders") == 51


# --- A tiny hand-made source ---


def make_source(folder, signals, unit="bar", day="2026-11-01"):
    """signals: {tag: [(minute, value, minutes_late), ...]}"""
    (folder / "readings").mkdir(parents=True)
    (folder / "historian_tags.csv").write_text(
        "tag,description,unit,area\n" + "".join(f"{tag},,{unit},23\n" for tag in signals)
    )
    lines = ["tag,ts,value,unit,recorded_at"]
    for tag, rows in signals.items():
        for minute, value, late in rows:
            ts, stored = at(0, minute), at(0, minute + late)
            lines.append(
                f"{tag},{ts:%Y-%m-%dT%H:%M:%SZ},{value},{unit},{stored:%Y-%m-%dT%H:%M:%SZ}"
            )
    (folder / "readings" / f"{day}.csv").write_text("\n".join(lines) + "\n")
    return folder
