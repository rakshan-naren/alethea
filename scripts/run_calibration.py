#!/usr/bin/env python
"""Entry point: run the full Layer 2 calibration sweep.

Usage (from the repository root, `D:\\BlindSpot`):

    python scripts/run_calibration.py

Runs the (sigma_mm, rho_mm) sweep defined in
`blindspot.sim.calibration.default_sweep_grid`, writes
`calibration_results.csv` to the repository root, fits the
``H = a * (sigma_mm / rho_mm)^b`` power law to the detected rows, and
prints a short human-readable summary.
"""

from __future__ import annotations

import time
from pathlib import Path

from blindspot.core.config import set_seed
from blindspot.sim.calibration import (
    DEFAULT_H,
    DEFAULT_K,
    DEFAULT_SIGMA_MM_FOR_H,
    DEFAULT_TRIAL_CAP,
    default_sweep_grid,
    fit_power_law,
    run_sweep,
    write_csv,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = REPO_ROOT / "calibration_results.csv"


def main() -> None:
    set_seed(42)  # reproducible default: same seed as the rest of BlindSpot

    grid = default_sweep_grid()
    print(f"Running calibration sweep: {len(grid)} (sigma_mm, rho_mm) conditions, "
          f"k={DEFAULT_K}, h={DEFAULT_H}, trial_cap={DEFAULT_TRIAL_CAP}")

    start = time.perf_counter()
    rows = run_sweep(grid)
    elapsed = time.perf_counter() - start

    write_csv(rows, CSV_PATH)

    n_detected = sum(1 for r in rows if r["detected"])
    n_total = len(rows)

    print(f"Sweep finished in {elapsed:.2f}s -- wrote {n_total} rows to {CSV_PATH}")
    print(f"Detected: {n_detected}/{n_total} conditions within the {DEFAULT_TRIAL_CAP}-trial cap")

    try:
        a, b = fit_power_law(rows)
        print(
            f"Fitted power law: H = {a:.4f} * (sigma_mm / rho_mm)^{b:.4f}  "
            f"(rough expected shape per spec: a~=3.8, b~=0.59 -- this run's "
            f"actual fit may differ, see DECISIONS.md)"
        )
    except ValueError as exc:
        print(f"Could not fit power law: {exc}")

    sigmas_in_grid = sorted({sigma for sigma, _ in grid})
    untuned_sigmas = [s for s in sigmas_in_grid if s != DEFAULT_SIGMA_MM_FOR_H]
    if untuned_sigmas:
        print(
            f"\nCaveat: h={DEFAULT_H} is a single global CUSUM threshold, calibrated "
            f"at only sigma_mm={DEFAULT_SIGMA_MM_FOR_H} (~1 false alarm / 500 trials "
            f"there). It is reused, untouched, at sigma_mm={untuned_sigmas} -- rows at "
            f"those sigmas are increasingly false-alarm-dominated rather than clean "
            f"drift detections, which is the most likely cause of the flat fitted "
            f"b above. See DECISIONS.md / REVIEW_layer2.md for details."
        )

    print("\nSample rows:")
    for row in rows[:10]:
        print(
            f"  sigma_mm={row['sigma_mm']:>5} rho_mm={row['rho_mm']:>5} "
            f"trials_to_detection={row['trials_to_detection']:>5} detected={row['detected']}"
        )
    if n_total > 10:
        print(f"  ... ({n_total - 10} more rows in {CSV_PATH})")


if __name__ == "__main__":
    main()
