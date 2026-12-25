"""The generator must be repeatable, and its ground truth must be true."""

import csv
import json
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from generator.assets import build_assets
from generator.build import digest_folder, generate
from generator.profiles import FULL, PROFILES, SMALL
from generator.signals import UNITS, build_sensors, plan_incidents
from generator.tags import build_labeled_tags, write_tag

# If this changes, the simulated data changed. That must be a deliberate,
# visible decision, never a side effect of tuning the pipeline.
SMALL_SEED_42_SHA256 = "f50165e4caa8a8228517b593cb8457dff4c5ca3ff8b6e3ee58ab5d26edca2f6a"


def read_csv(path):
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


def when(text):
    return datetime.fromisoformat(text)


@pytest.fixture(scope="module", params=[42, 7, 99])
def dataset(request, tmp_path_factory):
    """A small data set, for three different seeds."""
    root = tmp_path_factory.mktemp("generated")
    manifest = generate("small", request.param, root / "data", root / "truth")
    name = f"small-{request.param}"
    readings = defaultdict(list)
    for row in read_csv(root / "data" / name / "readings" / "2026-11-01.csv"):
        readings[row["tag"]].append(row)
    return {
        "manifest": manifest,
        "data": root / "data" / name,
        "truth": root / "truth" / name,
        "readings": readings,
        "incidents": read_csv(root / "truth" / name / "incidents.csv"),
        "pairs": read_csv(root / "truth" / name / "tag_pairs.csv"),
    }


def rows_during(dataset, incident):
    start, end = when(incident["start_ts"]), when(incident["end_ts"])
    rows = dataset["readings"][incident["source_tag"]]
    return [r for r in rows if start <= when(r["ts"]) < end]


def incidents_of(dataset, kind):
    found = [i for i in dataset["incidents"] if i["defect"] == kind]
    assert found, f"no {kind} incidents to test"
    return found


# --- Repeatable ---


def test_same_seed_gives_identical_files(tmp_path):
    first = generate("small", 42, tmp_path / "a", tmp_path / "truth_a")
    second = generate("small", 42, tmp_path / "b", tmp_path / "truth_b")
    assert first == second
    assert digest_folder(tmp_path / "truth_a") == digest_folder(tmp_path / "truth_b")


def test_number_of_worker_processes_does_not_change_the_data(tmp_path):
    one = generate("small", 5, tmp_path / "a", tmp_path / "ta", workers=1)
    three = generate("small", 5, tmp_path / "b", tmp_path / "tb", workers=3)
    assert one["sha256"] == three["sha256"]


def test_different_seeds_give_different_data(tmp_path):
    a = generate("small", 1, tmp_path / "a", tmp_path / "ta")
    b = generate("small", 2, tmp_path / "b", tmp_path / "tb")
    assert a["sha256"] != b["sha256"]


def test_data_has_not_changed_since_it_was_frozen(tmp_path):
    manifest = generate("small", 42, tmp_path / "data", tmp_path / "truth")
    assert manifest["sha256"] == SMALL_SEED_42_SHA256


# --- The sizes the project promises ---


def test_full_profile_sizes():
    assert FULL.nominal_readings == 21_600_000
    assert FULL.total_defects == 2_500
    assert FULL.sensors + FULL.references == 1_000
    assert (FULL.alarms, FULL.work_orders) == (20_000, 3_000)
    assert len(build_assets(FULL, 42)) >= 2_000


def test_small_profile_sizes():
    assert SMALL.nominal_readings == 28_800
    assert SMALL.total_defects == 50
    assert SMALL.sensors + SMALL.references == 40


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_labeled_tags_match_the_profile(profile):
    tags = build_labeled_tags(profile, 42, build_assets(profile, 42))
    historian = [t for t in tags if t.system == "historian"]
    references = [t for t in tags if t.system != "historian"]
    assert len(historian) == profile.sensors
    assert len(references) == profile.references
    assert len({t.tag for t in references}) == profile.references, "references must be distinct"
    assert sum(t.true_asset == "" for t in historian) == profile.no_match_historian
    assert sum(t.true_asset == "" for t in references) == profile.no_match_references
    styles = Counter(t.style for t in tags if t.true_asset)
    assert styles == {style: 2 * count for style, count in profile.tag_formats.items()}
    assert sum(t.ambiguous for t in tags) >= 2 * profile.ambiguous_per_group


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_assets_form_one_tree_per_site(profile):
    assets = build_assets(profile, 42)
    levels = {a.asset_id: a.level for a in assets}
    assert len(levels) == len(assets), "asset ids must be unique"
    parent_level = {
        "area": "site",
        "system": "area",
        "equipment": "system",
        "instrument": "equipment",
    }
    for asset in assets:
        if asset.level == "site":
            assert asset.parent_id == ""
        else:
            assert levels[asset.parent_id] == parent_level[asset.level]


def test_orphans_are_really_not_in_the_register():
    assets = build_assets(FULL, 42)
    known = {(a.type_code, a.number) for a in assets}
    ids = {a.asset_id for a in assets}
    for tag in build_labeled_tags(FULL, 42, assets):
        if tag.true_asset:
            assert tag.true_asset in ids
        else:
            assert not any(kind + number in tag.tag.upper() for kind, number in known if number)


def test_ambiguous_tags_really_fit_two_areas():
    assets = build_assets(FULL, 42)
    areas = defaultdict(set)
    for a in assets:
        areas[f"{a.type_code}-{a.number}"].add(a.area)
    ambiguous = [t for t in build_labeled_tags(FULL, 42, assets) if t.ambiguous]
    assert ambiguous
    for tag in ambiguous:
        assert len(areas[tag.tag]) == 2
        assert tag.area_hint == ""


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("canonical", "23-PT-92531"),
        ("no_separators", "23PT92531"),
        ("missing_area", "PT-92531"),
    ],
)
def test_plain_tag_formats(style, expected):
    import random

    assert write_tag(random.Random(1), style, "23", "PT", "92531") == expected


