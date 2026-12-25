"""Source files change over time. Renames and new columns are fine, missing ones are not."""

import logging

import pytest

from plantgraph.columns import MissingColumnError, map_columns
from plantgraph.config import load_config

SPEC = load_config()["files"]["work_orders"]
NORMAL = ["ORDER_ID", "FUNC_LOC_REF", "STATUS", "CREATED_ON"]


def test_known_columns_get_our_names():
    assert map_columns("f.csv", NORMAL, SPEC) == ["order_id", "source_tag", "status", "created_at"]


def test_column_order_does_not_matter():
    assert map_columns("f.csv", NORMAL[::-1], SPEC)[-1] == "order_id"


def test_configured_rename_is_accepted():
    renamed = ["AUFNR", "TPLNR", "STATUS", "ERDAT"]
    assert map_columns("f.csv", renamed, SPEC) == map_columns("f.csv", NORMAL, SPEC)


def test_new_column_is_logged_and_kept(caplog):
    with caplog.at_level(logging.WARNING):
        names = map_columns("f.csv", [*NORMAL, "COST_CENTER"], SPEC)
    assert names[-1] == "COST_CENTER"
    assert "new column 'COST_CENTER'" in caplog.text


@pytest.mark.parametrize("missing", NORMAL)
def test_missing_required_column_names_the_file_and_the_column(missing):
    header = [column for column in NORMAL if column != missing]
    with pytest.raises(MissingColumnError) as error:
        map_columns("orders.csv", header, SPEC)
    assert "orders.csv" in str(error.value)
    assert missing in str(error.value)


def test_missing_optional_column_is_only_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        map_columns("f.csv", NORMAL, SPEC)
    assert "optional column 'priority' is missing" in caplog.text


def test_same_column_twice_is_an_error():
    with pytest.raises(MissingColumnError, match="twice"):
        map_columns("f.csv", [*NORMAL, "STATUS"], SPEC)


def test_empty_file_is_an_error():
    with pytest.raises(MissingColumnError):
        map_columns("f.csv", [], SPEC)
