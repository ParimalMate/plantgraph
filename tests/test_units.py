"""Unit conversion, checked against values from physics tables, not our own formula."""

import pytest

from generator.signals import UNITS
from tests.helpers import at, bulk, make_source

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("unit", "value", "standard_unit", "expected"),
    [
        ("bar", 12.5, "bar", 12.5),
        ("psi", 100, "bar", 6.894757),
        ("degC", 21.5, "degC", 21.5),
        ("degF", 212, "degC", 100),  # water boils
        ("degF", 32, "degC", 0),  # water freezes
        ("degF", -40, "degC", -40),  # both scales meet
        ("m3/h", 80, "m3/h", 80),
        ("gpm", 100, "m3/h", 22.71247),
        ("%", 55, "%", 55),
        ("fraction", 0.55, "%", 55),
        ("mm/s", 2.8, "mm/s", 2.8),
        ("in/s", 1, "mm/s", 25.4),
    ],
)
def test_reading_is_stored_in_the_standard_unit(
    db_url, conn, tmp_path, config, unit, value, standard_unit, expected
):
    bulk(db_url, make_source(tmp_path / "s", {"23-XX-10001": [(0, value, 0)]}, unit), config)
    row = conn.execute(
        """SELECT d.ts, d.value, t.unit FROM model.datapoints AS d
           JOIN model.timeseries AS t USING (timeseries_id)"""
    ).fetchone()
    assert (row["ts"], row["unit"]) == (at(0), standard_unit)
    assert row["value"] == pytest.approx(expected, rel=1e-5, abs=1e-9)


def test_unit_list_covers_every_unit_a_source_can_send(conn):
    known = {
        r["unit"]: (r["standard_unit"], r["type_code"])
        for r in conn.execute("SELECT * FROM model.units")
    }
    for kind, (standard, other, *_) in UNITS.items():
        assert known[standard] == known[other] == (standard, kind)
