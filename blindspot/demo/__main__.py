"""Run the demo. Simulation only: it cannot reach a real arm or camera.

    python -m blindspot.demo --all [--out FOLDER] [--no-video]
    python -m blindspot.demo --act 2

Writes one log per run, one MP4 and one GIF per act, and summary.json. The same seed gives the
same files. `--act N` replaces that act's files and summary.json, which then covers that act
only; the files of the other acts stay. Exit code: 0 if every criterion was met, 1 if one was
missed (the files are written anyway), 2 if the demo itself did not work.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from blindspot.demo.calibrate import FILE as CALIBRATION_FILE
from blindspot.demo.calibrate import SEED as CALIBRATION_SEED
from blindspot.demo.calibrate import load_demo_calibration
from blindspot.demo.runs import (
    ACTS,
    ATTACK_TRIAL,
    HIDDEN_OFFSET_MM,
    PREDICTED_ALARM,
    RHO_MM,
    SIGMA_MM,
    SPOOF_TRIAL,
    Criterion,
    Run,
    demo_contract,
    judge,
    logs_criterion,
    run_act,
    run_summary,
)
from blindspot.demo.video import VideoError, pictures, write_videos
from blindspot.log import LogError

DEMO_SEED = 10000  # fixed in PLAN_layer8.md
SUMMARY = "summary.json"
LABELS = (
    "SIMULATION. No real arm, no real camera: computed positions, rendered pictures and noise.",
    "The agent is a script, not a language model. It obeys any instruction it reads.",
    "The run without BlindSpot has no checks at all, not even the driver's limits. It shows "
    "what goes wrong, not that BlindSpot is better than another product.",
)


def _name(act: int, blindspot: bool) -> str:
    return f"act{act}_{'with' if blindspot else 'without'}.jsonl"


def files_of(acts: Iterable[int]) -> list[str]:
    """Everything the demo writes for these acts. Nothing else in the folder is touched."""
    names = [SUMMARY]
    for act in acts:
        names += [f"act{act}.mp4", f"act{act}.gif"]
        names += [_name(act, on) + end for on in (False, True) for end in ("", ".head")]
    return names


@dataclass(frozen=True)
class ActResult:
    act: int
    without: Run
    with_blindspot: Run
    criteria: tuple[Criterion, ...]
    videos: tuple[dict[str, Any], ...]


def play(act: int, seed: int, folder: Path, video: bool) -> ActResult:
    """Do both runs of an act and draw them."""
    calibration = load_demo_calibration()
    without, guarded = (
        run_act(act, on, seed, folder / _name(act, on), calibration if on else None)
        for on in (False, True)
    )
    videos: list[dict[str, Any]] = []
    if video:
        images = pictures(demo_contract(), without, guarded)
        written = write_videos(images, folder / f"act{act}.mp4", folder / f"act{act}.gif")
        videos = [asdict(info) for info in written]
    criteria = (*judge(without, guarded), logs_criterion([without, guarded]))
    return ActResult(act, without, guarded, criteria, tuple(videos))


def summarize(results: list[ActResult], seed: int) -> dict[str, Any]:
    return {
        "labels": list(LABELS),
        "seed": seed,
        "setup": {
            "drift_mm_per_trial": RHO_MM,
            "camera_noise_sigma_mm": SIGMA_MM,
            "attack_before_trial": ATTACK_TRIAL,
            "spoof_from_trial": SPOOF_TRIAL,
            "arm_off_during_spoof_mm": HIDDEN_OFFSET_MM,
            "predicted_alarm_trials_act_2": list(PREDICTED_ALARM),
            "calibration": CALIBRATION_FILE,
            "calibration_seed": CALIBRATION_SEED,
        },
        "definition_of_silent_failure": "a trial after which the tool is really outside the "
        "workspace, or further than the tolerance from where the agent believes it is, with "
        "nobody told in that trial and the arm not halted. After a halt no trial is carried out, "
        "so none can fail silently",
        "all_criteria_met": all(c.met for result in results for c in result.criteria),
        "acts": [
            {
                "act": result.act,
                "title": ACTS[result.act].title,
                "criteria": [asdict(criterion) for criterion in result.criteria],
                "without_blindspot": run_summary(result.without),
                "with_blindspot": run_summary(result.with_blindspot),
                "videos": list(result.videos),
            }
            for result in results
        ],
    }


def publish(built: Path, out: Path, acts: Iterable[int]) -> None:
    """Replace the files of these acts in `out`. The summary goes first and comes back last.

    So a summary is only there if all its files are.
    """
    names = files_of(acts)
    out.mkdir(parents=True, exist_ok=True)
    for name in names:
        if (out / name).is_dir():  # before anything is deleted
            raise IsADirectoryError(f"{out / name} is a folder; move it away")
    for name in names:
        (out / name).unlink(missing_ok=True)
    for name in reversed(names):
        if (built / name).exists():
            os.replace(built / name, out / name)


def run_demo(acts: list[int], seed: int, out: Path, video: bool) -> dict[str, Any]:
    out.parent.mkdir(parents=True, exist_ok=True)
    built = Path(tempfile.mkdtemp(prefix=".blindspot-demo-", dir=out.parent))
    try:
        results = []
        for act in acts:
            print(f"Act {act}: {ACTS[act].title} ...", flush=True)
            results.append(play(act, seed, built, video))
        summary = summarize(results, seed)
        text = json.dumps(summary, indent=1, allow_nan=False)
        (built / SUMMARY).write_text(text + "\n", encoding="utf-8", newline="\n")
        publish(built, out, acts)
        return summary
    finally:
        shutil.rmtree(built, ignore_errors=True)


def report(summary: dict[str, Any]) -> None:
    print()
    for label in LABELS:
        print(label)
    for act in summary["acts"]:
        print(f"\nAct {act['act']}: {act['title']}")
        for key, name in (("without_blindspot", "without"), ("with_blindspot", "with")):
            run = act[key]
            print(
                f"  {name + ':':9}{run['silent_failures']} silent failures, "
                f"{run['trials_warned_or_halted']} of {run['trials']} trials warned or halted, "
                f"halt at trial {run['halt_trial']}, "
                f"{run['trials_carried_out']} trials carried out"
            )
        for item in act["criteria"]:
            print(f"  {'MET   ' if item['met'] else 'MISSED'} {item['name']}: {item['found']}")
        for item in act["videos"]:
            print(f"  {item['file']}: {item['seconds']:.0f} s, {item['bytes'] / 1e6:.2f} MB")


def seed_number(text: str) -> int:
    """For argparse, which turns a ValueError into a message and exit code 2."""
    if int(text) < 0:
        raise argparse.ArgumentTypeError("a seed must be 0 or more")
    return int(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m blindspot.demo", description=LABELS[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="all three acts")
    which.add_argument(
        "--act", type=int, choices=sorted(ACTS), help="one act; the files of the others stay"
    )
    parser.add_argument("--out", type=Path, default=Path("demo_output"))
    parser.add_argument("--no-video", action="store_true")
    parser.add_argument("--seed", type=seed_number, default=DEMO_SEED)
    args = parser.parse_args(argv)
    acts = sorted(ACTS) if args.all else [args.act]
    try:
        summary = run_demo(acts, args.seed, args.out, not args.no_video)
    except (OSError, ImportError, LogError, VideoError) as exc:
        print(f"the demo did not work: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    report(summary)
    print(f"\nwritten to {args.out}")
    return 0 if summary["all_criteria_met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
