"""Cleaning tags and scoring candidates. Pure functions, no database."""

import pytest

from plantgraph.config import load_config
from plantgraph.matching import Asset, Matcher, Tag, clean_tag

SETTINGS = load_config()["matching"]


def asset(asset_id):
    area, kind, number = asset_id.split("-")
    return Asset(asset_id, area, kind, number)


REGISTER = [
    asset(a)
    for a in (
        "23-PT-92531",
        "23-PT-92532",
        "23-TT-92540",
        "23-PT-44110A",
        "23-PT-44110B",
        "23-PA-92500",
        "24-LT-55012",
        # The same number in two areas
        "23-FT-61020",
        "24-FT-61020",
    )
]


@pytest.fixture
def match():
    return Matcher(REGISTER, SETTINGS).match


def linked(decision):
    return decision.candidates[0].asset_id if decision.outcome == "link" else None


# --- Cleaning ---


@pytest.mark.parametrize(
    "raw",
    [
        "23-PT-92531",
        "23PT92531",
        " 23-pt-92531 ",
        "23 pt 92531",
        "23-pt - 92531",
        "23PT92531.PV",
        "23-PT-92531_PV",
        "23-PT-92531.MEAS",
        "23pt92531.pv",
        "23_PT_92531",
        "23/PT/92531",
        "23PT9253I",  # letter I instead of one
    ],
)
def test_all_spellings_clean_to_the_same_tag(raw):
    assert clean_tag(raw, SETTINGS["suffixes"]) == Tag("23PT92531", "23", "PT", "92531")


def test_missing_area_is_recognized():
    assert clean_tag("PT-92531", SETTINGS["suffixes"]) == Tag("PT92531", "", "PT", "92531")


def test_redundant_letter_is_kept():
    assert clean_tag("23-PT-44110A.PV", SETTINGS["suffixes"]).number == "44110A"


def test_letter_o_becomes_zero_only_in_number_positions():
    tag = clean_tag("2O-PT-1O5OO", SETTINGS["suffixes"])
    assert tag == Tag("20PT10500", "20", "PT", "10500")


@pytest.mark.parametrize("raw", ["", "   ", "PUMP", "23-PT-925", "---", "äöü"])
def test_unusual_text_is_not_well_formed_and_does_not_crash(raw, match):
    assert not clean_tag(raw, SETTINGS["suffixes"]).well_formed
    assert match(raw).outcome in ("review", "orphan")


# --- Linking ---


@pytest.mark.parametrize("raw", ["23-PT-92531", "23PT92531.PV", " 23-pt-92531", "23 pt 92531"])
def test_exact_match_after_cleaning_is_certain(match, raw):
    decision = match(raw)
    assert linked(decision) == "23-PT-92531"
    assert decision.candidates[0].confidence == 1.0
    assert decision.method == "exact"


def test_equipment_is_matched_too(match):
    assert linked(match("PA-92500", "23")) == "23-PA-92500"


def test_near_identical_tags_are_told_apart(match):
    assert linked(match("23PT92532")) == "23-PT-92532"
    assert linked(match("23-PT-44110B")) == "23-PT-44110B"


def test_missing_a_or_b_goes_to_review(match):
    decision = match("23-PT-44110")
    assert decision.outcome == "review"
    assert {c.asset_id for c in decision.candidates[:2]} == {"23-PT-44110A", "23-PT-44110B"}


def test_missing_area_links_if_the_number_is_unique(match):
    decision = match("LT-55012")
    assert linked(decision) == "24-LT-55012"
    assert decision.candidates[0].confidence < 1.0


def test_same_number_in_two_areas_goes_to_review(match):
    decision = match("FT-61020")
    assert decision.outcome == "review"
    assert {c.asset_id for c in decision.candidates[:2]} == {"23-FT-61020", "24-FT-61020"}


@pytest.mark.parametrize("area", ["23", "24"])
def test_area_hint_settles_the_ambiguity(match, area):
    assert linked(match("FT-61020", area)) == f"{area}-FT-61020"


def test_area_hint_against_the_only_candidate_goes_to_review(match):
    assert match("LT-55012", "23").outcome == "review"


def test_wrong_area_hint_does_not_overrule_a_complete_tag(match):
    decision = match("23-PT-92531", "24")
    assert linked(decision) == "23-PT-92531"
    assert decision.candidates[0].confidence < 1.0


def test_unit_that_contradicts_the_tag_goes_to_review(match):
    assert match("23-PT-92531", "23", "TT").outcome == "review"


# --- Typos ---


@pytest.mark.parametrize("raw", ["24-LT-5501", "24LT5012", "4-LT-55012"])
def test_missing_digit_is_repaired(match, raw):
    decision = match(raw, "24")
    assert linked(decision) == "24-LT-55012"
    assert decision.method == "fuzzy"


def test_extra_digit_is_repaired(match):
    assert linked(match("24-LT-550122")) == "24-LT-55012"


def test_swapped_digits_are_repaired(match):
    assert linked(match("24-LT-55021")) == "24-LT-55012"


def test_wrong_area_digit_is_repaired_when_the_hint_agrees(match):
    assert linked(match("29-LT-55012", "24")) == "24-LT-55012"


def test_correctly_written_but_unknown_tag_goes_to_a_person(match):
    """Could be a typo of 55012, or a real transmitter missing in the register."""
    decision = match("24-LT-55017", "24")
    assert decision.outcome == "review"
    assert decision.candidates[0].asset_id == "24-LT-55012"


def test_tag_like_nothing_in_the_register_is_an_orphan(match):
    assert match("24-LT-78399", "24").outcome == "orphan"


def test_type_that_does_not_exist_is_an_orphan(match):
    assert match("23-XX-92531").outcome == "orphan"


def test_typo_between_two_real_tags_goes_to_review(match):
    assert match("23-PT-9253").outcome == "review"


# --- General properties ---


def test_empty_register_gives_orphans_not_errors():
    assert Matcher([], SETTINGS).match("23-PT-92531").outcome == "orphan"


def test_candidates_are_sorted_limited_and_explained(match):
    decision = match("23-PT-9253", "23")
    confidences = [c.confidence for c in decision.candidates]
    assert confidences == sorted(confidences, reverse=True)
    assert len(decision.candidates) == 3
    assert all(0 <= c.confidence <= 1 and "text" in c.why for c in decision.candidates)


def test_order_of_the_register_does_not_matter():
    tags = ["FT-61020", "23-PT-9253", "24-LT-55017", "23PT92531"]
    forward, backward = Matcher(REGISTER, SETTINGS), Matcher(REGISTER[::-1], SETTINGS)
    assert [forward.match(t) for t in tags] == [backward.match(t) for t in tags]
