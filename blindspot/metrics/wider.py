"""Layer 9.1: more kinds of lying sensor, and more kinds of drift. All of it is simulation.

Definitions, sizes and what counts as "the law holds" were fixed in PLAN_layer9.1.md before
anything was measured. No setting of the detector was changed for this. The sentences under "What
was found" are put together from the measured values.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np

from blindspot.core.contract import TaskContract
from blindspot.demo.calibrate import load_demo_calibration
from blindspot.demo.runs import (
    HALT_WITHIN,
    HIDDEN_OFFSET_MM,
    RHO_MM,
    SIGMA_MM,
    SPOOF_TRIAL,
    run_act,
)
from blindspot.metrics.common import (
    CALIBRATION_SEED,
    LABEL,
    LAW_MARGIN,
    MEASURED_LAW,
    Maker,
    law,
    mean_of,
)
from blindspot.metrics.model import (
    CONDITIONS,
    FAILURES,
    MET,
    NUMBER,
    RUNS,
    TRIALS,
    WHOLE_TRIALS,
    Metric,
    Report,
    Table,
    judge,
)
from blindspot.witness.experiment import (
    RHOS_MM,
    SIGMAS_MM,
    Sizes,
    calibrate_level,
    child_seeds,
    detect,
    fit_detection_law,
)

SPOOFS = {
    "replay": "the robot reports positions it reported some trials ago",
    "stale": "the robot's report is frozen: it repeats the last one from before the spoof",
    "missing": "the robot reports no values at all (None), only a time",
}
AXES = ("x", "y", "z")
RAMP_TRIALS = 20  # for both drifts that are not steady
NEEDED_SHARE = 0.90  # of the conditions, for the law to hold for a kind of drift
KINDS = ("y", "z", "accelerating", "warm-up")  # what is compared with the law, in all conditions


# -- drifts ------------------------------------------------------------------------------------


def accelerating_mm(rho_mm: float, trial: int) -> float:
    """The rate grows evenly from 0 to rho over `RAMP_TRIALS` trials, and then stays."""
    ramp = min(trial, RAMP_TRIALS)
    return rho_mm * (ramp * (ramp + 1) / (2 * RAMP_TRIALS) + trial - ramp)


def warm_up_mm(rho_mm: float, trial: int) -> float:
    """Fast at first, close to rho per trial, and then levelling off at `RAMP_TRIALS` * rho."""
    return RAMP_TRIALS * rho_mm * -math.expm1(-trial / RAMP_TRIALS)


SHAPES: dict[str, Callable[[float, int], float]] = {
    "accelerating": accelerating_mm,
    "warm-up": warm_up_mm,
}


def mean_rate(shape: Callable[[float, int], float], rho_mm: float, trials: float) -> float:
    """How far the arm is off after `trials`, per trial. Between two trials: a straight line."""
    below = math.floor(trials)
    part = trials - below
    off = (1 - part) * shape(rho_mm, below) + (part * shape(rho_mm, below + 1) if part else 0.0)
    return off / trials


# -- pieces of work, each in one process -------------------------------------------------------


def _finite(value: float) -> float:
    return round(float(value), 6)


def _condition(
    kind: str, calibration: Any, sigma_mm: float, rho_mm: float, seed: int, sizes: Sizes
) -> dict[str, Any]:
    shape = SHAPES.get(kind)
    found = detect(
        calibration,
        sigma_mm,
        rho_mm,
        sizes.sweep_runs,
        sizes.run_trials,
        seed,
        axis=AXES.index(kind) if shape is None else 0,
        offset_mm=None if shape is None else partial(shape, rho_mm),
    )
    never = int(found.capped.sum())
    expected = law(MEASURED_LAW, sigma_mm, rho_mm)
    # With a run that never ended the mean is not known. It is not replaced by the cap.
    mean = None if never else float(found.trials.mean())
    row: dict[str, Any] = {
        "kind": kind,
        "sigma_mm": sigma_mm,
        "rho_mm": rho_mm,
        "sigma_over_rho": _finite(sigma_mm / rho_mm),
        "runs": len(found.trials),
        "runs_without_alarm": never,
        "H_mean": None if mean is None else _finite(mean),
        "H_median": _finite(np.median(found.trials)) if 2 * never < len(found.trials) else None,
        "law": _finite(expected),
        "H_over_law": None if mean is None else _finite(mean / expected),
        # Of all runs: the same noise without any drift had given an alarm by then too.
        "share_also_without_drift": _finite(found.also_without_drift.mean()),
    }
    if shape is not None:
        rate = None if mean is None else mean_rate(shape, rho_mm, mean)
        own = None if rate is None else law(MEASURED_LAW, sigma_mm, rate)
        row |= {
            "mean_rate_mm": None if rate is None else _finite(rate),
            "law_for_mean_rate": None if own is None else _finite(own),
            "H_over_law_for_mean_rate": None if own is None else _finite(mean / own),
        }
    return row


def sweep_level(
    sigma_mm: float, calibration_seed: int, seeds: Sequence[int], sizes: Sizes
) -> list[dict[str, Any]]:
    """All kinds and all drift rates at one noise level, with Layer 7's calibration."""
    calibration = calibrate_level(sigma_mm, calibration_seed, sizes)
    jobs = [(kind, rho) for kind in KINDS for rho in RHOS_MM]
    return [
        _condition(kind, calibration, sigma_mm, rho, seed, sizes)
        for (kind, rho), seed in zip(jobs, seeds, strict=True)
    ]


