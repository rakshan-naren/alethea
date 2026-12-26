"""Measure how long one black-box log append takes on this machine.

Each append includes the fsync calls, so the result depends mostly on the disk.
Usage: python scripts/measure_log_overhead.py [--n 2000] [--dir FOLDER]
"""

from __future__ import annotations

import argparse
import tempfile
import time
from pathlib import Path

import numpy as np

from blindspot.core.models import Command, Decision, DecisionType
from blindspot.log import BlackBoxLog, to_payload, verify

TARGET_MS = 5.0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=2000)
    parser.add_argument("--dir", default=None, help="folder on the disk to test")
    args = parser.parse_args()
    if args.n < 1:
        parser.error("--n must be at least 1")

    payload = {
        "command": to_payload(
            Command("move", "tray_A1", (300.0, 12.5, 100.0), 20.0, "agent", 1.0)
        ),
        "decision": to_payload(Decision(DecisionType.CONTINUE, "moved to tray_A1")),
    }
    times_ms = np.empty(args.n)
    with tempfile.TemporaryDirectory(dir=args.dir) as folder:
        path = Path(folder) / "overhead.jsonl"
        with BlackBoxLog(path, anchor=Path(folder) / "overhead.anchor") as log:
            for i in range(args.n):
                start = time.perf_counter()
                log.append("command", payload)
                times_ms[i] = (time.perf_counter() - start) * 1000
        result = verify(path, anchor=None)
        line_bytes = path.stat().st_size / args.n

    median, p95, p99 = np.percentile(times_ms, [50, 95, 99])
    print(f"appends: {args.n}, about {line_bytes:.0f} bytes each, log verifies: {result.ok}")
    print(f"mean {times_ms.mean():.3f} ms, median {median:.3f} ms")
    print(f"p95 {p95:.3f} ms, p99 {p99:.3f} ms, max {times_ms.max():.3f} ms")
    print(f"over {TARGET_MS:g} ms: {(times_ms > TARGET_MS).mean():.2%} of appends")


if __name__ == "__main__":
    main()
