"""Each quality check: it finds the fault, and it leaves harmless look-alikes alone."""

import random

import pytest

from tests.helpers import at, bulk, fake_historian, incremental, make_source, one

pytestmark = pytest.mark.integration
TAG = "23-PT-10001"


def normal(count=600, base=20.0, noise=0.1, decimals=3, seed=1):
    """An ordinary, slightly noisy sensor."""
    rng = random.Random(seed)
    return [round(base + rng.gauss(0, noise), decimals) for _ in range(count)]


def rows(values, start=0):
    return [(start + minute, value, 0) for minute, value in enumerate(values)]


@pytest.fixture
def marked(db_url, conn, tmp_path, config):
    """Load a signal and return the minutes that a check marked."""

    def run(check, signal, unit="bar"):
        # Assets are not needed to test readings, but the files must exist.
        folder = make_source(tmp_path / check, {TAG: signal}, unit)
        bulk(db_url, folder, config)
        found = conn.execute(
            "SELECT ts FROM ops.quarantine WHERE check_name = %s ORDER BY ts", (check,)
        )
        return [round((r["ts"] - at(0)).total_seconds() / 60) for r in found]

    return run


def test_clean_signal_triggers_nothing(db_url, conn, marked):
    assert marked("spikes", rows(normal())) == []
    assert one(conn, "SELECT count(*) FROM ops.quarantine") == 0
    assert one(conn, "SELECT count(*) FROM ops.incidents WHERE check_name <> 'orphan_tags'") == 0
    assert one(conn, "SELECT count(*) FROM model.datapoints") == 600


# --- Spikes ---


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("length", [1, 2, 3])
def test_spike_is_quarantined(marked, direction, length):
    values = normal()
    for m in range(300, 300 + length):
        values[m] += direction * 2.0  # 20 times the noise
    assert marked("spikes", rows(values)) == list(range(300, 300 + length))


def test_process_step_is_not_a_spike(marked):
    values = normal()
    values[300:450] = [v + 5 for v in values[300:450]]
    assert marked("spikes", rows(values)) == []


def test_flickering_last_digit_is_not_a_spike(marked):
    """A steady sensor that shows one decimal: 4.1 4.1 4.2 4.1 ..."""
    values = [4.2 if m % 37 == 0 else 4.1 for m in range(600)]
    assert marked("spikes", rows(values)) == []


def test_spike_is_found_across_midnight(db_url, conn, tmp_path, config):
    values = normal(2880)
    values[1439] += 3
    values[1440] += 3
    folder = tmp_path / "two_days"
    make_source(folder, {TAG: rows(values[:1440])})
    second = make_source(tmp_path / "second", {TAG: rows(values[1440:], 1440)}, day="2026-11-02")
    (second / "readings" / "2026-11-02.csv").rename(folder / "readings" / "2026-11-02.csv")
    bulk(db_url, folder, config)
    found = conn.execute("SELECT ts FROM ops.quarantine ORDER BY ts").fetchall()
    assert [r["ts"] for r in found] == [at(23, 59), at(0, day=2)]


# --- Stuck values ---


def test_stuck_sensor_is_quarantined(marked):
    values = normal()
    values[200:240] = [20.05] * 40
    assert marked("stuck_values", rows(values)) == list(range(200, 240))


def test_limit_for_stuck_is_exact(marked, config):
    limit = config["quality"]["stuck_min_readings"]
    values = normal()
    values[100 : 100 + limit - 1] = [20.05] * (limit - 1)
    values[300 : 300 + limit] = [20.06] * limit
    assert marked("stuck_values", rows(values)) == list(range(300, 300 + limit))


def test_naturally_steady_sensor_is_not_stuck(marked):
    values = [4.2 if m % 97 == 0 else 4.1 for m in range(600)]
    assert marked("stuck_values", rows(values)) == []


def test_sensor_stuck_over_midnight_is_found_on_both_days(db_url, conn, tmp_path, config):
    """Only 10 minutes before and 15 after midnight: too short for either day alone."""
    values = normal(2880)
    values[1430:1455] = [20.05] * 25
    folder = tmp_path / "two_days"
    make_source(folder, {TAG: rows(values[:1440])})
    second = make_source(tmp_path / "second", {TAG: rows(values[1440:], 1440)}, day="2026-11-02")
    (second / "readings" / "2026-11-02.csv").rename(folder / "readings" / "2026-11-02.csv")
    bulk(db_url, folder, config)
    assert one(conn, "SELECT count(*) FROM ops.quarantine WHERE check_name = 'stuck_values'") == 25