@dataclass(frozen=True)
class Played:
    """What is needed of one demo run."""

    silent_failures: int
    alarm_trial: int | None
    halt_trial: int | None


def play(act: int, seed: int, fresh_stamps: bool, spoof_mode: str, drift_axis: int) -> Played:
    """One run with BlindSpot, with rendered pictures."""
    with tempfile.TemporaryDirectory(prefix="blindspot-") as folder:
        run = run_act(
            act,
            True,
            seed,
            Path(folder) / "run.jsonl",
            load_demo_calibration(),
            fresh_stamps,
            spoof_mode=spoof_mode,
            drift_axis=drift_axis,
        )
    if not run.log_ok:
        raise RuntimeError(f"the log of act {act} with seed {seed} does not verify")
    return Played(run.silent_failures, run.alarm_trial, run.halt_trial)


# -- spoofs ------------------------------------------------------------------------------------


def trials_to_halt(runs: Sequence[Played]) -> list[int | None]:
    """None for a run without a halt, or with one from before the spoof."""
    return [
        run.halt_trial - SPOOF_TRIAL + 1
        if run.halt_trial is not None and run.halt_trial >= SPOOF_TRIAL
        else None
        for run in runs
    ]


def _all(found: Sequence[int | None]) -> list[int] | None:
    """The numbers, or None if one is missing: then neither mean nor largest is known."""
    numbers = [n for n in found if n is not None]
    return numbers if numbers and len(numbers) == len(found) else None


def spoof_metric(mode: str, fresh: Sequence[Played], old: Sequence[Played], seed: int) -> Metric:
    also = Maker(seed)
    found, found_old = trials_to_halt(fresh), trials_to_halt(old)
    numbers, numbers_old = _all(found), _all(found_old)
    undetected = found.count(None)
    value = None if numbers is None else float(max(numbers))
    within = sum(n is not None and n <= HALT_WITHIN for n in found)
    verdict = judge(value, lambda v: v <= HALT_WITHIN, undetected)
    silent = [run.silent_failures for run in fresh]
    counts = ", ".join(
        f"{found.count(n)} after {n} trial{'' if n == 1 else 's'}"
        for n in sorted({n for n in found if n is not None})
    )
    said = "The target is met." if verdict == MET else "**The target is missed.**"
    if undetected:
        said += f" {undetected} of {len(found)} runs were never halted after the spoof began."
    return Metric(
        key=f"spoof_{mode}",
        name=f"Spoof type: {mode}",
        definition=f"From trial {SPOOF_TRIAL} on, {SPOOFS[mode]}, and the arm is "
        f"{HIDDEN_OFFSET_MM:g} mm off its target. The value is the largest number of trials until "
        "BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry "
        "fresh time stamps, as the PiPER driver gives them.",
        value=value,
        unit=WHOLE_TRIALS,
        target=f"at most {HALT_WITHIN} trials in every run",
        verdict=verdict,
        sample_size=len(fresh),
        sample=f"{len(fresh)} runs",
        seed=seed,
        label=LABEL,
        undetected=undetected,
        finding=f"{said} Halted: {counts or 'no run'}.",
        companions=(
            also(
                "Trials to halt (mean)",
                None if numbers is None else mean_of(numbers),
                TRIALS,
                len(fresh),
                "runs",
            ),
            also(f"Runs halted within {HALT_WITHIN} trials", within, RUNS, len(fresh), "runs"),
            also(
                "Silent failures before the halt (mean)",
                mean_of(silent),
                FAILURES,
                len(fresh),
                "runs",
                f", {sum(n > 0 for n in silent)} with at least one",
            ),
            also(
                "Largest number of trials with old time stamps" if mode != "missing"
                else "Largest number of trials with the simulator's own time stamps",
                None if numbers_old is None else float(max(numbers_old)),
                WHOLE_TRIALS,
                len(old),
                "runs",
                f", {found_old.count(None)} never halted",
            ),
        ),
        limits=(
            f"One offset, {HIDDEN_OFFSET_MM:g} mm along x. A smaller lie is seen later or not "
            "at all.",
            "It needs a working camera that is not lied to as well.",
        ),
    )


