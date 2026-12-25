"""Make the demo's calibration file: errors at every tray and at home, without drift.

    python -m blindspot.demo.calibrate [--out FILE]

It takes one to two minutes. The same seed gives the same file.
"""

from __future__ import annotations

import argparse
import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from blindspot.core.config import DEFAULT_SEED, Config
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command
from blindspot.demo.runs import SIGMA_MM, DemoArm, SimClock, demo_contract, demo_witness
from blindspot.witness.experiment import Sizes, child_seeds, standard_threshold
from blindspot.witness.sentinel import Calibration, calibrate_by_target
from blindspot.witness.witness import BASELINE_IMAGES

FILE = "calibration.json"
SEED = DEFAULT_SEED
PER_PLACE = 100
COMMAND = "python -m blindspot.demo.calibrate"


def load_demo_calibration() -> Calibration:
    text = (files("blindspot.demo") / FILE).read_text(encoding="utf-8")
    return Calibration.from_dict(json.loads(text)["calibration"])


def measure(
    contract: TaskContract, per_place: int, seed: int
) -> list[tuple[str, tuple[float, ...]]]:
    """Witness errors of an arm without a fault, place after place."""
    rng = Config(seed).rng
    robot = DemoArm(contract, None, rng, SimClock())
    witness = demo_witness(robot, contract, rng)
    witness.set_camera_baseline(BASELINE_IMAGES)
    rows = []
    for _ in range(per_place):
        for name in contract.allowed_targets:
            place = contract.target_positions_mm[name]
            command = Command("move", name, place, 10.0, "human", 0.0)
            robot.move(command)
            error = witness.observe(command).error_mm
            if error is None:
                raise RuntimeError(f"no measurement at {name}")
            rows.append((name, error))
    return rows


def build(seed: int = SEED, per_place: int = PER_PLACE, sizes: Sizes | None = None) -> dict:
    contract = demo_contract()
    threshold_seed, camera_seed = child_seeds(seed, 2)
    threshold = standard_threshold(threshold_seed, sizes if sizes is not None else Sizes())
    calibration = calibrate_by_target(measure(contract, per_place, camera_seed), threshold)
    result: dict[str, Any] = {
        "label": "SIMULATION. Rendered images with added noise, no real camera, no real arm.",
        "made_by": COMMAND,
        "seed": seed,
        "trials_per_place": per_place,
        "camera_noise_sigma_mm": SIGMA_MM,
        "calibration": calibration.to_dict(),
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m blindspot.demo.calibrate")
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name(FILE))
    args = parser.parse_args(argv)
    text = json.dumps(build(), indent=1, allow_nan=False)
    args.out.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
