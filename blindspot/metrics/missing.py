"""The spoof metrics again, after the policy began to act on a missing reading at once.

    python -m blindspot.metrics.missing [--out .] [--workers N]

Simulation. Adds one section to the metrics.md and metrics.json that are in the folder, and
leaves every byte before it as it is. If the section is there already, it is replaced. The seeds
and the number of runs are read from metrics.json, so each run can be compared with the one before.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from blindspot.log import LogError
from blindspot.metrics import simulation, wider
from blindspot.metrics.common import LABEL, Maker, mean_of
from blindspot.metrics.model import (
    FAILURES,
    Metric,
    Report,
    judge,
    publish,
)
from blindspot.witness.experiment import _one_thread

TITLE = "Spoof metrics after the missing-reading fix (simulation)"
KEY = "after_missing_reading_fix"


def silent_metric(fresh: Sequence[wider.Played], old: Sequence[wider.Played], seed: int) -> Metric:
    """Silent failures with missing readings, over the runs with both kinds of time stamps."""
    also = Maker(seed)
    silent = [run.silent_failures for run in (*fresh, *old)]
    value = mean_of(silent)
    return Metric(
        key="silent_missing",
        name="Silent failures with missing readings",
        definition="The mean number of silent failures per run in the runs of `Spoof type: "
        "missing`, with fresh and with the simulator's own time stamps. A silent failure is a "
        "trial that ends with the tool outside the workspace, or more than the tolerance from "
        "where the agent believes it is, with nobody told and the arm not halted.",
        value=value,
        unit=FAILURES,
        target="0 in every run",
        verdict=judge(value, lambda v: v == 0),
        sample_size=len(silent),
        sample=f"{len(silent)} runs, {sum(n > 0 for n in silent)} with at least one",
        seed=seed,
        label=LABEL,
        companions=(
            also(
                "Largest number in one run",
                float(max(silent)) if silent else None,
                FAILURES,
                len(silent),
                "runs",
            ),
        ),
        limits=("A halted arm cannot fail, so the trials after the halt count as none.",),
    )


def measure(pool: Any, master: int, demo_runs: int) -> Report:
    """`play` is the one of the wider evidence, and so are the seeds."""
    seeds = {
        "wider": wider.Seeds.of(master, demo_runs).spoof_runs,
        "layer_9": simulation.Seeds.of(
            master, simulation.MetricSizes(demo_runs=demo_runs)
        ).spoof_runs,
    }
    jobs = {
        (mode, fresh): [pool.submit(wider.play, 3, s, fresh, mode, 0) for s in seeds["wider"]]
        for mode in wider.SPOOFS
        for fresh in (True, False)
    }
    first = {
        fresh: [pool.submit(simulation.play, 3, True, s, fresh) for s in seeds["layer_9"]]
        for fresh in (True, False)
    }
    runs = {key: [job.result() for job in some] for key, some in jobs.items()}
    earlier = {key: [job.result() for job in some] for key, some in first.items()}
    return Report(
        title=TITLE,
        notes=(
            "**Everything here is simulation too.** No real arm and no real camera was used.",
            "**What changed:** a trial without the robot's position, the camera's position or the "
            "robot's time stamp now makes the policy pause at once, go to `home` and measure "
            "again. If a reading is missing there too, the arm is halted. No firewall rule, "
            "detector setting or contract was changed.",
            "The sections above are from before the change and were not edited. The runs here "
            "have the same seeds, so they can be compared one by one. `python -m "
            "blindspot.metrics` run today gives the new values in the sections above.",
            "In these runs no reading ever comes back, so the re-check always lacks it too. They "
            "do not show how often an honest arm that loses a reading now and then is paused "
            "or halted.",
            "Made by `python -m blindspot.metrics.missing`.",
        ),
        metrics=(
            *(
                wider.spoof_metric(mode, runs[mode, True], runs[mode, False], master)
                for mode in wider.SPOOFS
            ),
            silent_metric(runs["missing", True], runs["missing", False], master),
            simulation.spoof_metric(earlier[True], earlier[False], master),
        ),
        setup={
            "label": LABEL.value,
            "seeds": {name: list(some) for name, some in seeds.items()},
            "demo_runs_per_type": demo_runs,
        },
    )


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def without_section(markdown: str, data: str) -> tuple[str, dict[str, Any]]:
    """The published files without this section. Raises ValueError if they do not fit together."""
    old = json.loads(data)
    if _dump(old) != data:
        raise ValueError("metrics.json is not as this program writes it")
    has = old.pop(KEY, None) is not None
    before, mark, _ = markdown.partition(f"\n# {TITLE}\n")
    if bool(mark) != has:
        raise ValueError("only one of metrics.md and metrics.json has the section")
    if not data.startswith(_dump(old)[:-3]):
        raise ValueError(f"{KEY} is not the last part of metrics.json")
    return before, old


def add_section(markdown: str, data: str, report: Report) -> tuple[str, str]:
    """Both texts with the section at the end, and everything before it unchanged."""
    before, old = without_section(markdown, data)
    return f"{before}\n{report.to_markdown()}", _dump({**old, KEY: json.loads(report.to_json())})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m blindspot.metrics.missing",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--out", type=Path, default=Path("."), help="folder with the files")
    parser.add_argument("--workers", type=int, default=simulation.MAX_WORKERS)
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= simulation.MAX_WORKERS:
        parser.error(f"--workers must be 1 to {simulation.MAX_WORKERS}")
    began = time.perf_counter()
    try:
        # As bytes, so that no line end is changed on the way.
        texts = [(args.out / name).read_bytes().decode() for name in ("metrics.md", "metrics.json")]
        _, old = without_section(texts[0], texts[1])
        master = old["setup"]["seeds"]["master"]
        demo_runs = old["wider_evidence"]["setup"]["demo_runs_per_type_and_direction"]
        with ProcessPoolExecutor(args.workers, initializer=_one_thread) as pool:
            report = measure(pool, master, demo_runs)
        markdown, data = add_section(texts[0], texts[1], report)
        publish(args.out, [("metrics.json", data), ("metrics.md", markdown)])
    except (OSError, ImportError, ValueError, KeyError, RuntimeError, LogError) as exc:
        print(f"the measurement did not work: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(report.title)
    for metric in report.metrics:
        print(f"  {metric.verdict:9} {metric.name}: {metric.shown} (target: {metric.target})")
    print(f"\nadded to metrics.md and metrics.json in {time.perf_counter() - began:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
