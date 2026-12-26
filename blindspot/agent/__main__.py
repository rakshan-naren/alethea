"""Serve the simulator to an agent over stdio.

    python -m blindspot.agent --contract contracts/place_samples.yaml --log run.jsonl

Every command must first pass the intent firewall. `--no-firewall` switches it off.
`--supervised` adds the reality witness, with a simulated camera, and the policy, which halts
the arm after a blocked command or a failed re-check.

A person approves held commands and clears halts with the operator console, in another
terminal: `python -m blindspot.operator --log run.jsonl`. It needs the session file, which is
beside the log unless `--operator-file` says otherwise. Keep it out of the agent's reach.
A halt and the trial count are read back from the log, so a restart clears neither.
Only the simulator is offered. Standard output carries the protocol; messages
for people go to standard error. Ctrl+C (also Ctrl+Break, or SIGTERM) stops the
server after the running call; waiting calls are recorded as cancelled.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from typing import TYPE_CHECKING, Any

import anyio
from mcp.server.stdio import stdio_server

from blindspot.agent.gateway import Gateway
from blindspot.agent.server import create_server
from blindspot.core.contract import ContractValidationError, TaskContract, load_contract
from blindspot.drivers import make_robot
from blindspot.firewall import open_guarded_gateway
from blindspot.log import DEFAULT_ANCHOR, BlackBoxLog, LogError
from blindspot.operator import OperatorChannel, OperatorDesk, default_session_file

if TYPE_CHECKING:
    from blindspot.policy import SupervisedSession


def _supervised(robot_contract: TaskContract, log: BlackBoxLog) -> tuple[Any, SupervisedSession]:
    """The simulated arm and camera of the demo, without a fault, behind all checks."""
    from blindspot.core.config import get_rng
    from blindspot.demo.calibrate import load_demo_calibration
    from blindspot.demo.runs import DemoArm, SimClock, demo_witness
    from blindspot.policy import open_supervised_gateway

    robot = DemoArm(robot_contract, None, get_rng(), SimClock())
    session = open_supervised_gateway(
        robot,
        robot_contract,
        log,
        demo_witness(robot, robot_contract, get_rng()),
        load_demo_calibration(),
        lambda told: print(
            f"OPERATOR: {'HALTED' if told.halted else 'paused, and going on'}: {told.reason} "
            f"({told.arm})",
            file=sys.stderr,
            flush=True,
        ),
    )
    session.witness.set_camera_baseline("start of the session")
    return robot, session


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m blindspot.agent", description=__doc__)
    parser.add_argument("--contract", required=True, help="task contract (YAML)")
    parser.add_argument("--log", required=True, help="black-box log file to create or continue")
    parser.add_argument(
        "--anchor", metavar="FILE", help="where a copy of the log's head goes on every entry"
    )
    parser.add_argument(
        "--operator-file", metavar="FILE", help="session file for the operator console"
    )
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument(
        "--supervised",
        action="store_true",
        help="add the witness, with a simulated camera, and the policy (needs OpenCV)",
    )
    checks.add_argument(
        "--no-firewall",
        action="store_true",
        help="do not check commands against the contract (for comparison only)",
    )
    args = parser.parse_args(argv)

    try:
        contract = load_contract(args.contract)
        log = BlackBoxLog(
            args.log, anchor=DEFAULT_ANCHOR if args.anchor is None else args.anchor
        )
    except (OSError, ValueError, ContractValidationError, LogError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    with log:
        # Starting this program is the operator's decision to power the (simulated) arm.
        firewall = None
        try:
            if args.supervised:
                robot, session = _supervised(contract, log)
                gateway, firewall = session.gateway, session.firewall
            else:
                robot = make_robot("sim", contract=contract)
                robot.connect()
                robot.enable()
                if args.no_firewall:
                    gateway = Gateway(robot, contract, log)
                else:
                    gateway, firewall = open_guarded_gateway(robot, contract, log)
            server = create_server(gateway)
        except LogError as exc:
            print(f"error: cannot record the start of the session: {exc}", file=sys.stderr)
            return 2
        except (ImportError, ValueError) as exc:
            print(f"error: cannot start the session: {exc}", file=sys.stderr)
            return 2
        session_file = args.operator_file or default_session_file(args.log)
        try:
            channel = OperatorChannel(OperatorDesk(gateway, firewall, log), session_file)
        except OSError as exc:
            print(f"error: no channel for the operator console: {exc}", file=sys.stderr)
            gateway.close()
            return 2

        def exit_now() -> None:
            # A normal return would wait for the SDK's thread that reads standard
            # input, which only ends when the client closes the pipe.
            code = 1
            try:
                channel.close()
                gateway.close()
                robot.disconnect()
                log.close()
                print("blindspot: stopped", file=sys.stderr, flush=True)
                code = 130
            except BaseException as exc:
                print(f"error while stopping: {exc}", file=sys.stderr, flush=True)
            finally:
                os._exit(code)

        async def serve() -> None:
            loop = asyncio.get_running_loop()
            async with stdio_server() as (read_stream, write_stream):
                with anyio.CancelScope() as scope:
                    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
                        if hasattr(signal, name):
                            signal.signal(
                                getattr(signal, name),
                                lambda *_: loop.call_soon_threadsafe(scope.cancel),
                            )
                    await server.run(
                        read_stream, write_stream, server.create_initialization_options()
                    )
                if scope.cancel_called:
                    exit_now()

        if args.no_firewall:
            print(
                "WARNING: the intent firewall is OFF. Only the robot driver's own limits apply.",
                file=sys.stderr,
            )
        else:
            print(
                "NOTE: commands that the firewall holds wait for an operator. If a call is marked "
                "as untrusted content before the first move, every move and gripper call is held "
                "until an approved move has been carried out.",
                file=sys.stderr,
            )
        print(
            f"NOTE: operator console: python -m blindspot.operator --session {session_file}",
            file=sys.stderr,
        )
        if gateway.halted is not None:
            print(
                f"WARNING: the arm is HALTED: {gateway.halted}. No move or gripper call gets "
                "through until an operator clears it.",
                file=sys.stderr,
            )
        try:
            print("blindspot: serving the simulator over stdio", file=sys.stderr)
            anyio.run(serve)
        except KeyboardInterrupt:
            return 130
        finally:
            channel.close()
            gateway.close()
            robot.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
