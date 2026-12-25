"""Sensor signals: what each sensor normally looks like, and what goes wrong.

Time is counted in whole minutes since the start of the data. Each sensor-day
has its own random stream, so days can be generated in any order (or in
parallel) and still come out identical.
"""

import math
import random
from dataclasses import dataclass

MINUTES_PER_DAY = 1440

# Standard unit, the other unit it gets confused with, and other = value * slope + offset
UNITS = {
    "PT": ("bar", "psi", 14.5038, 0.0),
    "TT": ("degC", "degF", 1.8, 32.0),
    "FT": ("m3/h", "gpm", 4.40287, 0.0),
    "LT": ("%", "fraction", 0.01, 0.0),
    "VT": ("mm/s", "in/s", 1 / 25.4, 0.0),
}
OTHER_UNIT_DECIMALS = {"PT": 2, "TT": 1, "FT": 1, "LT": 4, "VT": 4}
SHARE_OTHER_UNIT = 0.08  # sensors that always report, correctly labeled, in the other unit

# Shortest and longest incident in minutes (both included)
DURATIONS = {
    "spike": (1, 3),
    "gap": (10, 180),
    "stuck": (30, 240),
    "late": (10, 120),
    "duplicate": (5, 60),
    "unit_mixup": (60, 300),
    "process_step": (60, 480),
    "relabelled": (120, 360),
    "short_dropout": (1, 3),
}
SPIKE_SIZE = (6, 30)  # times the sensor's noise
STEP_SIZE = (0.05, 0.25)  # share of the baseline
LATE_DELAY_MINUTES = (60, 1200)
MINUTES_BETWEEN_DEFECTS = 30


@dataclass(frozen=True)
class Sensor:
    tag: str
    kind: str
    base: float
    cycle: float  # size of the daily cycle
    phase: float
    wander: float  # slow drift over several days
    wander_days: float
    noise: float
    decimals: int
    uses_other_unit: bool
    steady: bool
    delay_seconds: int  # normal time from reading to storage in the historian


@dataclass(frozen=True)
class Incident:
    kind: str
    sensor: int  # index into the sensor list
    start: int  # first affected minute
    length: int  # number of affected minutes
    size: float = 0.0  # spike or step size, or the held value when stuck
    delay: int = 0  # late rows: minutes until they arrive
    exact_copy: bool = True  # duplicates: identical copy, or a slightly different value

    @property
    def end(self) -> int:
        return self.start + self.length


def build_sensors(profile, seed: int, labeled_tags) -> list[Sensor]:
    tags = [t for t in labeled_tags if t.system == "historian"]
    rng = random.Random(f"{seed}:sensors")
    steady = set(rng.sample(range(len(tags)), profile.steady_sensors))
    return [_build_sensor(rng, t.tag, t.type_code, i in steady) for i, t in enumerate(tags)]


def _build_sensor(rng, tag: str, kind: str, steady: bool) -> Sensor:
    if kind == "PT":
        base = rng.uniform(2, 60)
        noise, cycle, decimals = (
            base * rng.uniform(0.003, 0.008),
            base * rng.uniform(0.005, 0.02),
            3,
        )
    elif kind == "TT":
        base = rng.uniform(20, 180)
        noise, cycle, decimals = rng.uniform(0.1, 0.4), rng.uniform(1, 4), rng.choice([1, 2])
    elif kind == "FT":
        base = rng.uniform(10, 500)
        noise, cycle, decimals = base * rng.uniform(0.01, 0.025), base * rng.uniform(0.02, 0.06), 2
    elif kind == "LT":
        base = rng.uniform(25, 75)
        noise, cycle, decimals = rng.uniform(0.2, 0.8), rng.uniform(1, 4), rng.choice([1, 2])
    else:  # VT
        base = rng.uniform(1, 7)
        noise, cycle, decimals = base * rng.uniform(0.03, 0.06), base * 0.02, 3

    wander = cycle * 0.5
    if steady:
        # For example the level in a closed tank: the value repeats for hours.
        decimals = 1
        noise, cycle, wander = 0.02, 0.03, 0.1
    return Sensor(
        tag=tag,
        kind=kind,
        base=base,
        cycle=cycle,
        phase=rng.uniform(0, 2 * math.pi),
        wander=wander,
        wander_days=rng.uniform(5, 12),
        noise=noise,
        decimals=decimals,
        uses_other_unit=not steady and rng.random() < SHARE_OTHER_UNIT,
        steady=steady,
        delay_seconds=rng.randint(1, 5),
    )


def smooth_value(sensor: Sensor, minute: int) -> float:
    """The signal without noise."""
    daily = math.sin(2 * math.pi * minute / MINUTES_PER_DAY + sensor.phase)
    slow = math.sin(2 * math.pi * minute / (MINUTES_PER_DAY * sensor.wander_days))
    return sensor.base + sensor.cycle * daily + sensor.wander * slow


