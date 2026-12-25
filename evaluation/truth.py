"""Read the ground truth. Only code in evaluation/ may do this."""

import csv
from datetime import datetime
from pathlib import Path


def read_truth(folder: Path) -> dict:
    """Labeled tag pairs, injected defects and harmless look-alikes."""
    truth = {
        name: _read(folder / f"{name}.csv") for name in ("tag_pairs", "incidents", "lookalikes")
    }
    for row in truth["incidents"] + truth["lookalikes"]:
        for column in ("start_ts", "end_ts"):
            row[column] = datetime.fromisoformat(row[column]) if row[column] else None
    return truth


def _read(path: Path) -> list[dict]:
    with path.open(newline="") as file:
        return list(csv.DictReader(file))
