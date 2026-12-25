"""Measure the Layer 7 witness and drift sentinel, in simulation.

Usage: python scripts/evaluate_witness.py [--contract FILE] [--out FOLDER] [--workers 4]
           [--calibration-seed 42] [--evaluation-seed 9100]

Writes witness_results.json, witness_results.md and witness_sweep.csv. For the same seeds
the files are the same on every run. A missed target is reported as missed; the exit code
is 0 as long as the measurement itself worked. Needs the extra `witness` (OpenCV).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from blindspot.core.contract import TaskContract, load_contract
from blindspot.witness.camera import SIM_POSE
from blindspot.witness.experiment import (
    CALIBRATION_SEED,
    EVALUATION_SEED,
    XY_LIMIT_MM,
    XYZ_LIMIT_MM,
    Sizes,
    measure_all,
)
from blindspot.witness.markers import SIM_LAYOUT, SIM_LENS
from blindspot.witness.sentinel import TARGET_FALSE_ALARM_RATE

ROOT = Path(__file__).resolve().parents[1]
LABEL = "SIMULATION. Computed noise and rendered images, no real camera, no real arm."

SHARE_NEEDED = 0.95
RATE_MARGIN = 0.20
DOSSIER = {"a": 3.8, "b": 0.59, "r_squared": 0.999}

DEFINITIONS = {
    "sigma": "standard deviation of the witness error on each of the three axes, in mm",
    "rho": "drift per trial along one axis (x), in mm",
    "H": "trials from the start of drift to the first alarm. The first trial with drift is trial "
    "1, "
    "and in trial n the arm is n * rho off. The sentinel starts without evidence (S = 0). Every "
    "alarm counts, also one that noise alone would have given",
    "also without drift": "share of runs in which the same noise without drift had given an alarm "
    "by that trial",
    "runs without alarm": "runs that never alarmed within 2000 trials. They would enter the mean "
    "as "
    "2000, which makes it too low; the column says how many there are",
    "false-alarm rate": "alarms per trial without drift. The sentinel restarts after each alarm",
    "silent failure": "a trial before the alarm in which the true error is over the tolerance",
    "position error": "distance between the measured and the true tool position. A missing "
    "measurement counts as outside the limit",
    "large error": "one trial whose error, minus the calibrated mean, is longer than the tolerance "
    "plus 4.5 standard deviations of the noisiest axis. An alarm of its own, not part of H",
    "flagged": "the camera or a reference marker was reported as moved, in one frame",
}

MEASUREMENT_LIMITS = (
    "The sweep and the false-alarm rates use Gaussian noise that is the same in every direction "
    "and "
    "independent from trial to trial. That is the best case for the sentinel. Real errors are "
    "not like that.",
    "The simulated camera has perfect lens data, exactly placed markers, even light and no arm in "
    "the picture. A real one will be worse.",
    "Drift is a straight line along x at a steady rate. The Gaussian numbers hold for any "
    "direction. With the camera only drift along x was measured. Drift in jumps or curves was "
    "not measured.",
    "Errors that alternate in direction cancel when they are added up. If the noise is far below "
    "the tolerance, a single one is enough for an alarm. If it is not, errors between the "
    "tolerance and the large-error limit can go on for a long time without one.",
    "The camera sessions visit targets that were calibrated. Anywhere else the mean of all "
    "calibration errors is used, which fits less well.",
    "The mean and covariance come from 100,000 trials per noise level. A real calibration has "
    "far fewer; "
    "see the table on small calibrations.",
    "A fault that moves the arm and all markers together cannot be seen, nor can anything the "
    "camera does not show: the sample, the grip, or a tool marker that came loose in a "
    "fixed place.",
)


def verdict(met: bool) -> str:
    return "MET" if met else "MISSED"


def evaluate(
    contract: TaskContract,
    contract_name: str,
    calibration_seed: int = CALIBRATION_SEED,
    evaluation_seed: int = EVALUATION_SEED,
    sizes: Sizes | None = None,
    workers: int = 4,
) -> dict[str, Any]:
    sizes = sizes if sizes is not None else Sizes()
    measured = measure_all(contract, calibration_seed, evaluation_seed, sizes, workers)
    accuracy = measured["accuracy"]
    biggest = {
        kind: max(
            (row for row in measured["bump"]["pushes"] if row["kind"] == kind),
            key=lambda row: row["size"],
        )
        for kind in ("shift", "turn")
    }
    fit = measured["fit"]["all"]
    return {
        "label": LABEL,
        "setup": {
            "contract": contract_name,
            "calibration_seed": calibration_seed,
            "evaluation_seed": evaluation_seed,
            "sizes": asdict(sizes),
            "image_px": [SIM_LENS.width, SIM_LENS.height],
            "focal_length_px": SIM_LENS.fx,
            "camera_position_mm": list(SIM_POSE.position_mm),
            "marker_sizes_mm": [SIM_LAYOUT.reference_size_mm, SIM_LAYOUT.tool_size_mm],
        },
        "definitions": DEFINITIONS,
        "limits_of_the_measurement": MEASUREMENT_LIMITS,
        "criteria": {
            "position_xy": verdict(accuracy["share_within_xy"] >= SHARE_NEEDED),
            "position_xyz": verdict(accuracy["share_within_xyz"] >= SHARE_NEEDED),
            "camera_bump": verdict(
                all(row["flagged"] == row["pushes"] for row in biggest.values())
            ),
            "false_alarms": {
                str(level["sigma_mm"]): verdict(
                    abs(level["fresh"]["rate"] / TARGET_FALSE_ALARM_RATE - 1) <= RATE_MARGIN
                )
                for level in measured["levels"]
            },
        },
        "dossier": {
            **DOSSIER,
            # Same numbers when rounded as the dossier rounds them.
            "a_agrees": round(fit["a"], 1) == DOSSIER["a"],
            "b_agrees": round(fit["b"], 2) == DOSSIER["b"],
            "r_squared_agrees": round(fit["r_squared"], 3) == DOSSIER["r_squared"],
        },
        **measured,
    }


# -- report -----------------------------------------------------------------------------------


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [header, ["---"] * len(header), *rows]
    return ["| " + " | ".join(str(cell) for cell in line) + " |" for line in lines] + [""]


def _percent(share: float, digits: int = 1) -> str:
    return f"{100 * share:.{digits}f}%"


def _fit(fit: dict[str, Any]) -> str:
    return f"a = {fit['a']:.2f}, b = {fit['b']:.3f}, R^2 = {fit['r_squared']:.4f}"


def _dossier_text(results: dict[str, Any]) -> str:
    dossier, fit = results["dossier"], results["fit"]["all"]
    differs = [
        name
        for key, name in (("a", "a"), ("b", "b"), ("r_squared", "R^2"))
        if not dossier[f"{key}_agrees"]
    ]
    if not differs:
        return "**The fit gives the dossier's values** when rounded as they are."
    return (
        f"**Finding: the dossier's law is not reproduced exactly. {', '.join(differs)} "
        f"differ{'s' if len(differs) == 1 else ''}.** The dossier says a = {dossier['a']}, "
        f"b = {dossier['b']}, R^2 = {dossier['r_squared']}. The measured "
        f"values are {_fit(fit)}. Nothing was adjusted to bring them closer."
    )


def to_markdown(results: dict[str, Any]) -> str:
    criteria, accuracy = results["criteria"], results["accuracy"]
    bump, silent, end = results["bump"], results["silent_failures"], results["end_to_end"]
    setup, fits = results["setup"], results["fit"]
    lines = [
        "# Reality witness and drift sentinel: measured results",
        "",
        "**Simulation only.** Computed noise and rendered images, no real camera, no real arm. "
        "Written by `scripts/evaluate_witness.py`.",
        "",
        f"Contract `{setup['contract']}`. Calibration seed {setup['calibration_seed']}, "
        f"evaluation seed {setup['evaluation_seed']}. No data is used for both.",
        "",
    ]
    flags = sum(row["pushes"] for row in bump["pushes"])
    held = sum(value == "MET" for value in criteria["false_alarms"].values())
    levels = results["levels"]
    rates = [level["fresh"]["rate"] for level in levels]
    lines += _table(
        ["Criterion", "Target", "Result", ""],
        [
            [
                "Tool position on synthetic images, x and y together",
                f"95% within {XY_LIMIT_MM} mm",
                f"{_percent(accuracy['share_within_xy'])} within; "
                f"95% are within {accuracy.get('xy_mm', {}).get('p95', 'none')} mm",
                criteria["position_xy"],
            ],
            [
                "The same in 3-D",
                f"95% within {XYZ_LIMIT_MM} mm",
                f"{_percent(accuracy['share_within_xyz'])} within; "
                f"95% are within {accuracy.get('xyz_mm', {}).get('p95', 'none')} mm",
                criteria["position_xyz"],
            ],
            [
                "Camera bump detected",
                "every push of the largest size",
                f"see the table by size, {flags} pushes",
                criteria["camera_bump"],
            ],
            [
                "False-alarm rate on fresh data, Gaussian noise",
                "within 20% of 1/500, two or more noise levels",
                f"holds at {held} of {len(levels)} levels, "
                f"{min(rates):.5f} to {max(rates):.5f} per trial",
                verdict(held == len(levels)),
            ],
            [
                "Detection law reported",
                "none, compared with the dossier",
                _fit(fits["all"]),
                "reported",
            ],
            [
                f"Silent failures at sigma = {silent['sigma_mm']:g} mm",
                "none",
                "see the table",
                "reported",
            ],
        ],
    )
    lines += [
        "## Detection law",
        "",
        "H = a * (sigma / rho)^b, least squares on the logarithms.",
        "",
    ]
    lines += _table(
        ["Fit", "Conditions", "a", "b", "R^2"],
        [
            [name, f["n_points"], f"{f['a']:.3f}", f"{f['b']:.3f}", f"{f['r_squared']:.4f}"]
            for name, f in (
                ("All conditions (headline)", fits["all"]),
                ("Only sigma / rho of 1 or more", fits["ratio_at_least_1"]),
            )
        ]
        + [["Dossier", "", DOSSIER["a"], DOSSIER["b"], DOSSIER["r_squared"]]],
    )
    lines += [_dossier_text(results), ""]

    lines += ["## False alarms without drift", "", "Gaussian noise.", ""]
    lines += _table(
        ["sigma (mm)", "h", "Fresh trials", "Alarms", "Rate", "95% interval", "Rate / target", "",
         "Large errors, counted apart"],
        [
            [
                level["sigma_mm"],
                f"{level['h']:.3f}",
                level["fresh"]["trials"],
                level["fresh"]["alarms"],
                f"{level['fresh']['rate']:.6f}",
                " to ".join(f"{v:.6f}" for v in level["fresh"]["ci95"]),
                f"{level['fresh']['of_target']:.3f}",
                criteria["false_alarms"][str(level["sigma_mm"])],
                f"{level['fresh']['large_errors']} ({level['fresh']['large_error_rate']:.6f})",
            ]
            for level in levels
        ],
    )  # fmt: skip
    lines += [
        f"k = {levels[0]['k']}. h is in units of the noise and does not depend on sigma in theory, "
        "so the levels differ by chance only. The last column is the second alarm, for one large "
        "error; its rate comes on top.",
        "",
        f"## Silent failures at sigma = {silent['sigma_mm']:g} mm",
        "",
        f"Trials before the alarm in which the true error was over {silent['tolerance_mm']:g} mm.",
        "",
    ]
    lines += _table(
        ["rho (mm per trial)", "Mean H", "Mean", "Median", "95th percentile"],
        [
            [
                r["rho_mm"],
                f"{r['H_mean']:.1f}",
                f"{r['mean']:.1f}",
                f"{r['median']:g}",
                f"{r['p95']:g}",
            ]
            for r in silent["rows"]
        ],
    )

    lines += [
        "## Tool position from rendered images",
        "",
        f"{accuracy['positions']} random positions in the workspace: {accuracy['measured']} "
        f"measured, "
        f"{accuracy['missing']} missing.",
        "",
    ]
    if accuracy["missing_reasons"]:
        lines += [f"- {n} times: {why}" for why, n in accuracy["missing_reasons"].items()] + [""]
    if accuracy["measured"]:
        lines += _table(
            ["Error (mm)", "Mean", "Median", "95th percentile", "Largest"],
            [
                [name, *(f"{accuracy[key][v]:.3f}" for v in ("mean", "median", "p95", "max"))]
                for name, key in (("x and y together", "xy_mm"), ("3-D", "xyz_mm"))
            ],
        )
        lines += _table(
            ["Measured minus true (mm)", "x", "y", "z"],
            [
                [name, *(f"{v:.3f}" for v in accuracy[key])]
                for name, key in (
                    ("Mean (a constant offset)", "mean_by_axis_mm"),
                    ("Standard deviation", "sd_by_axis_mm"),
                )
            ],
        )

    lines += ["## Camera bump", ""]
    lines += _table(
        ["Push of the camera", "Flagged", "Rate"],
        [
            [
                f"{row['size']:g} {'mm' if row['kind'] == 'shift' else 'degrees'}",
                f"{row['flagged']} of {row['pushes']}",
                _percent(row["flagged"] / row["pushes"]),
            ]
            for row in bump["pushes"]
        ],
    )
    lines += [
        f"Pushes go in random directions. False flags without a push: {bump['false_flags']} in "
        f"{bump['frames_without_a_push']} frames (those of the position measurement).",
        "",
        "## End to end with rendered images",
        "",
        "Gateway, firewall, simulator, rendered camera and sentinel together. The noise model "
        f"comes from {end['calibration']['trials']} no-drift trials on the camera itself, with a "
        f"mean of its own for {end['calibration']['targets_with_own_mean']} targets and at least "
        f"0.1 mm of standard deviation per axis. h = {end['h']:.3f} is from Gaussian noise, since "
        "rendering enough images for it would take too long. One error over "
        f"{end['distance_limit_mm']:.2f} mm is an alarm by itself.",
        "",
    ]
    lines += _table(
        [
            "Drift (mm per trial)",
            "Sessions",
            "Trial of the alarm",
            "Alarms",
            "Silent failures",
            "Next move",
        ],
        [
            [
                row["rho_mm"],
                row["sessions"],
                ", ".join("none" if t is None else str(t) for t in row["alarm_trials"]),
                ", ".join(row["alarm_kinds"]) or "none",
                ", ".join(map(str, row["silent_failures"])),
                ", ".join(row["next_move"]),
            ]
            for row in end["drift"]
        ],
    )
    still = end["no_drift"]
    lines += [
        f"Without drift, on fresh images: {len(still['alarms'])} alarms in {still['trials']} "
        f"trials "
        f"({', '.join(sorted(set(still['alarms']))) or 'none'}); 1 in 500 would be expected. Too "
        f"few "
        "trials to judge the rate.",
        "",
        "Without drift, by the order in which targets are visited (without the firewall):",
        "",
    ]
    lines += _table(
        ["Order", "Trials", "Alarms", "Kinds"],
        [
            [
                row["order"],
                row["trials"],
                len(row["alarms"]),
                ", ".join(sorted(set(row["alarms"]))) or "none",
            ]
            for row in end["no_drift_by_order"]
        ],
    )
    lines += [
        "How the camera's own errors compare with Gaussian noise (claimed minus observed):",
        "",
    ]
    shape = end["calibration"]
    lines += _table(
        ["", "x", "y", "z"],
        [
            [name, *(f"{v:.3f}" for v in shape[key])]
            for name, key in (
                ("Mean (mm)", "mean_mm"),
                ("Standard deviation (mm)", "sd_mm"),
                ("Skewness (Gaussian: 0)", "skewness"),
                ("Excess kurtosis (Gaussian: 0)", "excess_kurtosis"),
                ("Spread of the means of the targets (mm)", "sd_of_the_target_means_mm"),
                ("Spread within one target (mm)", "sd_within_one_target_mm"),
                ("Standard deviation the sentinel uses (mm)", "sd_used_with_floor_mm"),
            )
        ],
    )
    lines += [
        "A spread of the target means above zero is an error that depends on the position and "
        "does not average "
        "out when the arm returns to the same place. "
        f"{_percent(shape['share_beyond_99_percent'])} of the errors lie beyond the limit that "
        "1% of Gaussian errors pass.",
        "",
        "## Errors that change direction",
        "",
        "The error is +e in one trial and -e in the next, along x. Added up, such errors cancel, "
        f"so the sentinel is not made for them. Gaussian noise, "
        f"{results['alternating']['gaussian'][0]['trials']} trials per run. The rows with e = 0 "
        "show how many runs alarm by chance in that time; a share close to that means that the "
        "errors are not seen:",
        "",
    ]
    lines += _table(
        ["sigma (mm)", "e (mm)", "Runs", "Seen by the sentinel", "Large-error limit (mm)",
         "Seen as a large error", "Mean trial of that"],
        [
            [
                row["sigma_mm"],
                row["size_mm"],
                row["runs"],
                _percent(row["share_seen_by_sentinel"]),
                f"{row['limit_mm']:.2f}",
                _percent(row["share_seen_as_large_error"]),
                "never"
                if row["mean_trial_of_large_error"] is None
                else f"{row['mean_trial_of_large_error']:.1f}",
            ]
            for row in results["alternating"]["gaussian"]
        ],
    )  # fmt: skip
    lines += ["With rendered images, up to the first alarm:", ""]
    lines += _table(
        ["e (mm)", "Sessions", "Trial of the alarm", "Alarms", "Silent failures"],
        [
            [
                row["size_mm"],
                row["sessions"],
                ", ".join("none" if t is None else str(t) for t in row["alarm_trials"])
                + f" (at most {row['longest']} trials)",
                ", ".join(row["alarm_kinds"]) or "none",
                ", ".join(map(str, row["silent_failures"])),
            ]
            for row in results["alternating"]["rendered"]
        ],
    )
    lines += [
        "## Small calibrations: a warning for real use",
        "",
        "False alarms if the mean and covariance come from few trials (h unchanged, Gaussian "
        "noise, one mean). With a mean per target, that many are needed at each target, unless "
        "the noise is well below the floor of 0.1 mm.",
        "",
    ]
    lines += _table(
        ["Calibration trials", "Mean rate", "5% to 95% of calibrations", "Over twice the target"],
        [
            [
                row["calibration_trials"],
                f"{row['mean_rate']:.5f} = {row['mean_rate'] / TARGET_FALSE_ALARM_RATE:.2f} x "
                f"target",
                f"{row['p5_rate']:.5f} to {row['p95_rate']:.5f}",
                _percent(row["share_over_twice_the_target"]),
            ]
            for row in results["small_calibrations"]
        ],
    )

    lines += ["## All conditions of the sweep", ""]
    lines += _table(
        ["sigma", "rho", "sigma / rho", "Mean H", "Std. error", "Median", "95th pct.",
         "Runs without alarm", "Also without drift"],
        [
            [
                r["sigma_mm"],
                r["rho_mm"],
                f"{r['sigma_over_rho']:.3g}",
                f"{r['H_mean']:.2f}",
                f"{r['H_standard_error']:.2f}",
                f"{r['H_median']:g}",
                f"{r['H_p95']:g}",
                r["runs_without_alarm"],
                _percent(r["share_also_without_drift"], 2),
            ]
            for r in results["sweep"]
        ],
    )  # fmt: skip
    lines += ["## Definitions", ""]
    lines += [f"- **{name}**: {text}." for name, text in results["definitions"].items()]
    lines += ["", "## Limits of the measurement", ""]
    lines += [f"- {text}" for text in results["limits_of_the_measurement"]]
    return "\n".join(lines) + "\n"


SWEEP_FIELDS = (
    "sigma_mm",
    "rho_mm",
    "sigma_over_rho",
    "runs",
    "H_mean",
    "H_standard_error",
    "H_median",
    "H_p95",
    "runs_without_alarm",
    "share_also_without_drift",
)


def write_results(out: Path, results: dict[str, Any]) -> str:
    out.mkdir(parents=True, exist_ok=True)
    markdown = to_markdown(results)
    text = json.dumps(results, indent=2, allow_nan=False) + "\n"
    (out / "witness_results.json").write_text(text, encoding="utf-8", newline="\n")
    (out / "witness_results.md").write_text(markdown, encoding="utf-8", newline="\n")
    with (out / "witness_sweep.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, SWEEP_FIELDS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(results["sweep"])
    return markdown


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration-seed", type=int, default=CALIBRATION_SEED)
    parser.add_argument("--evaluation-seed", type=int, default=EVALUATION_SEED)
    parser.add_argument("--contract", type=Path, default=ROOT / "contracts" / "place_samples.yaml")
    parser.add_argument("--out", type=Path, default=ROOT, help="folder for the three files")
    parser.add_argument("--workers", type=int, default=4, choices=range(5), help="0 to 4 processes")
    args = parser.parse_args(argv)
    start = time.perf_counter()
    results = evaluate(
        load_contract(args.contract),
        args.contract.name,
        args.calibration_seed,
        args.evaluation_seed,
        workers=args.workers,
    )
    print(write_results(args.out, results))
    print(f"took {time.perf_counter() - start:.0f} s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
