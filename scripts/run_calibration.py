#!/usr/bin/env python
"""Entry point: run the full Layer 2 calibration sweep.

Usage (from the repository root):

    python scripts/run_calibration.py [--seed-spread N]

1. Calibrates the CUSUM slack k and threshold h separately for each sigma_mm
   in the grid, on no-drift runs at that sigma_mm (~1 false alarm / 500 trials).
2. Checks each threshold's false-alarm rate on an independent held-out
   no-drift run (the in-sample rate matches the target by construction).
3. Runs the (sigma_mm, rho_mm) sweep, writes `calibration_results.csv` and
   `calibration_thresholds.csv`, and fits H = a * (sigma_mm / rho_mm)^b.

The headline run always uses the project default seed (42). With
`--seed-spread N`, the whole pipeline (calibration + sweep + fit, without the
held-out check) is then rerun at the fixed seed sequence 42, 43, ..., 42+N-1
to show the seed-to-seed spread of a, b and R^2. Those runs never touch the
two CSVs above; their per-seed rows go to `calibration_seed_spread.csv`.
"""

from __future__ import annotations

import argparse
import csv
import statistics
import time
from pathlib import Path

from blindspot.core.config import DEFAULT_SEED
from blindspot.sim.calibration import (
    DEFAULT_CALIBRATION_TRIALS,
    DEFAULT_TRIAL_CAP,
    TARGET_FALSE_ALARM_RATE,
    PowerLawFit,
    fit_power_law,
    run_pipeline,
    write_csv,
    write_thresholds_csv,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = REPO_ROOT / "calibration_results.csv"
THRESHOLDS_CSV_PATH = REPO_ROOT / "calibration_thresholds.csv"
SEED_SPREAD_CSV_PATH = REPO_ROOT / "calibration_seed_spread.csv"

SEED_SPREAD_FIELDS = [
    "seed",
    "a",
    "b",
    "r_squared",
    "n_points",
    "drift_true_detections",
    "drift_false_alarms",
    "drift_undetected",
]


def _try_fit(rows: list[dict], include_false_alarms: bool = False) -> PowerLawFit | None:
    try:
        return fit_power_law(rows, include_false_alarms=include_false_alarms)
    except ValueError:
        return None


def _drift_counts(rows: list[dict]) -> tuple[int, int, int]:
    """(true detections, false alarms, never alarmed) among rows with drift."""
    drift_rows = [r for r in rows if r["rho_mm"] > 0]
    true_detections = sum(1 for r in drift_rows if r["detected"] and not r["false_alarm"])
    false_alarms = sum(1 for r in drift_rows if r["false_alarm"])
    undetected = sum(1 for r in drift_rows if not r["detected"])
    return true_detections, false_alarms, undetected


def run_headline() -> None:
    print(
        f"Calibrating k, h per sigma_mm on {DEFAULT_CALIBRATION_TRIALS} no-drift trials each "
        f"(target {TARGET_FALSE_ALARM_RATE:.4f} = 1/{round(1 / TARGET_FALSE_ALARM_RATE)}), "
        f"seed {DEFAULT_SEED}"
    )
    start = time.perf_counter()
    result = run_pipeline(DEFAULT_SEED, trial_cap=DEFAULT_TRIAL_CAP, check_holdout=True)
    assert result.holdout_alarms is not None

    threshold_rows = []
    print(f"\n{'sigma':>6} {'k_mm':>8} {'h_mm':>8} {'calib FAR':>14} {'held-out FAR':>16}")
    for sigma, th in result.thresholds.items():
        holdout_alarms = result.holdout_alarms[sigma]
        holdout_trials = result.holdout_trials
        threshold_rows.append(
            {
                "sigma_mm": sigma,
                "k_mm": th.k_mm,
                "h_mm": th.h_mm,
                "mu0_mm": th.mu0_mm,
                "sd0_mm": th.sd0_mm,
                "calibration_trials": th.calibration_trials,
                "calibration_alarms": th.calibration_alarms,
                "calibration_false_alarm_rate": th.calibration_false_alarm_rate,
                "holdout_trials": holdout_trials,
                "holdout_alarms": holdout_alarms,
                "holdout_false_alarm_rate": holdout_alarms / holdout_trials,
            }
        )
        calib_inv = th.calibration_trials / th.calibration_alarms
        holdout_inv = holdout_trials / holdout_alarms if holdout_alarms else float("inf")
        print(
            f"{sigma:>6} {th.k_mm:>8.4f} {th.h_mm:>8.4f} "
            f"{th.calibration_alarms:>5} (1/{calib_inv:>4.0f}) "
            f"{holdout_alarms:>7} (1/{holdout_inv:>4.0f})"
        )
    write_thresholds_csv(threshold_rows, THRESHOLDS_CSV_PATH)

    rows = result.rows
    write_csv(rows, CSV_PATH)
    elapsed = time.perf_counter() - start

    drift_rows = [r for r in rows if r["rho_mm"] > 0]
    control_rows = [r for r in rows if r["rho_mm"] == 0]
    n_true, n_drift_fa, n_undetected = _drift_counts(rows)
    control_false_alarms = [r for r in control_rows if r["false_alarm"]]

    print(f"\nSweep: {len(rows)} conditions ({len(drift_rows)} with drift, "
          f"{len(control_rows)} rho=0 controls), trial_cap={DEFAULT_TRIAL_CAP}, {elapsed:.1f}s")
    print(f"Wrote {CSV_PATH.name} and {THRESHOLDS_CSV_PATH.name}")
    print(f"Drift rows: {n_true} true detections, "
          f"{n_drift_fa} false alarms, {n_undetected} never alarmed")
    print(f"rho=0 control rows: {len(control_false_alarms)}/{len(control_rows)} ended in a "
          f"false alarm within the cap (expected: at 1/500 most 2000-trial runs alarm once)")
    print(f"Total sweep rows ending in a false alarm: "
          f"{n_drift_fa + len(control_false_alarms)}/{len(rows)}")

    for label, include in (("true detections only", False), ("including false alarms", True)):
        try:
            fit = fit_power_law(rows, include_false_alarms=include)
            print(f"Fit ({label}, n={fit.n_points}): H = {fit.a:.4f} * (sigma/rho)^{fit.b:.4f}, "
                  f"R^2 = {fit.r_squared:.4f}")
        except ValueError as exc:
            print(f"Fit ({label}): could not fit: {exc}")
    print("(Spec's rough reference shape a~3.8, b~0.59 is shown for comparison only; "
          "nothing is tuned toward it.)")


def run_seed_spread(n_seeds: int) -> None:
    seeds = list(range(DEFAULT_SEED, DEFAULT_SEED + n_seeds))
    print(f"\nSeed spread: full pipeline (calibration + sweep + fit, no held-out check) at "
          f"seeds {seeds[0]}..{seeds[-1]} ({n_seeds} seeds); headline CSVs are not touched.")
    print(f"{'seed':>5} {'a':>8} {'b':>8} {'R^2':>7} {'n':>4} {'drift FA':>9} {'undet':>6}")

    spread_rows = []
    start = time.perf_counter()
    for seed in seeds:
        rows = run_pipeline(seed, trial_cap=DEFAULT_TRIAL_CAP, check_holdout=False).rows
        n_true, n_drift_fa, n_undetected = _drift_counts(rows)
        fit = _try_fit(rows)
        nan = float("nan")
        row = {
            "seed": seed,
            "a": fit.a if fit else nan,
            "b": fit.b if fit else nan,
            "r_squared": fit.r_squared if fit else nan,
            "n_points": fit.n_points if fit else 0,
            "drift_true_detections": n_true,
            "drift_false_alarms": n_drift_fa,
            "drift_undetected": n_undetected,
        }
        spread_rows.append(row)
        print(f"{seed:>5} {row['a']:>8.4f} {row['b']:>8.4f} {row['r_squared']:>7.4f} "
              f"{row['n_points']:>4} {n_drift_fa:>9} {n_undetected:>6}")
    elapsed = time.perf_counter() - start

    with SEED_SPREAD_CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SEED_SPREAD_FIELDS)
        writer.writeheader()
        writer.writerows(spread_rows)

    fitted = [r for r in spread_rows if r["n_points"] > 0]
    print(f"\n{len(fitted)}/{n_seeds} seeds fitted, {elapsed:.1f}s; wrote "
          f"{SEED_SPREAD_CSV_PATH.name}")
    print(f"{'':>9} {'min':>8} {'median':>8} {'mean':>8} {'max':>8}")
    for key in ("a", "b", "r_squared"):
        values = [r[key] for r in fitted]
        if not values:
            continue
        print(f"{key:>9} {min(values):>8.4f} {statistics.median(values):>8.4f} "
              f"{statistics.mean(values):>8.4f} {max(values):>8.4f}")
    false_alarm_counts = [r["drift_false_alarms"] for r in spread_rows]
    print(f"drift false alarms per seed: min {min(false_alarm_counts)}, "
          f"median {statistics.median(false_alarm_counts)}, max {max(false_alarm_counts)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--seed-spread",
        type=int,
        default=0,
        metavar="N",
        help=f"after the seed-{DEFAULT_SEED} run, rerun the pipeline at seeds "
        f"{DEFAULT_SEED}..{DEFAULT_SEED}+N-1 and report the spread of a, b, R^2",
    )
    args = parser.parse_args()
    if args.seed_spread < 0:
        parser.error("--seed-spread must be >= 0")

    run_headline()
    if args.seed_spread:
        run_seed_spread(args.seed_spread)


if __name__ == "__main__":
    main()