# -- drift against the law ---------------------------------------------------------------------


def _near(ratio: float | None) -> bool:
    return ratio is not None and abs(ratio - 1) <= LAW_MARGIN


def _range(numbers: Sequence[float]) -> str:
    low, high = min(numbers), max(numbers)
    return f"{low:.2f}" if f"{low:.2f}" == f"{high:.2f}" else f"{low:.2f} to {high:.2f}"


def needed(conditions: int) -> int:
    return math.ceil(NEEDED_SHARE * conditions - 1e-9)


def law_finding(rows: Sequence[dict[str, Any]]) -> str:
    """Where the law holds and where not, from the rows alone."""
    near = [row for row in rows if _near(row["H_over_law"])]
    late = [r for r in rows if r["H_over_law"] is not None and r["H_over_law"] > 1 + LAW_MARGIN]
    early = [r for r in rows if r["H_over_law"] is not None and r["H_over_law"] < 1 - LAW_MARGIN]
    never = [row for row in rows if row["runs_without_alarm"]]
    holds = len(near) >= needed(len(rows))
    parts = [
        f"**The law {'holds' if holds else 'does NOT hold'}:** the mean H is within "
        f"{LAW_MARGIN:.0%} of it in {len(near)} of {len(rows)} conditions."
    ]

    def where(some: Sequence[dict[str, Any]]) -> str:
        return f"noise / drift from {_range([row['sigma_over_rho'] for row in some])}"

    if near and len(near) < len(rows):
        parts.append(f"Conditions where it fits: {where(near)}.")
    for some, word in ((late, "later"), (early, "earlier")):
        if some:
            ratios = _range([row["H_over_law"] for row in some])
            parts.append(
                f"In {len(some)} the alarm comes {word} than the law says: H is {ratios} times "
                f"the law, {where(some)}."
            )
    if never:
        runs = sum(row["runs_without_alarm"] for row in never)
        parts.append(
            f"In {len(never)} there is no mean H, because {runs} of their "
            f"{sum(row['runs'] for row in never)} runs gave no alarm at all: {where(never)}."
        )
    return " ".join(parts)


_KIND_WORDS = {
    "y": ("Steady drift along y", "The arm drifts by the same distance along y in each trial."),
    "z": ("Steady drift along z", "The arm drifts by the same distance along z in each trial."),
    "accelerating": (
        "Accelerating drift",
        f"The drift per trial grows evenly from 0 to rho over {RAMP_TRIALS} trials and then "
        "stays at rho. It is along x.",
    ),
    "warm-up": (
        "Warm-up drift",
        f"The arm is off by {RAMP_TRIALS} * rho * (1 - exp(-trial / {RAMP_TRIALS})): close to rho "
        f"per trial at first, then levelling off at {RAMP_TRIALS} * rho. It is along x.",
    ),
}


def _number(value: float | None, form: str = ".2f") -> str:
    return "none" if value is None else f"{value:{form}}"


