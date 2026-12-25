"""Write asset tags the messy way that real source systems do.

Every spelling is labeled with its true asset, or with "" for no match.
"""

import random
from dataclasses import dataclass

SUFFIXES = [".PV", "_PV", ".MEAS"]
SHARE_AREA_HINT_BLANK = 0.28
SHARE_AREA_HINT_WRONG = 0.02
SHARE_NEAR_ORPHANS = 0.3  # orphans that are one digit away from a real tag


@dataclass(frozen=True)
class LabeledTag:
    system: str  # historian, alarms, work_orders
    tag: str  # the text exactly as the source system writes it
    area_hint: str  # separate area field in the source, may be blank or wrong
    type_code: str
    true_asset: str  # "" means no match
    style: str  # tag format, or "orphan_near" / "orphan_far"
    ambiguous: bool = False


def write_tag(rng, style: str, area: str, kind: str, number: str) -> str:
    canonical = f"{area}-{kind}-{number}"
    compact = f"{area}{kind}{number}"
    if style == "canonical":
        return canonical
    if style == "no_separators":
        return compact
    if style == "missing_area":
        return f"{kind}-{number}"
    if style == "lowercase_spaces":
        return rng.choice(
            [
                f" {canonical.lower()}",
                f"{canonical.lower()} ",
                f"{area} {kind.lower()} {number.lower()}",
                f"{area}-{kind.lower()} - {number.lower()}",
            ]
        )
    if style == "suffix":
        return rng.choice([canonical, compact]) + rng.choice(SUFFIXES)
    if style == "typo":
        return _add_typo(rng, rng.choice([canonical, compact]))
    raise ValueError(f"unknown tag style {style!r}")


def _add_typo(rng, text: str) -> str:
    """Make one small typing mistake. It may accidentally spell another real tag."""
    digits = [i for i, char in enumerate(text) if char.isdigit()]
    swappable = [i for i in digits if i + 1 in digits and text[i] != text[i + 1]]
    kinds = ["substitute", "drop"]
    if swappable:
        kinds.append("swap")
    if "0" in text or "1" in text:
        kinds.append("lookalike")

    kind = rng.choice(kinds)
    if kind == "substitute":
        i = rng.choice(digits)
        return text[:i] + rng.choice([d for d in "0123456789" if d != text[i]]) + text[i + 1 :]
    if kind == "drop":
        i = rng.choice(digits)
        return text[:i] + text[i + 1 :]
    if kind == "swap":
        i = rng.choice(swappable)
        return text[:i] + text[i + 1] + text[i] + text[i + 2 :]
    i = rng.choice([i for i, char in enumerate(text) if char in "01"])
    return text[:i] + {"0": "O", "1": "I"}[text[i]] + text[i + 1 :]


def _area_hint(rng, area: str, all_areas: list[str]) -> str:
    roll = rng.random()
    if roll < SHARE_AREA_HINT_BLANK:
        return ""
    if roll < SHARE_AREA_HINT_BLANK + SHARE_AREA_HINT_WRONG:
        return rng.choice([a for a in all_areas if a != area])
    return area


def build_labeled_tags(profile, seed: int, assets) -> list[LabeledTag]:
    rng = random.Random(f"{seed}:tags")
    instruments = [a for a in assets if a.level == "instrument"]
    equipment = [a for a in assets if a.level == "equipment"]

    # Historian: each sensor belongs to a different instrument.
    historian = _tag_group(
        rng,
        profile,
        assets,
        pick=lambda: ("historian", rng.choice(instruments)),
        no_match=profile.no_match_historian,
        orphan_systems=["historian"],
        one_tag_per_asset=True,
    )

    # Alarms and work orders mostly talk about instruments that have sensors.
    by_id = {a.asset_id: a for a in assets}
    with_sensor = [by_id[t.true_asset] for t in historian if t.true_asset]

    def pick_reference():
        if rng.random() < 0.5:
            return "alarms", rng.choice(with_sensor if rng.random() < 0.7 else instruments)
        return "work_orders", rng.choice(with_sensor if rng.random() < 0.5 else equipment)

    references = _tag_group(
        rng,
        profile,
        assets,
        pick=pick_reference,
        no_match=profile.no_match_references,
        orphan_systems=["alarms", "work_orders"],
        one_tag_per_asset=False,
    )
    return historian + references


def _tag_group(rng, profile, assets, pick, no_match, orphan_systems, one_tag_per_asset):
    tagged = [a for a in assets if a.level in ("equipment", "instrument")]
    all_areas = sorted({a.area for a in tagged})
    registered = {(a.type_code, a.number) for a in tagged}
    areas_per_number = {}
    for a in tagged:
        areas_per_number.setdefault((a.type_code, a.number), set()).add(a.area)

    result, used_texts, used_assets = [], set(), set()

    def add(system, text, hint, kind, true_asset, style, ambiguous=False) -> bool:
        if text in used_texts or (one_tag_per_asset and true_asset in used_assets):
            return False
        used_texts.add(text)
        if true_asset:
            used_assets.add(true_asset)
        result.append(LabeledTag(system, text, hint, kind, true_asset, style, ambiguous))
        return True

    # 1. Tags that have an asset, in each of the six formats
    for style, wanted in profile.tag_formats.items():
        ambiguous_left = profile.ambiguous_per_group if style == "missing_area" else 0
        added = 0
        while added < wanted:
            system, asset = pick()
            is_twin = len(areas_per_number[(asset.type_code, asset.number)]) > 1
            if ambiguous_left and not is_twin:
                continue
            text = write_tag(rng, style, asset.area, asset.type_code, asset.number)
            hint = "" if ambiguous_left else _area_hint(rng, asset.area, all_areas)
            ambiguous = style == "missing_area" and is_twin and hint == ""
            if add(system, text, hint, asset.type_code, asset.asset_id, style, ambiguous):
                added += 1
                ambiguous_left = max(0, ambiguous_left - 1)

    # 2. Orphans: well-formed tags for instruments that are not in the register
    near_wanted = round(no_match * SHARE_NEAR_ORPHANS)
    used_systems = {a.number[:2] for a in tagged}
    free_systems = [f"{n}" for n in range(10, 100) if f"{n}" not in used_systems]
    plain_styles = [s for s in profile.tag_formats if s != "typo"]
    added = 0
    while added < no_match:
        asset = rng.choice([a for a in tagged if a.level == "instrument"])
        if added < near_wanted:
            i = rng.randrange(5)
            number = asset.number[:i] + rng.choice("0123456789") + asset.number[i + 1 :]
            style = "orphan_near"
        else:
            number = rng.choice(free_systems) + f"{rng.randrange(1000):03d}"
            style = "orphan_far"
        if (asset.type_code, number) in registered:
            continue
        text = write_tag(rng, rng.choice(plain_styles), asset.area, asset.type_code, number)
        hint = _area_hint(rng, asset.area, all_areas)
        if add(rng.choice(orphan_systems), text, hint, asset.type_code, "", style):
            added += 1

    rng.shuffle(result)
    return result
