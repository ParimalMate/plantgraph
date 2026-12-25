"""The scoring itself, on tiny examples whose right answer is obvious."""

from datetime import UTC, date, datetime, timedelta

import pytest

from evaluation.detection import is_detected, minutes, score_detection, score_false_alarms
from evaluation.matching import score_matching

START = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)


def incident(defect="stuck", start=START, length=10, tag="A"):
    return {
        "defect": defect,
        "source_system": "historian",
        "source_tag": tag,
        "start_ts": start,
        "end_ts": start + timedelta(minutes=length),
    }


def marks(check, count, tag="A", start=START):
    return {(check, tag): set(minutes(start, start + timedelta(minutes=count)))}


# --- Detection ---


@pytest.mark.parametrize(("marked", "detected"), [(0, False), (4, False), (5, True), (10, True)])
def test_half_of_the_minutes_must_be_marked(marked, detected):
    assert is_detected(incident(), marks("stuck_values", marked), set()) is detected


def test_the_wrong_check_does_not_count():
    assert not is_detected(incident("stuck"), marks("spikes", 10), set())


def test_the_wrong_sensor_or_time_does_not_count():
    assert not is_detected(incident(), marks("stuck_values", 10, tag="B"), set())
    later = START + timedelta(hours=1)
    assert not is_detected(incident(), marks("stuck_values", 10, start=later), set())


def test_orphans_are_compared_by_system_and_tag():
    orphan = {**incident("orphan_tag"), "start_ts": None, "end_ts": None}
    assert is_detected(orphan, {}, {("historian", "A")})
    assert not is_detected(orphan, {}, {("alarms", "A")})


def test_detection_rate_overall_and_by_type():
    incidents = [incident("stuck"), incident("stuck", tag="B"), incident("gap")]
    score = score_detection(incidents, marks("stuck_values", 10), set())
    assert (score["injected"], score["detected"]) == (3, 1)
    assert score["rate"] == pytest.approx(1 / 3)
    assert score["by_type"]["stuck"]["rate"] == 0.5
    assert score["by_type"]["gap"]["rate"] == 0


# --- False alarms ---

DAYS = [date(2026, 11, 1), date(2026, 11, 2)]


def test_mark_on_a_clean_day_is_a_false_alarm():
    score = score_false_alarms([], marks("spikes", 3), ["A", "B"], DAYS)
    assert (score["clean_sensor_days"], score["wrongly_flagged"], score["rate"]) == (4, 1, 0.25)
    assert score["by_check"] == {"spikes": 1}


def test_mark_on_a_day_with_a_defect_is_not_a_false_alarm():
    score = score_false_alarms([incident()], marks("spikes", 3), ["A", "B"], DAYS)
    assert (score["clean_sensor_days"], score["wrongly_flagged"]) == (3, 0)


def test_defect_over_midnight_makes_both_days_unclean():
    late = incident(start=datetime(2026, 11, 1, 23, 55, tzinfo=UTC))
    assert score_false_alarms([late], {}, ["A"], DAYS)["clean_sensor_days"] == 0


def test_defect_that_ends_exactly_at_midnight_leaves_the_next_day_clean():
    late = incident(start=datetime(2026, 11, 1, 23, 50, tzinfo=UTC))
    assert score_false_alarms([late], {}, ["A"], DAYS)["clean_sensor_days"] == 1


def test_one_day_with_many_marks_counts_once():
    both = marks("spikes", 50) | marks("stuck_values", 50)
    assert score_false_alarms([], both, ["A"], DAYS)["wrongly_flagged"] == 1


def test_no_clean_days_gives_no_rate_instead_of_an_error():
    score = score_false_alarms([incident()], {}, ["A"], DAYS[:1])
    assert score["rate"] is None


# --- Matching ---


def pair(tag, asset, style="canonical"):
    return {"source_system": "alarms", "source_tag": tag, "true_asset": asset, "style": style}


def test_precision_and_recall():
    pairs = [pair("a", "X"), pair("b", "Y"), pair("c", "Z"), pair("d", "W"), pair("e", "")]
    links = {("alarms", "a"): "X", ("alarms", "b"): "WRONG", ("alarms", "e"): "X"}
    score = score_matching(pairs, links, {("alarms", "c")})
    assert score["precision"] == pytest.approx(1 / 3), "wrong asset and orphan both count"
    assert score["recall"] == pytest.approx(1 / 4), "review and no answer count as missed"
    assert score["review_queue"] == 1


def test_leaving_an_orphan_alone_is_right():
    score = score_matching([pair("a", "X"), pair("e", "")], {("alarms", "a"): "X"}, set())
    assert (score["precision"], score["recall"]) == (1.0, 1.0)


def test_no_links_at_all_has_no_precision():
    score = score_matching([pair("a", "X")], {}, set())
    assert score["precision"] is None
    assert score["recall"] == 0
