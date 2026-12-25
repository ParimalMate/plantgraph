"""The two data sizes, and exactly how much of everything goes into each.

These numbers were committed BEFORE the quality checks and the matcher were
written, so the test data could not be adjusted to suit them.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    name: str
    # Asset hierarchy: site -> area -> system -> equipment -> instrument
    sites: int
    areas_per_site: int
    systems_per_area: int
    equipment_per_system: int
    instruments_per_equipment: int
    # Volumes
    sensors: int
    days: int
    alarms: int
    work_orders: int
    # Labeled tags. "references" are the distinct tag spellings used by the
    # alarm and work order systems (half each).
    references: int
    no_match_historian: int  # historian tags with no asset (orphans)
    no_match_references: int  # alarm / work order tags with no asset (orphans)
    # How the tags that DO have an asset are written, per group of tags.
    tag_formats: dict
    # Out of the "missing_area" tags, how many are truly ambiguous: the same
    # number exists in two areas and the source gives no area hint.
    ambiguous_per_group: int
    # Defects that hit a sensor's readings. Orphan tags come on top of these.
    defects: dict
    clean_sensors: int  # sensors that never get a defect
    # Harmless things that look like defects
    steady_sensors: int
    process_steps: int
    relabelled_periods: int  # unit AND value both change, so the data is right
    short_dropouts: int  # 1-3 missing minutes, normal polling jitter

    @property
    def orphans(self) -> int:
        return self.no_match_historian + self.no_match_references

    @property
    def total_defects(self) -> int:
        return sum(self.defects.values()) + self.orphans

    @property
    def nominal_readings(self) -> int:
        """Readings before defects are applied (gaps remove rows, duplicates add)."""
        return self.sensors * self.days * 1440


SMALL = Profile(
    name="small",
    sites=1,
    areas_per_site=2,
    systems_per_area=2,
    equipment_per_system=4,
    instruments_per_equipment=5,
    sensors=20,
    days=1,
    alarms=200,
    work_orders=50,
    references=20,
    no_match_historian=2,
    no_match_references=2,
    tag_formats={
        "canonical": 4,
        "no_separators": 3,
        "missing_area": 3,
        "lowercase_spaces": 3,
        "suffix": 3,
        "typo": 2,
    },
    ambiguous_per_group=1,
    defects={
        "spike": 10,
        "gap": 8,
        "stuck": 7,
        "late": 7,
        "duplicate": 7,
        "unit_mixup": 7,
    },
    clean_sensors=5,
    steady_sensors=1,
    process_steps=3,
    relabelled_periods=1,
    short_dropouts=3,
)

FULL = Profile(
    name="full",
    sites=2,
    areas_per_site=5,
    systems_per_area=4,
    equipment_per_system=10,
    instruments_per_equipment=4,
    sensors=500,
    days=30,
    alarms=20_000,
    work_orders=3_000,
    references=500,
    no_match_historian=50,
    no_match_references=50,
    tag_formats={
        "canonical": 90,
        "no_separators": 90,
        "missing_area": 75,
        "lowercase_spaces": 75,
        "suffix": 75,
        "typo": 45,
    },
    ambiguous_per_group=15,
    defects={
        "spike": 500,
        "gap": 400,
        "stuck": 400,
        "late": 400,
        "duplicate": 350,
        "unit_mixup": 350,
    },
    clean_sensors=0,
    steady_sensors=25,
    process_steps=300,
    relabelled_periods=20,
    short_dropouts=500,
)

PROFILES = {"small": SMALL, "full": FULL}
