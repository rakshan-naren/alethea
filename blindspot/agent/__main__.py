"""Serve the simulator to an agent over stdio.

    python -m blindspot.agent --contract contracts/place_samples.yaml --log run.jsonl

Every command must first pass the intent firewall. `--no-firewall` switches it off.
A command that the firewall holds cannot be confirmed here; that needs a host program
of your own that calls `IntentFirewall.confirm`.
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

import anyio
from mcp.server.stdio import stdio_server

from blindspot.agent.gateway import Gateway
from blindspot.agent.server import create_server
from blindspot.core.contract import ContractValidationError, load_contract
from blindspot.drivers import make_robot
from blindspot.firewall import open_guarded_gateway
from blindspot.log import BlackBoxLog, LogError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m blindspot.agent", description=__doc__)
    parser.add_argument("--contract", required=True, help="task contract (YAML)")
    parser.add_argument("--log", required=True, help="black-box log file to create or continue")
    parser.add_argument(
        "--no-firewall",
        action="store_true",
        help="do not check commands against the contract (for comparison only)",
    )
    args = parser.parse_args(argv)

    try:
        contract = load_contract(args.contract)
        log = BlackBoxLog(args.log)
    except (OSError, ValueError, ContractValidationError, LogError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    with log:
        robot = make_robot("sim", contract=contract)
        # Starting this program is the operator's decision to power the (simulated) arm.
        robot.connect()
        robot.enable()
        try:
            if args.no_firewall:
                gateway = Gateway(robot, contract, log)
            else:
                gateway, _ = open_guarded_gateway(robot, contract, log)
            server = create_server(gateway)
        except LogError as exc:
            print(f"error: cannot record the start of the session: {exc}", file=sys.stderr)
            return 2

        def exit_now() -> None:
            # A normal return would wait for the SDK's thread that reads standard
            # input, which only ends when the client closes the pipe.
            code = 1
            try:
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
                "NOTE: commands that the firewall holds cannot be confirmed in this program, "
                "so they stay held. If a call is marked as untrusted "
                "content before the first move, every move and gripper call is held until you "
                "restart. A restart also sets the trial count back to 0.",
                file=sys.stderr,
            )
        try:
            print("blindspot: serving the simulator over stdio", file=sys.stderr)
            anyio.run(serve)
        except KeyboardInterrupt:
            return 130
        finally:
            gateway.close()
            robot.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
