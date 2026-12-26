"""Measure the key metrics.

    python -m blindspot.metrics [--seed 12000] [--out .] [--workers N]

Simulation. Writes metrics.json, metrics.md and metrics_timing.md. The same seed gives the same
metrics.md, byte for byte. A missed target is reported as missed; the exit code is 0 as long as
the measurement itself worked.

    python -m blindspot.metrics --real-arm --i-have-adult-supervision --contract FILE
        --camera-setup FILE --tool-length-mm N [--can can0]

UNVERIFIED: moves a real arm. It has never been run with one. See DECISIONS.md, "Layer 9".
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from blindspot.demo.__main__ import seed_number
from blindspot.log import LogError
from blindspot.metrics import real_arm, simulation

REAL_ARM_ONLY = ("i_have_adult_supervision", "contract", "camera_setup", "tool_length_mm", "can")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m blindspot.metrics",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,  # half a safety flag is not one
    )
    parser.add_argument("--seed", type=seed_number, default=simulation.MASTER_SEED)
    parser.add_argument("--out", type=Path, default=Path("."), help="folder for the files")
    parser.add_argument("--workers", type=int, help=f"processes, 1 to {simulation.MAX_WORKERS}")
    real = parser.add_argument_group("real arm (UNVERIFIED)")
    real.add_argument("--real-arm", action="store_true", help="move a real arm")
    real.add_argument("--i-have-adult-supervision", action="store_true")
    real.add_argument("--contract", type=Path, help="task contract with measured positions")
    real.add_argument("--camera-setup", type=Path, help="YAML file: camera_index, lens, layout")
    real.add_argument("--tool-length-mm", type=float, help="from the J6 point to the tool tip")
    real.add_argument("--can", help="CAN interface (default: can0)")
    return parser


def _real_arm(args: argparse.Namespace, outside: real_arm.Outside) -> int:
    try:
        job = real_arm.prepare(
            supervised=args.i_have_adult_supervision,
            contract_path=args.contract,
            camera_path=args.camera_setup,
            tool_length_mm=args.tool_length_mm,
            can_name=args.can if args.can is not None else "can0",
            out=args.out,
            seed=args.seed,
            outside=outside,
        )
    except (real_arm.Refusal, ImportError) as exc:
        print(f"refused, nothing was opened: {exc}", file=sys.stderr)
        return 2
    return real_arm.run(job, outside)


def main(argv: list[str] | None = None, outside: real_arm.Outside | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.real_arm:
        if args.workers is not None:
            parser.error("--workers is for the simulation")
        return _real_arm(args, outside if outside is not None else real_arm.Outside())
    # By identity, since a tool length of 0 equals False.
    if given := [n for n in REAL_ARM_ONLY if not any(getattr(args, n) is v for v in (None, False))]:
        names = ", ".join(f"--{name.replace('_', '-')}" for name in given)
        parser.error(f"only with --real-arm: {names}")
    workers = simulation.MAX_WORKERS if args.workers is None else args.workers
    if not 1 <= workers <= simulation.MAX_WORKERS:
        parser.error(f"--workers must be 1 to {simulation.MAX_WORKERS}")
    began = time.perf_counter()
    try:
        report, delays = simulation.measure(args.seed, workers=workers)
        simulation.write(args.out, report, delays)
    except (OSError, ImportError, ValueError, RuntimeError, LogError) as exc:
        print(f"the measurement did not work: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(report.title)
    for metric in (*report.metrics, *(report.wider.metrics if report.wider else ())):
        print(
            f"  {metric.verdict:9} {metric.name}: {metric.shown} "
            f"(target: {metric.target}; {metric.label.value})"
        )
    print(f"\nwrote {', '.join(simulation.FILES)} in {time.perf_counter() - began:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