def test_day_one_is_corrected_when_day_two_shows_the_sensor_was_stuck(
    db_url, conn, tmp_path, config, monkeypatch
):
    """The same signal, but day two arrives in a later run."""
    values = normal(2880)
    values[1430:1455] = [20.05] * 25
    folder = make_source(tmp_path / "days", {TAG: rows(values[:1440])})
    second = make_source(tmp_path / "second", {TAG: rows(values[1440:], 1440)}, day="2026-11-02")
    http = fake_historian(monkeypatch, folder)
    incremental(db_url, http, config, at(24))
    assert one(conn, "SELECT count(*) FROM ops.quarantine") == 0
    assert one(conn, "SELECT count(*) FROM model.datapoints") == 1440

    (second / "readings" / "2026-11-02.csv").rename(folder / "readings" / "2026-11-02.csv")
    incremental(db_url, http, config, at(48))
    assert one(conn, "SELECT count(*) FROM ops.quarantine") == 25
    assert one(conn, "SELECT count(*) FROM model.datapoints") == 2880 - 25


# --- Unit mismatch ---


@pytest.mark.parametrize(
    ("unit", "base", "wrong"),
    [
        ("bar", 20.0, lambda v: v * 14.5038),
        ("psi", 290.0, lambda v: v / 14.5038),
        ("degC", 60.0, lambda v: v * 1.8 + 32),
        ("degF", 200.0, lambda v: (v - 32) / 1.8),
        ("m3/h", 100.0, lambda v: v * 4.40287),
        ("%", 50.0, lambda v: v / 100),
        ("mm/s", 4.0, lambda v: v / 25.4),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_value_in_the_wrong_unit_is_quarantined(marked, unit, base, wrong):
    values = normal(base=base, noise=base * 0.005, decimals=4)
    values[200:300] = [round(wrong(v), 4) for v in values[200:300]]
    assert marked("unit_mismatch", rows(values), unit) == list(range(200, 300))


def test_wrong_unit_is_not_also_reported_as_a_spike(conn, marked):
    values = normal()
    values[200:300] = [round(v * 14.5038, 3) for v in values[200:300]]
    marked("unit_mismatch", rows(values))
    assert one(conn, "SELECT count(*) FROM ops.quarantine WHERE check_name = 'spikes'") == 0


def test_correctly_labeled_other_unit_is_converted_not_rejected(db_url, conn, tmp_path, config):
    values = normal()
    folder = make_source(tmp_path / "s", {TAG: rows(values)})
    path = folder / "readings" / "2026-11-01.csv"
    lines = path.read_text().splitlines()
    for m in range(200, 300):
        tag, ts, value, _, stored = lines[m + 1].split(",")
        lines[m + 1] = f"{tag},{ts},{float(value) * 14.5038:.2f},psi,{stored}"
    path.write_text("\n".join(lines) + "\n")
    bulk(db_url, folder, config)
    assert one(conn, "SELECT count(*) FROM ops.quarantine") == 0
    loaded = [r["value"] for r in conn.execute("SELECT value FROM model.datapoints ORDER BY ts")]
    assert loaded == pytest.approx(values, abs=0.001)


def test_large_process_step_is_not_a_unit_mismatch(marked):
    values = normal()
    values[200:400] = [v * 1.25 for v in values[200:400]]
    assert marked("unit_mismatch", rows(values)) == []


# --- Duplicates ---


def test_first_arrival_wins_and_the_copy_is_quarantined(db_url, conn, tmp_path, config):
    values = normal(100)
    folder = make_source(tmp_path / "s", {TAG: rows(values)})
    with (folder / "readings" / "2026-11-01.csv").open("a") as file:
        file.write(f"{TAG},2026-11-01T00:50:00Z,99.9,bar,2026-11-01T00:53:00Z\n")  # other value
        file.write(f"{TAG},2026-11-01T01:00:00Z,{values[60]},bar,2026-11-01T01:00:00Z\n")  # exact
    bulk(db_url, folder, config)
    found = conn.execute("SELECT check_name, record FROM ops.quarantine ORDER BY ts").fetchall()
    assert [f["check_name"] for f in found] == ["duplicates", "duplicates"]
    assert found[0]["record"]["value"] == "99.9"
    kept = [r["value"] for r in conn.execute("SELECT value FROM model.datapoints ORDER BY ts")]
    assert kept == values


# --- Gaps and freshness ---


def gaps(conn):
    return [
        ((r["start_ts"] - at(0)).total_seconds() / 60, (r["end_ts"] - at(0)).total_seconds() / 60)
        for r in conn.execute(
            """SELECT start_ts, end_ts FROM ops.incidents
               WHERE check_name = 'gaps' AND status = 'open' ORDER BY start_ts"""
        )
    ]


def test_gap_is_recorded_as_an_incident_and_short_dropouts_are_not(conn, marked):
    signal = [r for r in rows(normal()) if not (100 <= r[0] < 130 or 300 <= r[0] < 303)]
    marked("gaps", signal)
    assert gaps(conn) == [(99, 130)]


def test_limit_for_gaps_is_exact(conn, marked, config):
    allowed = config["quality"]["gap_minutes"]
    # allowed - 1 missing rows mean the readings are exactly `allowed` minutes apart
    signal = [
        r
        for r in rows(normal())
        if not (100 <= r[0] < 100 + allowed - 1 or 300 <= r[0] < 300 + allowed)
    ]
    marked("gaps", signal)
    assert gaps(conn) == [(299, 300 + allowed)]


def test_quarantined_rows_do_not_count_as_a_gap(conn, marked):
    values = normal()
    values[200:240] = [20.05] * 40
    assert len(marked("stuck_values", rows(values))) == 40
    assert gaps(conn) == []


def test_gap_longer_than_a_day_is_one_incident(db_url, conn, tmp_path, config):
    values = normal(4 * 1440)
    folder = tmp_path / "days"
    make_source(folder, {TAG: rows(values[:1000])})
    late = make_source(tmp_path / "x", {TAG: rows(values[4300:5760], 4300)}, day="2026-11-04")
    lines = (late / "readings" / "2026-11-04.csv").read_text().splitlines()
    for day in ("2026-11-03", "2026-11-04"):
        part = [line for line in lines[1:] if f",{day}T" in line.split("Z")[0]]
        (folder / "readings" / f"{day}.csv").write_text("\n".join([lines[0], *part]) + "\n")
    bulk(db_url, folder, config)
    assert gaps(conn) == [(999, 4300)]


def test_silent_sensor_is_stale_until_it_sends_again(db_url, conn, tmp_path, config, monkeypatch):
    signal = [r for r in rows(normal(900)) if not 300 <= r[0] < 700]
    folder = make_source(tmp_path / "s", {TAG: signal, "23-PT-10002": rows(normal(900, seed=2))})
    http = fake_historian(monkeypatch, folder)

    def stale():
        return [
            (r["subject"], r["start_ts"], r["status"])
            for r in conn.execute("SELECT * FROM ops.incidents WHERE check_name = 'freshness'")
        ]

    incremental(db_url, http, config, at(5, 50))
    assert stale() == [], "50 minutes of silence is still allowed"
    incremental(db_url, http, config, at(10))
    assert stale() == [(TAG, at(4, 59), "open")]
    incremental(db_url, http, config, at(15))
    assert stale() == [(TAG, at(4, 59), "resolved")]
    assert gaps(conn) == [(299, 700)], "now it is a gap with a known end"


# --- Rows that cannot be read, and unknown tags ---


@pytest.mark.parametrize(
    ("line", "check"),
    [
        (f"{TAG},not a time,1,bar,2026-11-01T00:00:01Z", "invalid_format"),
        (f"{TAG},2026-11-01T20:00:00Z,abc,bar,2026-11-01T20:00:01Z", "invalid_format"),
        (f"{TAG},2026-11-01T20:00:00Z,,bar,2026-11-01T20:00:01Z", "invalid_format"),
        (f"{TAG},2026-11-01T20:00:00Z,NaN,bar,2026-11-01T20:00:01Z", "invalid_format"),
        (f"{TAG},2026-11-01T20:00:00Z,1,bar,", "invalid_format"),
        (f"{TAG},2031-01-01T00:00:00Z,1,bar,2026-11-01T20:00:01Z", "invalid_format"),
        (f"{TAG},2026-11-01T20:00:00Z,20,degC,2026-11-01T20:00:01Z", "unit_mismatch"),
        (f"{TAG},2026-11-01T20:00:00Z,20,furlong,2026-11-01T20:00:01Z", "unit_mismatch"),
        ("GHOST,2026-11-01T20:00:00Z,1,bar,2026-11-01T20:00:01Z", "referential_integrity"),
    ],
    ids=["time", "text", "empty", "nan", "no arrival", "wrong day", "wrong kind", "unknown", "tag"],
)
def test_unusable_row_is_quarantined_and_the_rest_loads(
    db_url, conn, tmp_path, config, line, check
):
    folder = make_source(tmp_path / "s", {TAG: rows(normal(100))})
    with (folder / "readings" / "2026-11-01.csv").open("a") as file:
        file.write(line + "\n")
    for _ in range(2):  # also stable when loaded again
        bulk(db_url, folder, config)
        found = conn.execute("SELECT check_name, reason, record FROM ops.quarantine").fetchall()
        assert [f["check_name"] for f in found] == [check]
        assert found[0]["reason"] and found[0]["record"]["tag"] == line.split(",")[0]
        assert one(conn, "SELECT count(*) FROM model.datapoints") == 100


def test_wrong_future_timestamp_does_not_move_the_watermark(db_url, conn, tmp_path, config):
    folder = make_source(tmp_path / "s", {TAG: rows(normal(100))})
    with (folder / "readings" / "2026-11-01.csv").open("a") as file:
        file.write(f"{TAG},2031-01-01T00:00:00Z,1,bar,2026-11-01T20:00:01Z\n")
    bulk(db_url, folder, config)
    assert one(conn, "SELECT watermark FROM ops.watermarks") == at(1, 39)