def test_messy_tag_formats():
    import random

    rng = random.Random(1)
    for _ in range(50):
        spaced = write_tag(rng, "lowercase_spaces", "23", "PT", "92531")
        assert spaced == spaced.lower() and " " in spaced
        suffixed = write_tag(rng, "suffix", "23", "PT", "92531")
        assert suffixed.endswith((".PV", "_PV", ".MEAS"))
        typo = write_tag(rng, "typo", "23", "PT", "92531")
        assert typo not in ("23-PT-92531", "23PT92531")


# --- Every labeled defect is really there ---


def test_defects_do_not_overlap_each_other():
    sensors = build_sensors(FULL, 42, build_labeled_tags(FULL, 42, build_assets(FULL, 42)))
    defects, _ = plan_incidents(FULL, 42, sensors)
    by_sensor = defaultdict(list)
    for d in defects:
        by_sensor[d.sensor].append((d.start, d.end))
        assert d.start >= 0 and d.end <= FULL.days * 1440
    for periods in by_sensor.values():
        periods.sort()
        for (_, end), (start, _) in zip(periods, periods[1:], strict=False):
            assert start - end >= 30


def test_small_profile_keeps_five_sensors_clean():
    for seed in range(10):
        sensors = build_sensors(
            SMALL, seed, build_labeled_tags(SMALL, seed, build_assets(SMALL, seed))
        )
        defects, _ = plan_incidents(SMALL, seed, sensors)
        assert len({d.sensor for d in defects}) <= SMALL.sensors - 5


def test_gap_has_no_rows(dataset):
    for incident in incidents_of(dataset, "gap"):
        assert rows_during(dataset, incident) == []


def test_stuck_rows_repeat_one_value(dataset):
    for incident in incidents_of(dataset, "stuck"):
        units = Counter((r["value"], r["unit"]) for r in rows_during(dataset, incident))
        assert len({unit for _, unit in units}) >= len(units), "more than one value per unit"


def test_late_rows_arrive_at_least_an_hour_late(dataset):
    for incident in incidents_of(dataset, "late"):
        rows = rows_during(dataset, incident)
        assert rows
        for row in rows:
            assert when(row["recorded_at"]) - when(row["ts"]) >= timedelta(hours=1)


def test_all_other_rows_arrive_within_minutes(dataset):
    # Re-sent duplicates arrive two minutes later; everything else within seconds.
    late = incidents_of(dataset, "late")
    for tag, rows in dataset["readings"].items():
        windows = [(when(i["start_ts"]), when(i["end_ts"])) for i in late if i["source_tag"] == tag]
        for row in rows:
            ts = when(row["ts"])
            if not any(start <= ts < end for start, end in windows):
                assert when(row["recorded_at"]) - ts <= timedelta(minutes=3)


def test_duplicates_are_exactly_the_labeled_ones(dataset):
    windows = defaultdict(list)
    for i in incidents_of(dataset, "duplicate"):
        windows[i["source_tag"]].append((when(i["start_ts"]), when(i["end_ts"])))
    for tag, rows in dataset["readings"].items():
        for ts, count in Counter(r["ts"] for r in rows).items():
            labeled = any(start <= when(ts) < end for start, end in windows[tag])
            assert count == (2 if labeled else 1)


def test_unit_mixup_changes_the_value_but_not_the_label(dataset):
    tags = {r["tag"]: r["unit"] for r in read_csv(dataset["data"] / "historian_tags.csv")}
    pairs = {frozenset(u[:2]) for u in UNITS.values()}
    for incident in incidents_of(dataset, "unit_mixup"):
        rows = dataset["readings"][incident["source_tag"]]
        inside = sorted(float(r["value"]) for r in rows_during(dataset, incident))
        everything = sorted(float(r["value"]) for r in rows)
        middle_inside = inside[len(inside) // 2]
        middle_all = everything[len(everything) // 2]
        ratio = max(middle_inside, middle_all) / min(middle_inside, middle_all)
        assert ratio > 1.5, "values should be clearly in the wrong unit"
        assert any(tags[incident["source_tag"]] in pair for pair in pairs)


def test_spikes_are_short(dataset):
    for incident in incidents_of(dataset, "spike"):
        assert 1 <= len(rows_during(dataset, incident)) <= 3


# --- No answers leak into the data the pipeline can see ---


def test_truth_is_stored_apart_from_the_data(dataset):
    names = {p.name for p in dataset["data"].rglob("*") if p.is_file()}
    assert names == {
        "functional_locations.csv",
        "work_orders.csv",
        "historian_tags.csv",
        "alarms.jsonl",
        "manifest.json",
        "2026-11-01.csv",
    }
    manifest = json.loads((dataset["data"] / "manifest.json").read_text())
    assert not {"defects", "incidents", "pairs"} & set(manifest)
    columns = set(read_csv(dataset["data"] / "historian_tags.csv")[0])
    assert columns == {"tag", "description", "unit", "area"}


def test_manifest_counts_the_rows_that_were_written(dataset):
    assert dataset["manifest"]["actual_readings"] == sum(map(len, dataset["readings"].values()))


def test_steady_sensor_repeats_its_value_without_being_stuck():
    """The harmless look-alike for the stuck check has to exist."""
    calm = replace(SMALL, defects={}, steady_sensors=3)
    tags = build_labeled_tags(calm, 42, build_assets(calm, 42))
    sensors = [s for s in build_sensors(calm, 42, tags) if s.steady]
    assert len(sensors) == 3
    assert all(s.noise < 10**-s.decimals / 2 for s in sensors)