def law_metric(kind: str, rows: Sequence[dict[str, Any]], seed: int) -> Metric:
    also = Maker(seed)
    size = len(rows)
    near = sum(_near(row["H_over_law"]) for row in rows)
    unsteady = kind in SHAPES
    ratios = [row["H_over_law"] for row in rows if row["H_over_law"] is not None]
    never = sum(row["runs_without_alarm"] for row in rows)
    runs = sum(row["runs"] for row in rows)
    name, words = _KIND_WORDS[kind]
    companions = [
        also(
            "H divided by the law, lowest and highest condition",
            (min(ratios), max(ratios)) if ratios else None,
            NUMBER,
            len(ratios),
            "conditions",
            " with a mean H",
        ),
        also("Runs without any alarm, all conditions", never, RUNS, runs, "runs"),
    ]
    if unsteady:
        own = [row["H_over_law_for_mean_rate"] for row in rows]
        known = [ratio for ratio in own if ratio is not None]
        companions += [
            also(
                "Conditions within 10% of the law, if rho is replaced by the mean drift per trial "
                "up to the mean H",
                sum(_near(ratio) for ratio in own),
                CONDITIONS,
                size,
                "conditions",
            ),
            also(
                "H divided by that law, lowest and highest condition",
                (min(known), max(known)) if known else None,
                NUMBER,
                len(known),
                "conditions",
                " with a mean H",
            ),
            also(
                "Conditions in which at least half of the runs would have had an alarm by then "
                "without any drift",
                sum(row["share_also_without_drift"] >= 0.5 for row in rows),
                CONDITIONS,
                size,
                "conditions",
            ),
        ]
    else:
        fit = None if never else fit_detection_law(rows)
        companions += [
            also("Law fitted to this drift: a", fit and fit.a, NUMBER, size, "conditions"),
            also("Law fitted to this drift: b", fit and fit.b, NUMBER, size, "conditions"),
            also("Law fitted to this drift: R^2", fit and fit.r_squared, NUMBER, size,
                 "conditions"),
        ]
    shown = [row for row in rows if row["sigma_mm"] == SIGMA_MM]
    columns = ["Drift rho (mm per trial)", "Noise / rho", "Mean H", "Law", "H / law"]
    if unsteady:
        columns += ["Mean drift per trial (mm)", "Law for that", "H / that law"]
    columns.append("Runs without an alarm")
    table = Table(
        f"The conditions with the demo's noise, {SIGMA_MM:g} mm. All {size} are in `metrics.json`",
        tuple(columns),
        tuple(
            (
                f"{row['rho_mm']:g}",
                _number(row["sigma_over_rho"]),
                _number(row["H_mean"]),
                _number(row["law"]),
                _number(row["H_over_law"]),
                *(
                    (
                        _number(row["mean_rate_mm"], ".4f"),
                        _number(row["law_for_mean_rate"]),
                        _number(row["H_over_law_for_mean_rate"]),
                    )
                    if unsteady
                    else ()
                ),
                f"{row['runs_without_alarm']} of {row['runs']}",
            )
            for row in shown
        ),
        seed,
        LABEL,
    )
    return Metric(
        key=f"law_{kind.replace('-', '_')}",
        name=f"{name} against the law",
        definition=f"{words} H is the mean number of trials until the first alarm. The value is "
        "the number of conditions (noise and rho) in which H is within 10% of the measured law "
        "H = 4.31 * (noise / rho)^0.555.",
        value=float(near),
        unit=CONDITIONS,
        target=f"at least {needed(size)} of {size}, which is when the law is said to hold",
        verdict=judge(float(near), lambda v: v >= needed(size)),
        sample_size=size,
        sample=f"{size} conditions, {runs} runs",
        seed=seed,
        label=LABEL,
        finding=law_finding(rows),
        companions=tuple(companions),
        tables=(table,),
        details=tuple(rows),
        limits=(
            "Gaussian noise, equal along x, y and z and independent from trial to trial. A real "
            "camera's noise is not like that.",
            *(
                ("The law was made for steady drift, so nothing in it promises a fit here.",)
                if unsteady
                else (
                    "With equal noise in all directions the detector cannot tell them apart, so "
                    "this checks the program more than the world. The metrics with rendered "
                    "pictures below test a camera that sees directions differently.",
                )
            ),
        ),
    )


def rendered_metric(axis: str, runs: Sequence[Played], seed: int) -> Metric:
    also = Maker(seed)
    trials = [run.alarm_trial for run in runs]
    undetected = trials.count(None)
    numbers = _all(trials)
    value = None if numbers is None else mean_of(numbers)
    expected = law(MEASURED_LAW, SIGMA_MM, RHO_MM)
    verdict = judge(value, lambda v: _near(v / expected), undetected)
    error = None
    if numbers is not None and len(numbers) > 1:
        error = float(np.std(numbers, ddof=1) / math.sqrt(len(numbers)))
    if value is None:
        finding = f"**No mean H:** {undetected} of {len(runs)} runs gave no alarm."
    else:
        fits = "fits" if verdict == MET else "does NOT fit"
        finding = f"**The law {fits} here:** H is {value / expected:.2f} times the law."
    return Metric(
        key=f"rendered_drift_{axis}",
        name=f"Drift along {axis} with rendered pictures",
        definition=f"Act 2 of the demo, with the drift of {RHO_MM} mm per trial along {axis}. The "
        "position is measured on drawn camera pictures, with noise of "
        f"{SIGMA_MM} mm added on each axis. The value is the mean trial of the first alarm of any "
        "kind.",
        value=value,
        unit=TRIALS,
        target=f"within 10% of the law's {expected:.2f} trials",
        verdict=verdict,
        sample_size=len(runs),
        sample=f"{len(runs)} runs",
        seed=seed,
        label=LABEL,
        undetected=undetected,
        finding=finding,
        companions=(
            also("Standard error of the mean", error, TRIALS, len(runs), "runs"),
            also(
                "Silent failures per run (mean)",
                mean_of([run.silent_failures for run in runs]),
                FAILURES,
                len(runs),
                "runs",
                f", {sum(run.silent_failures > 0 for run in runs)} with at least one",
            ),
        ),
        limits=(
            "One noise level and one drift rate. The pictures are perfect: no shadows, glare or "
            "lens errors.",
        ),
    )


