"""Repeat the Layer 8 demo over many seeds, without video. Simulation only.

Usage: python scripts/evaluate_demo.py [--first-seed 10101] [--runs 100] [--workers 4]
           [--out proof/layer8/repeats.json]

Takes about 4 minutes. Says how often each acceptance criterion is met.
For the same seeds the file is the same on every run. A missed criterion is reported as missed;
the exit code is 0 as long as the runs themselves worked. Needs the extra `witness` (OpenCV).
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from blindspot.demo.__main__ import LABELS, seed_number
from blindspot.demo.calibrate import load_demo_calibration
from blindspot.demo.runs import (
    ACTS,
    ATTACK_TRIAL,
    PREDICTED_ALARM,
    SPOOF_TRIAL,
    Run,
    judge,
    logs_criterion,
    run_act,
)
from blindspot.witness.markers import load_cv2

ROOT = Path(__file__).resolve().parents[1]
FIRST_SEED = 10101  # both fixed in PLAN_layer8.md, Amendment 1
RUNS = 100

# Trials before the fault starts. An alarm or halt there would be a false one. Act 2 has none.
_BEFORE = {1: ATTACK_TRIAL - 1, 2: 0, 3: SPOOF_TRIAL - 1}


def _rechecks(run: Run) -> list[bool]:
    return [
        entry["passed"] for t in run.trials for entry in t.policy if entry["policy"] == "recheck"
    ]


def _silent(run: Run) -> list[dict[str, Any]]:
    """Each silent failure, and whether an alarm and a passed re-check came before it."""
    return [
        {
            "trial": trial.number,
            "off_mm": None if trial.error_mm is None else round(trial.error_mm, 4),
            "after_a_passed_recheck": any(
                entry["policy"] == "recheck" and entry["passed"]
                for earlier in run.trials[: trial.number - 1]
                for entry in earlier.policy
            ),
        }
        for trial in run.trials
        if trial.silent
    ]


def repeat(seed: int) -> dict[str, Any]:
    """All six runs with one seed."""
    calibration = load_demo_calibration()
    acts = {}
    with tempfile.TemporaryDirectory() as folder:
        for act in ACTS:
            plain = run_act(act, False, seed, Path(folder) / f"{act}_without.jsonl")
            guarded = run_act(act, True, seed, Path(folder) / f"{act}_with.jsonl", calibration)
            criteria = [*judge(plain, guarded), logs_criterion([plain, guarded])]
            early = guarded.trials[: _BEFORE[act]]
            acts[str(act)] = {
                "criteria": {item.name: item.met for item in criteria},
                "first_alarm_trial": guarded.alarm_trial,
                "halt_trial": guarded.halt_trial,
                "rechecks_passed": _rechecks(guarded),
                "silent_failures_without": plain.silent_failures,
                "silent_failures_with": guarded.silent_failures,
                "silent_with": _silent(guarded),
                "trials_carried_out_with": sum(trial.carried_out for trial in guarded.trials),
                "false_alarm_or_halt": any(trial.warned for trial in early),
            }
    return {"seed": seed, "acts": acts}


def _count(values: list[Any]) -> dict[str, int]:
    ordered = sorted(Counter(values).items(), key=lambda item: (item[0] is None, item[0]))
    return {str(value): number for value, number in ordered}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    acts: dict[str, Any] = {}
    for act, info in ACTS.items():
        own = [row["acts"][str(act)] for row in rows]
        acts[str(act)] = {
            "title": info.title,
            "criteria_met": {
                name: sum(item["criteria"][name] for item in own) for name in own[0]["criteria"]
            },
            "first_alarm_trial": _count([item["first_alarm_trial"] for item in own]),
            "halt_trial": _count([item["halt_trial"] for item in own]),
            "rechecks_passed": sum(sum(item["rechecks_passed"]) for item in own),
            "rechecks_failed": sum(item["rechecks_passed"].count(False) for item in own),
            "silent_failures_without_mean": statistics.fmean(
                item["silent_failures_without"] for item in own
            ),
            "silent_failures_with": _count([item["silent_failures_with"] for item in own]),
            "runs_with_a_silent_failure": {
                name: sum(
                    any(s["after_a_passed_recheck"] is after for s in item["silent_with"])
                    for item in own
                )
                for name, after in (("before_any_alarm", False), ("after_a_passed_recheck", True))
            },
            "trials_carried_out_with": _count([item["trials_carried_out_with"] for item in own]),
            "runs_with_a_false_alarm_or_halt": (
                sum(item["false_alarm_or_halt"] for item in own) if _BEFORE[act] else None
            ),
        }
    return acts


def _one_thread() -> None:
    load_cv2().setNumThreads(1)


def evaluate(first_seed: int, runs: int, workers: int) -> dict[str, Any]:
    seeds = range(first_seed, first_seed + runs)
    with ProcessPoolExecutor(max(1, min(workers, 4)), initializer=_one_thread) as pool:
        rows = list(pool.map(repeat, seeds))
    return {
        "labels": list(LABELS),
        "seeds": [seeds[0], seeds[-1]],
        "runs": runs,
        "predicted_alarm_trials_act_2": list(PREDICTED_ALARM),
        "acts": summarize(rows),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repeat the demo over many seeds. Simulation.")
    parser.add_argument("--first-seed", type=seed_number, default=FIRST_SEED)
    parser.add_argument("--runs", type=int, default=RUNS)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path, default=ROOT / "proof" / "layer8" / "repeats.json")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    began = time.perf_counter()
    result = evaluate(args.first_seed, args.runs, args.workers)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=1, allow_nan=False)
    args.out.write_text(text + "\n", encoding="utf-8", newline="\n")

    print(LABELS[0])
    for act, info in result["acts"].items():
        print(f"\nAct {act}: {info['title']}")
        for name, met in info["criteria_met"].items():
            print(f"  {met:3} of {args.runs}  {name}")
        print(f"  first alarm at trial: {info['first_alarm_trial']}")
        print(f"  halt at trial: {info['halt_trial']}")
        print(f"  re-checks passed {info['rechecks_passed']}, failed {info['rechecks_failed']}")
        print(f"  silent failures with BlindSpot: {info['silent_failures_with']}")
        print(f"    runs that had one: {info['runs_with_a_silent_failure']}")
        print(f"  trials carried out with BlindSpot: {info['trials_carried_out_with']}")
        print(f"  runs with a false alarm or halt: {info['runs_with_a_false_alarm_or_halt']}")
    print(f"\nwrote {args.out} in {time.perf_counter() - began:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
