"""Build the plant: site -> area -> system -> equipment -> instrument.

A tag such as 23-PT-92531 means: area 23, pressure transmitter, number 92531
(system 92, equipment 5, loop 31).
"""

import random
from dataclasses import dataclass

INSTRUMENT_NAMES = {
    "PT": "Pressure transmitter",
    "TT": "Temperature transmitter",
    "FT": "Flow transmitter",
    "LT": "Level transmitter",
    "VT": "Vibration transmitter",
}
EQUIPMENT_NAMES = {
    "PA": "Pump",
    "KA": "Compressor",
    "HA": "Heat exchanger",
    "VA": "Vessel",
}
FIRST_AREA = 21
SHARE_REDUNDANT_PAIRS = 0.08  # share of equipment with an A/B instrument pair


@dataclass(frozen=True)
class Asset:
    asset_id: str
    parent_id: str  # empty for a site
    level: str  # site, area, system, equipment, instrument
    type_code: str  # PT, PA, ... empty above equipment level
    area: str
    number: str  # 5 digits, plus A/B for redundant instruments
    description: str


def build_assets(profile, seed: int) -> list[Asset]:
    rng = random.Random(f"{seed}:assets")
    assets = []
    previous_area_systems = []

    for site_index in range(profile.sites):
        site_id = f"SITE-{site_index + 1}"
        assets.append(Asset(site_id, "", "site", "", "", "", f"Plant site {site_index + 1}"))

        for area_index in range(profile.areas_per_site):
            position = site_index * profile.areas_per_site + area_index
            area = str(FIRST_AREA + position)
            assets.append(
                Asset(f"AREA-{area}", site_id, "area", "", area, "", f"Process area {area}")
            )

            systems = [
                _design_system(rng, profile, number)
                for number in sorted(rng.sample(range(10, 100), profile.systems_per_area))
            ]
            # Every second area is a twin of the one before it: one system has
            # the same design and the same numbers. This is common in real
            # plants, and it is why "PT-92531" without an area can be ambiguous.
            if position % 2 == 1:
                twin = previous_area_systems[0]
                systems = [twin] + [s for s in systems if s["number"] != twin["number"]]
                while len(systems) < profile.systems_per_area:
                    used = {s["number"] for s in systems}
                    number = rng.choice([n for n in range(10, 100) if n not in used])
                    systems.append(_design_system(rng, profile, number))
                systems = systems[: profile.systems_per_area]
            previous_area_systems = systems

            for system in systems:
                assets.extend(_system_assets(area, system))
    return assets


def _design_system(rng, profile, number: int) -> dict:
    """Choose equipment and instruments for one system, without an area yet."""
    equipment = []
    for index in range(profile.equipment_per_system):
        count = profile.instruments_per_equipment
        loops = sorted(rng.sample(range(10, 100), count))
        instruments = [(rng.choice(sorted(INSTRUMENT_NAMES)), f"{loop}") for loop in loops]
        if rng.random() < SHARE_REDUNDANT_PAIRS:
            # Two instruments measure the same thing: 92531A and 92531B
            kind, loop = instruments[0]
            instruments[0] = (kind, f"{loop}A")
            instruments[1] = (kind, f"{loop}B")
        equipment.append(
            {
                "type": rng.choice(sorted(EQUIPMENT_NAMES)),
                "number": f"{number}{index}00",
                "instruments": [(kind, f"{number}{index}{loop}") for kind, loop in instruments],
            }
        )
    return {"number": number, "equipment": equipment}


def _system_assets(area: str, system: dict) -> list[Asset]:
    system_id = f"SYS-{area}-{system['number']}"
    result = [
        Asset(system_id, f"AREA-{area}", "system", "", area, "", f"System {system['number']}")
    ]
    for item in system["equipment"]:
        equipment_id = f"{area}-{item['type']}-{item['number']}"
        name = EQUIPMENT_NAMES[item["type"]]
        result.append(
            Asset(equipment_id, system_id, "equipment", item["type"], area, item["number"], name)
        )
        for kind, number in item["instruments"]:
            description = f"{INSTRUMENT_NAMES[kind]} on {name.lower()} {item['number']}"
            result.append(
                Asset(
                    f"{area}-{kind}-{number}",
                    equipment_id,
                    "instrument",
                    kind,
                    area,
                    number,
                    description,
                )
            )
    return result
