"""Decide which asset a tag means.

The historian writes 23PT92531.PV, the alarm system PT-92531 and the
maintenance system 23-PT-92531. All three are the same pressure transmitter.

1. Clean the tag and look for the same text in the asset register.
2. Otherwise compare it with similar assets, and use the hints that the source
   system gives (area field, unit of measurement).
3. Confident and clearly ahead of the runner-up -> link.
   Unsure -> a person decides. Nothing similar -> orphan.
"""

import re
from dataclasses import dataclass, field

from rapidfuzz.distance import OSA

TYPO_LETTERS = str.maketrans("OI", "01")  # letter O typed for zero, letter I for one
# Optional area (2 digits), type (2 letters), number (5 digits, maybe A or B)
TAG_PATTERN = re.compile(r"([\dOI]{2})?([A-Z]{2})([\dOI]{5})([A-Z]?)")


@dataclass(frozen=True)
class Tag:
    """A cleaned tag. `area` and `number` are empty if it is not well-formed."""

    text: str  # only capital letters and digits, e.g. 23PT92531
    area: str = ""
    kind: str = ""
    number: str = ""

    @property
    def well_formed(self) -> bool:
        return bool(self.number)


@dataclass(frozen=True)
class Asset:
    asset_id: str
    area: str
    kind: str
    number: str  # e.g. 92531 or 92531A


@dataclass(frozen=True)
class Candidate:
    asset_id: str
    confidence: float
    why: str


@dataclass(frozen=True)
class Decision:
    outcome: str  # link, review or orphan
    reason: str
    candidates: list[Candidate] = field(default_factory=list)  # best first, at most 3
    method: str = ""  # exact or fuzzy, for links


def clean_tag(raw: str, suffixes: list[str]) -> Tag:
    """' 23-pt - 92531.pv' -> Tag('23PT92531', '23', 'PT', '92531')"""
    text = raw.strip().upper()
    for suffix in suffixes:
        text = text.removesuffix(suffix.upper())
    text = re.sub(r"[^A-Z0-9]", "", text)
    match = TAG_PATTERN.fullmatch(text)
    if not match:
        return Tag(text)
    area, kind, digits, letter = match.groups()
    area = (area or "").translate(TYPO_LETTERS)
    number = digits.translate(TYPO_LETTERS) + letter
    return Tag(area + kind + number, area, kind, number)


class Matcher:
    def __init__(self, assets: list[Asset], settings: dict):
        self.settings = settings
        self.by_kind: dict[str, list[Asset]] = {}
        for asset in assets:
            self.by_kind.setdefault(asset.kind, []).append(asset)
        self.registered = {(a.kind, a.number) for a in assets}

    def match(self, raw_tag: str, area_hint: str | None = None, kind_hint: str | None = None):
        """Compare one tag with the register and return a Decision."""
        tag = clean_tag(raw_tag, self.settings["suffixes"])
        scored = [self._score(tag, a, area_hint, kind_hint) for a in self._similar_assets(tag)]
        scored.sort(key=lambda c: (-c.confidence, c.asset_id))
        return self._decide(scored[:3])

    def _similar_assets(self, tag: Tag) -> list[Asset]:
        """Narrow the register down to assets of the type named in the tag."""
        kinds = [kind for kind in self.by_kind if kind in tag.text]
        return [asset for kind in kinds or self.by_kind for asset in self.by_kind[kind]]

    def _score(self, tag: Tag, asset: Asset, area_hint, kind_hint) -> Candidate:
        """Start with text similarity (0 to 1), then adjust it for the evidence."""
        points = self.settings["evidence"]
        # A tag that starts with letters has no area, so compare without it.
        has_area = tag.text[:1].isdigit()
        number = asset.kind + asset.number
        similarity = OSA.normalized_similarity(
            tag.text, asset.area + number if has_area else number
        )
        confidence, why = similarity, [f"text {similarity:.2f}"]

        def adjust(name: str) -> None:
            nonlocal confidence
            confidence += points[name]
            why.append(f"{name.replace('_', ' ')} {points[name]:+.2f}")

        if not has_area and not area_hint:
            adjust("area_unknown")
        elif area_hint and area_hint == asset.area:
            adjust("area_hint_agrees")
        elif area_hint:
            adjust("area_hint_differs" if has_area else "only_area_hint_differs")
        if kind_hint and kind_hint != asset.kind:
            adjust("type_differs")

        if tag.well_formed and similarity < 1:
            # Nothing is wrong with how this tag is written. It could be a typo,
            # or a real instrument that nobody added to the register.
            same_number = (tag.kind, tag.number) == (asset.kind, asset.number)
            swapped = sorted(tag.text) == sorted(asset.area + number if has_area else number)
            if not swapped and not (same_number and area_hint == asset.area):
                adjust("may_be_unregistered")
        return Candidate(asset.asset_id, round(min(1.0, max(0.0, confidence)), 3), ", ".join(why))

    def _decide(self, best: list[Candidate]) -> Decision:
        limits = self.settings
        if not best or best[0].confidence < limits["orphan_below"]:
            return Decision("orphan", "No similar asset in the register", best)
        if best[0].confidence < limits["link_from"]:
            return Decision("review", "Not confident enough", best)
        if len(best) > 1 and best[0].confidence - best[1].confidence < limits["tie_margin"]:
            return Decision("review", "Two assets fit almost equally well", best)
        method = "exact" if best[0].why.startswith("text 1.00") else "fuzzy"
        return Decision("link", method, best, method)
