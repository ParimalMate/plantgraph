"""Every published number must come from results/results.json."""

import json
from pathlib import Path

import pytest

from evaluation.report import percent, render, summary_rows, table, verdict

# `make evaluate` skips these: it is about to create a new results.json.
pytestmark = pytest.mark.published
ROOT = Path(__file__).parent.parent
RESULTS = ROOT / "results" / "results.json"


@pytest.fixture(scope="module")
def results():
    return json.loads(RESULTS.read_text())


def test_results_come_from_the_seed_that_was_not_used_for_tuning(results):
    assert (results["data"]["profile"], results["data"]["seed"]) == ("full", 2027)
    assert "uncommitted" not in results["environment"]["commit"]


def test_results_page_is_generated_from_the_json(results):
    assert (ROOT / "results" / "RESULTS.md").read_text() == render(results)


def test_readme_shows_exactly_the_measured_results(results):
    expected = table(["Metric", "Target", "Measured", "Target"], summary_rows(results))
    assert expected in (ROOT / "README.md").read_text()


# --- The report itself ---


def test_missed_targets_are_not_hidden(results):
    changed = json.loads(json.dumps(results))
    changed["matching"]["recall"] = 0.5
    row = next(r for r in summary_rows(changed) if r[0] == "Matching recall")
    assert row[2:] == ("50.00%", "**missed**")


def test_small_wording_helpers():
    assert percent(None) == "n/a"
    assert percent(0.98765) == "98.77%"
    assert verdict(True) == "met"
    assert verdict(None) == "n/a"
