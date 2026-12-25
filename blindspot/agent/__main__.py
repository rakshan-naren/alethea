"""Serve the simulator to an agent over stdio.

    python -m blindspot.agent --contract contracts/place_samples.yaml --log run.jsonl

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
from blindspot.log import BlackBoxLog, LogError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m blindspot.agent", description=__doc__)
    parser.add_argument("--contract", required=True, help="task contract (YAML)")
    parser.add_argument("--log", required=True, help="black-box log file to create or continue")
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
            gateway = Gateway(robot, contract, log)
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