def plan_incidents(profile, seed: int, sensors) -> tuple[list[Incident], list[Incident]]:
    """Decide where every defect and every harmless look-alike goes.

    Defects never overlap each other, so each one can be scored on its own.
    Look-alikes are placed freely and may touch a defect, as in real life.
    """
    rng = random.Random(f"{seed}:incidents")
    total_minutes = profile.days * MINUTES_PER_DAY
    clean = set(rng.sample(range(len(sensors)), profile.clean_sensors))
    targets = [i for i in range(len(sensors)) if i not in clean]
    taken = {i: [] for i in range(len(sensors))}

    defects = []
    for kind, count in profile.defects.items():
        while count > 0:
            incident = _random_incident(rng, kind, rng.choice(targets), sensors, total_minutes)
            space = MINUTES_BETWEEN_DEFECTS
            if any(
                incident.start < end + space and start < incident.end + space
                for start, end in taken[incident.sensor]
            ):
                continue
            taken[incident.sensor].append((incident.start, incident.end))
            defects.append(incident)
            count -= 1

    lookalikes = []
    wanted = {
        "process_step": profile.process_steps,
        "relabelled": profile.relabelled_periods,
        "short_dropout": profile.short_dropouts,
    }
    for kind, count in wanted.items():
        for _ in range(count):
            sensor = rng.randrange(len(sensors))
            lookalikes.append(_random_incident(rng, kind, sensor, sensors, total_minutes))
    return defects, lookalikes


def _random_incident(rng, kind: str, index: int, sensors, total_minutes: int) -> Incident:
    sensor = sensors[index]
    length = rng.randint(*DURATIONS[kind])
    start = rng.randint(30, total_minutes - 30 - length)
    size, delay, exact_copy = 0.0, 0, True
    if kind == "spike":
        resolution = 10**-sensor.decimals
        size = rng.choice([-1, 1]) * rng.uniform(*SPIKE_SIZE) * max(sensor.noise, resolution)
    elif kind == "process_step":
        size = rng.choice([-1, 1]) * rng.uniform(*STEP_SIZE) * sensor.base
    elif kind == "stuck":
        size = smooth_value(sensor, start) + rng.gauss(0, sensor.noise)
    elif kind == "late":
        delay = rng.randint(*LATE_DELAY_MINUTES)
    elif kind == "duplicate":
        exact_copy = rng.random() < 0.5
    return Incident(kind, index, start, length, size, delay, exact_copy)


def sensor_day_rows(seed: int, index: int, sensor: Sensor, day: int, incidents, stamps):
    """All CSV rows of one sensor for one day, in the order the historian exports them.

    `stamps(minute, seconds)` turns a minute number into a timestamp string.
    """
    rng = random.Random(f"{seed}:{index}:{day}")
    first = day * MINUTES_PER_DAY
    minutes = range(first, first + MINUTES_PER_DAY)
    today = [i for i in incidents if i.start < first + MINUTES_PER_DAY and i.end > first]

    def affected(incident):
        """Positions within this day that the incident touches."""
        return range(
            max(incident.start, first) - first,
            min(incident.end, first + MINUTES_PER_DAY) - first,
        )

    def active_step(minute):
        """Size of the process step going on at this minute, or 0."""
        return sum(
            i.size for i in incidents if i.kind == "process_step" and i.start <= minute < i.end
        )

    gauss, noise = rng.gauss, sensor.noise
    values = [smooth_value(sensor, m) + gauss(0, noise) for m in minutes]
    in_other_unit = [sensor.uses_other_unit] * MINUTES_PER_DAY
    labeled_other = [sensor.uses_other_unit] * MINUTES_PER_DAY
    recorded = {}
    missing = set()

    # Real process changes come first, faults of the measurement come after.
    for incident in sorted(today, key=lambda i: (i.kind != "process_step", i.kind, i.start)):
        for p in affected(incident):
            if incident.kind in ("process_step", "spike"):
                values[p] += incident.size
            elif incident.kind == "stuck":
                values[p] = incident.size + active_step(incident.start)
            elif incident.kind == "unit_mixup":  # the value changes, the label does not
                in_other_unit[p] = not in_other_unit[p]
            elif incident.kind == "relabelled":  # both change, so the data stays right
                in_other_unit[p] = not in_other_unit[p]
                labeled_other[p] = not labeled_other[p]
            elif incident.kind == "late":
                recorded[p] = stamps(incident.end + incident.delay, sensor.delay_seconds)
            elif incident.kind in ("gap", "short_dropout"):
                missing.add(p)

    unit, other_unit, slope, offset = UNITS[sensor.kind]
    other_decimals = OTHER_UNIT_DECIMALS[sensor.kind]

    def make_row(p, value, recorded_at):
        value = max(value, 0.0)
        if in_other_unit[p]:
            text = f"{value * slope + offset:.{other_decimals}f}"
        else:
            text = f"{value:.{sensor.decimals}f}"
        label = other_unit if labeled_other[p] else unit
        return f"{sensor.tag},{stamps(first + p, 0)},{text},{label},{recorded_at}\n"

    rows = [
        make_row(p, values[p], recorded.get(p) or stamps(first + p, sensor.delay_seconds))
        for p in range(MINUTES_PER_DAY)
        if p not in missing
    ]
    for incident in today:
        if incident.kind != "duplicate":
            continue
        for p in affected(incident):
            if p in missing:
                continue
            if incident.exact_copy:
                rows.append(make_row(p, values[p], stamps(first + p, sensor.delay_seconds)))
            else:
                value = values[p] + rng.gauss(0, noise)
                rows.append(make_row(p, value, stamps(first + p + 2, sensor.delay_seconds)))
    return rows
