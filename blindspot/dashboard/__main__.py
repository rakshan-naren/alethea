"""Show the Layer 3 drivers in a browser.

    python -m blindspot.dashboard [--port 8765] [--contract FILE]

Listens on 127.0.0.1 only. Uses the simulator and a mocked PiPER SDK: it cannot
reach a real arm. Ctrl+C stops it.
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

import yaml

from blindspot.core.contract import load_contract
from blindspot.dashboard.server import DashboardServer
from blindspot.dashboard.session import REPO_ROOT, DashboardError, Session
from blindspot.dashboard.suite import SuiteRunner
from blindspot.drivers import DriverError

DEFAULT_PORT = 8765
DEFAULT_CONTRACT = REPO_ROOT / "contracts" / "place_samples.yaml"


def contract_label(path: Path) -> str:
    """A name for the page: relative to the repository, or else only the file name."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m blindspot.dashboard",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="0 picks a free port")
    parser.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT, help="YAML file")
    args = parser.parse_args(argv)

    session = None
    try:
        session = Session(load_contract(args.contract), contract_label(args.contract))
        server = DashboardServer(session, SuiteRunner(), args.port)
    except (OSError, ValueError, yaml.YAMLError, DashboardError, DriverError) as exc:
        if session is not None:
            session.close()
        print(f"error: {exc}", file=sys.stderr)
        return 2

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)
    try:
        print(f"BlindSpot dashboard: {server.url}", flush=True)
        print("Simulator and mocked PiPER only. Ctrl+C stops it.", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