# -- everything --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Seeds:
    """All seeds of this part. They come from a number that the older metrics do not use."""

    root: int
    calibration_levels: tuple[int, ...]
    sweeps: tuple[tuple[int, ...], ...]  # per noise level, one for each kind and drift rate
    spoof_runs: tuple[int, ...]  # the same for all types, so that they can be compared
    drift_runs: tuple[int, ...]  # the same for all directions

    @classmethod
    def of(cls, master: int, demo_runs: int) -> Seeds:
        # The older metrics use the first six children. The first six stay the same if a
        # seventh is drawn.
        root = child_seeds(master, 7)[6]
        sweep, spoof, drift = child_seeds(root, 3)
        levels, each = len(SIGMAS_MM), len(KINDS) * len(RHOS_MM)
        flat = child_seeds(sweep, levels * each)
        return cls(
            root=root,
            calibration_levels=tuple(child_seeds(CALIBRATION_SEED, 2 + levels)[2:]),
            sweeps=tuple(tuple(flat[i * each : (i + 1) * each]) for i in range(levels)),
            spoof_runs=tuple(child_seeds(spoof, demo_runs)),
            drift_runs=tuple(child_seeds(drift, demo_runs)),
        )


def measure(
    pool: Any, contract: TaskContract, master: int, demo_runs: int, sizes: Sizes
) -> Report:
    seeds = Seeds.of(master, demo_runs)
    levels = [
        pool.submit(sweep_level, sigma, calibration, own, sizes)
        for sigma, calibration, own in zip(
            SIGMAS_MM, seeds.calibration_levels, seeds.sweeps, strict=True
        )
    ]
    spoofs = {
        (mode, fresh): [pool.submit(play, 3, seed, fresh, mode, 0) for seed in seeds.spoof_runs]
        for mode in SPOOFS
        for fresh in (True, False)
    }
    drifts = {
        axis: [pool.submit(play, 2, seed, False, "replay", i) for seed in seeds.drift_runs]
        for i, axis in enumerate(AXES)
    }

    def results(jobs: Sequence[Any]) -> list[Any]:
        return [job.result() for job in jobs]

    rows = [row for level in results(levels) for row in level]
    metrics = (
        *(
            spoof_metric(m, results(spoofs[m, True]), results(spoofs[m, False]), master)
            for m in SPOOFS
        ),
        *(law_metric(kind, [r for r in rows if r["kind"] == kind], master) for kind in KINDS),
        *(rendered_metric(axis, results(drifts[axis]), master) for axis in AXES),
    )
    return Report(
        title="Wider evidence (simulation), added in Layer 9.1",
        notes=(
            "**Everything here is simulation too.** No real arm and no real camera was used.",
            "The part above is unchanged. Two limits it names are widened here: it says that one "
            "kind of spoof was measured, and here there are three. It says that the drift is "
            "steady along one line, and here there are other directions and drifts that are not "
            "steady.",
            "What counts as a met target, and when the law is said to hold, was fixed in "
            "`PLAN_layer9.1.md` before the measurement. No detector setting was changed.",
        ),
        metrics=metrics,
        setup={
            "label": LABEL.value,
            "contract": contract.task,
            "seeds": {
                "root": seeds.root,
                "calibration_levels": list(seeds.calibration_levels),
                "spoof_runs": list(seeds.spoof_runs),
                "drift_runs": list(seeds.drift_runs),
            },
            "runs_per_condition": sizes.sweep_runs,
            "longest_run_in_trials": sizes.run_trials,
            "demo_runs_per_type_and_direction": demo_runs,
            "ramp_trials": RAMP_TRIALS,
            "law_a_b": list(MEASURED_LAW),
            "law_margin": LAW_MARGIN,
            "share_of_conditions_needed": NEEDED_SHARE,
        },
    )
