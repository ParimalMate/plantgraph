"""Create simulated plant data.

    python -m generator --profile small --seed 42

Source files go to   data/<profile>-<seed>/          (the pipeline reads these)
Ground truth goes to ground_truth/<profile>-<seed>/  (only evaluation/ reads these)
"""

import argparse
import json
import os
import time
from pathlib import Path

from generator.build import generate
from generator.profiles import PROFILES


def main() -> None:
    parser = argparse.ArgumentParser(description="Create simulated plant data")
    parser.add_argument("--profile", choices=PROFILES, default="small")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--truth", type=Path, default=Path("ground_truth"))
    parser.add_argument("--workers", type=int, default=min(6, os.cpu_count() or 1))
    args = parser.parse_args()

    began = time.perf_counter()
    manifest = generate(args.profile, args.seed, args.data, args.truth, args.workers)
    print(json.dumps(manifest, indent=2))
    print(f"generated in {time.perf_counter() - began:.1f}s")


if __name__ == "__main__":
    main()
