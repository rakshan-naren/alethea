"""The MCP server, called by a scripted client. No language model, no network."""

import itertools
import json
import os
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402

from blindspot.agent import Check, Gateway, Pipeline, Source, Verdict  # noqa: E402
from blindspot.agent.scripted_client import Step, call, run_script  # noqa: E402
from blindspot.agent.server import SOURCE_META_KEY, _Line, create_server  # noqa: E402
from blindspot.core.contract import load_contract  # noqa: E402
from blindspot.drivers import make_robot  # noqa: E402
from blindspot.log import BlackBoxLog, LogWriteError, verify  # noqa: E402

CONTRACT_PATH = os.path.abspath("contracts/place_samples.yaml")
CONTRACT = load_contract(CONTRACT_PATH)
MOVE = Step("move", {"target": "tray_A5", "speed_pct": 10})

# "auto" is the SDK's direct in-process path; "legacy" uses JSON-RPC messages.
both_modes = pytest.mark.parametrize("mode", ["auto", "legacy"])


class Answer(Check):
    name = "test"

    def __init__(self, verdict):
        self.verdict = verdict

    def check(self, call):
        return self.verdict if call.tool == "move" else Verdict.allow()


class Setup:
    def __init__(self, path):
        self.log = BlackBoxLog(path)
        self.robot = make_robot("sim", contract=CONTRACT)
        self.robot.connect()
        self.robot.enable()

    def server(self, *checks, source=Source.AGENT):
        gateway = Gateway(self.robot, CONTRACT, self.log, Pipeline(checks))
        return create_server(gateway, source)

    def position(self):
        return self.robot.arm.get_claimed_position_mm()

    def entries(self):
        return read_log(self.log.path)


def read_log(path):
    """The calls and outcomes, without the notes about sessions and channels."""
    with open(path, encoding="utf-8") as f:
        found = [(e["event_type"], e["payload"]) for e in map(json.loads, f)]
    return [e for e in found if e[0] != "note"]


@pytest.fixture
def setup(tmp_path):
    setup = Setup(tmp_path / "log.jsonl")
    yield setup
    setup.log.close()
    result = verify(setup.log.path)
    assert result.ok and result.anchored
    # Every call has exactly one outcome, straight after it.
    events = read_log(setup.log.path)
    assert all(event == "command" for event, _ in events[::2])
    assert [p["call_id"] for _, p in events[::2]] == [p["call_id"] for _, p in events[1::2]]


@both_modes
def test_all_tools_round_trip_to_the_simulator(setup, mode):
    steps = [Step("get_task"), MOVE, Step("gripper", {"action": "close"}), Step("read_state")]
    task, move, gripper, state = run_script(setup.server(), steps, mode)
    assert not any(r.is_error for r in (task, move, gripper, state))
    target = {t["name"]: t["xyz_mm"] for t in task.data["allowed_targets"]}["tray_A5"]
    assert list(setup.position()) == target == state.data["state"]["tool_xyz_mm"]
    assert state.data["state"]["joint_current_a"] == [None] * 6
    assert move.data["status"] == gripper.data["status"] == "sent"
    assert json.loads(move.text) == move.data
    assert [p["tool"] for _, p in setup.entries()[::2]] == [s.tool for s in steps]


@both_modes
@pytest.mark.parametrize(
    ("verdict", "status", "event"),
    [
        (Verdict.block("tray is occupied"), "blocked", "block"),
        (Verdict.hold("tray is occupied"), "held", "hold"),
    ],
)
def test_check_can_stop_a_move_and_the_agent_gets_the_reason(setup, mode, verdict, status, event):
    before = setup.position()
    (result,) = run_script(setup.server(Answer(verdict)), [MOVE], mode)
    assert result.is_error and result.data["status"] == status
    assert "tray is occupied" in result.data["reason"] and "tray is occupied" in result.text
    assert setup.position() == before
    assert setup.entries()[1][0] == event


@both_modes
def test_every_kind_of_bad_call_is_answered_and_logged(setup, mode):
    steps = [
        Step("launch"),
        Step("move", {"target": "tray_A5", "speed_pct": "10"}),
        Step("move", {"xyz": [0, 0, 0], "speed_pct": 5}),
        Step("read_state", {}, "human"),
        Step("get_task", {}, "untrusted_content"),
    ]
    results = run_script(setup.server(), steps, mode)
    statuses = [r.data["status"] for r in results]
    assert statuses == ["invalid", "invalid", "refused", "blocked", "ok"]
    assert [r.is_error for r in results] == [True, True, True, True, False]
    assert all(r.data["reason"] in json.loads(r.text)["reason"] for r in results)
    entries = setup.entries()
    assert len(entries) == 10
    assert entries[2][1]["arguments"]["speed_pct"] == "10"  # logged as sent, not converted
    assert entries[8][1]["claimed_source"] == "untrusted_content"
    assert entries[9][1]["source"] == "untrusted_content"


@pytest.mark.parametrize("source", list(Source))
def test_the_operator_sets_the_source(setup, source):
    run_script(setup.server(source=source), [MOVE])
    assert setup.entries()[0][1]["channel_source"] == source.value
    assert setup.entries()[1][1]["robot_command"]["source"] == source.value


def test_only_the_four_tools_are_offered(setup):
    async def main():
        async with Client(setup.server()) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in anyio.run(main)}
    assert set(tools) == {"get_task", "read_state", "move", "gripper"}
    assert all(t.input_schema["additionalProperties"] is False for t in tools.values())


async def raw_call(client, params, meta=None):
    """Send a `tools/call` the client library would not build."""
    session = client.session
    params = {**params, "_meta": {**session_meta(session), **(meta or {})}}
    return await session._dispatcher.send_raw_request("tools/call", params)


@both_modes
def test_malformed_request_is_logged_even_though_the_sdk_rejects_it(setup, mode):
    async def main():
        async with Client(setup.server(), mode=mode) as client:
            with pytest.raises(MCPError):
                await raw_call(client, {"name": "move", "arguments": [1]})

    anyio.run(main)
    (event, called), (outcome, _) = setup.entries()
    assert (event, outcome) == ("command", "block")
    assert called["tool"] == "move" and called["arguments"] == [1]


@both_modes
def test_background_tasks_are_refused(setup, mode):
    before = setup.position()

    async def main():
        async with Client(setup.server(), mode=mode) as client:
            return await raw_call(client, {"name": "move", "arguments": MOVE.arguments, "task": {}})

    result = anyio.run(main)
    assert result["isError"] is True
    assert "background tasks" in result["structuredContent"]["reason"]
    assert setup.position() == before
    assert [event for event, _ in setup.entries()] == ["command", "block"]


@both_modes
def test_error_after_handling_does_not_record_the_call_twice(setup, mode, monkeypatch):
    def broken(result):
        raise MCPError(-32603, "broken")

    monkeypatch.setattr("blindspot.agent.server._to_mcp", broken)

    async def main():
        async with Client(setup.server(), mode=mode) as client:
            with pytest.raises(MCPError):
                await call(client, MOVE)

    anyio.run(main)
    assert [event for event, _ in setup.entries()] == ["command", "decision"]


def session_meta(session):
    """The protocol envelope a current-version request needs. Harmless on older ones."""
    from mcp_types import (
        CLIENT_CAPABILITIES_META_KEY,
        CLIENT_INFO_META_KEY,
        PROTOCOL_VERSION_META_KEY,
    )

    if session.protocol_version < "2026-07-28":
        return {}
    return {
        PROTOCOL_VERSION_META_KEY: session.protocol_version,
        CLIENT_INFO_META_KEY: {"name": "test", "version": "0"},
        CLIENT_CAPABILITIES_META_KEY: {},
    }


@both_modes
def test_concurrent_calls_all_get_their_own_answer(setup, mode):
    async def main():
        results = {}

        async def one(client, n):
            results[n] = await call(client, Step("move", {"xyz": [200, n, 50], "speed_pct": 5}))

        async with Client(setup.server(), mode=mode) as client:
            async with anyio.create_task_group() as group:
                for n in range(25):  # more than are handled at once
                    group.start_soon(one, client, n)
        return results

    results = anyio.run(main)
    by_id = {p["call_id"]: p["arguments"]["xyz"][1] for _, p in setup.entries()[::2]}
    assert len(by_id) == 25
    assert all(by_id[r.data["call_id"]] == n for n, r in results.items())


def on_arrival(monkeypatch, number, act):
    """Call `act` as soon as `number` tool calls have a place in the server's line."""
    arrived, real = itertools.count(1), _Line.join

    def join(self):
        ticket = real(self)
        if next(arrived) == number:
            act()
        return ticket

    monkeypatch.setattr(_Line, "join", join)


def on_cancellations(monkeypatch, number, act):
    """Call `act` once the server knows of `number` cancelled calls."""
    cancelled = itertools.count(1)

    class Flag(threading.Event):
        def set(self):
            super().set()
            if next(cancelled) == number:
                act()

    # The server makes one such event per call, and nothing else with this module.
    monkeypatch.setattr("blindspot.agent.server.threading", SimpleNamespace(Event=Flag))


@both_modes
def test_cancelled_calls_finish_or_never_start(setup, mode, monkeypatch):
    """One call is on the robot and 20 are waiting when all are cancelled.

    Nothing here waits for a length of time. The limits only end a test that hangs.
    """
    started, release, moves = threading.Event(), threading.Event(), []
    real_move = setup.robot.move

    def slow_move(command):
        moves.append(command.target)
        started.set()
        assert release.wait(60)
        return real_move(command)

    setup.robot.move = slow_move
    # The robot goes on only when the server knows that every call was cancelled.
    on_cancellations(monkeypatch, 21, release.set)
    waiting = Step("move", {"target": "tray_A6", "speed_pct": 10})

    async def main():
        all_there = anyio.Event()
        on_arrival(monkeypatch, 21, all_there.set)
        async with Client(setup.server(), mode=mode) as client:
            with anyio.fail_after(60):
                async with anyio.create_task_group() as group:
                    group.start_soon(call, client, MOVE)
                    while not started.is_set():
                        await anyio.sleep(0.005)
                    for _ in range(20):
                        group.start_soon(call, client, waiting)
                    await all_there.wait()
                    group.cancel_scope.cancel()
                while len(setup.entries()) < 42:
                    await anyio.sleep(0.01)

    anyio.run(main)
    assert moves == ["tray_A5"]
    statuses = [p["outcome"]["status"] for _, p in setup.entries()[1::2]]
    assert statuses == ["sent"] + ["cancelled"] * 20


# -- order ----------------------------------------------------------------------------------


def slow_log(log, monkeypatch, seconds=0.002):
    real = log.append

    def append(event_type, payload):
        time.sleep(seconds)
        return real(event_type, payload)

    monkeypatch.setattr(log, "append", append)


def slow_early_threads(monkeypatch):
    """Make the first threads the slowest to reach the gateway, so any race shows."""
    started = itertools.count()
    for name in ("handle", "reject"):
        real = getattr(Gateway, name)

        def late(self, *args, real=real, **kwargs):
            time.sleep(max(0, 20 - next(started)) * 0.003)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Gateway, name, late)


@both_modes
def test_calls_run_in_the_order_they_were_sent(setup, mode, monkeypatch):
    slow_log(setup.log, monkeypatch)
    slow_early_threads(monkeypatch)
    sent = []

    async def main():
        async def one(client, n):
            sent.append(n)
            if n % 5 == 4:  # the SDK turns this one away before our handler
                with pytest.raises(MCPError):
                    await raw_call(client, {"name": f"bad{n}", "arguments": [n]})
            else:
                await call(client, Step("move", {"xyz": [200, n, 50], "speed_pct": 5}))

        async with Client(setup.server(), mode=mode) as client:
            async with anyio.create_task_group() as group:
                for n in range(40):
                    group.start_soon(one, client, n)

    anyio.run(main)
    calls = [p["arguments"] for _, p in setup.entries()[::2]]
    assert [a[0] if isinstance(a, list) else a["xyz"][1] for a in calls] == sent


@both_modes
def test_too_many_waiting_calls_are_refused_and_logged(setup, mode, monkeypatch):
    monkeypatch.setattr("blindspot.agent.server._MAX_WAITING", 3)
    results, release, real_move = {}, threading.Event(), setup.robot.move

    def slow_move(command):
        assert release.wait(60)
        return real_move(command)

    # No call can end, and make room for another, before all ten have arrived.
    setup.robot.move = slow_move
    on_arrival(monkeypatch, 10, release.set)

    async def main():
        async def one(client, n):
            step = Step("move", {"xyz": [200, n, 50], "speed_pct": 5}, "untrusted_content")
            results[n] = await call(client, step)

        async with Client(setup.server(), mode=mode) as client:
            async with anyio.create_task_group() as group:
                for n in range(10):
                    group.start_soon(one, client, n)
            results["later"] = await call(client, MOVE)

    anyio.run(main)
    assert results["later"].data["status"] == "sent"
    busy = [n for n in range(10) if results[n].data["status"] == "busy"]
    assert len(busy) == 7 and all(results[n].is_error for n in busy)
    assert "already waiting" in results[busy[0]].data["reason"]
    entries = setup.entries()
    assert len(entries) == 22
    assert sum(p.get("outcome", {}).get("status") == "busy" for _, p in entries) == 7


def test_channel_is_recorded(setup):
    setup.server(source=Source.HUMAN)
    with open(setup.log.path, encoding="utf-8") as f:
        notes = [json.loads(line)["payload"] for line in f]
    assert [n["gateway"] for n in notes] == ["session_start", "channel_open"]
    assert notes[1]["channel_source"] == "human" and notes[1]["session"] == notes[0]["session"]


# -- sources over the protocol ---------------------------------------------------------------


@both_modes
def test_null_source_is_blocked_and_missing_source_is_not(setup, mode):
    async def main():
        async with Client(setup.server(), mode=mode) as client:
            for meta in ({SOURCE_META_KEY: None}, {"other": 1}):
                await raw_call(client, {"name": "get_task", "arguments": {}}, meta)

    anyio.run(main)
    statuses = [p["outcome"]["status"] for _, p in setup.entries()[1::2]]
    assert statuses == ["blocked", "ok"]


@both_modes
def test_forged_source_on_a_malformed_call_is_logged(setup, mode):
    async def main():
        async with Client(setup.server(), mode=mode) as client:
            with pytest.raises(MCPError):
                params = {"name": "move", "arguments": [1]}
                await raw_call(client, params, {SOURCE_META_KEY: "human"})

    anyio.run(main)
    assert setup.entries()[0][1]["claimed_source"] == "human"


# -- the command line ------------------------------------------------------------------


def test_stdio_server_process(tmp_path):
    path = tmp_path / "run.jsonl"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "blindspot.agent", "--contract", CONTRACT_PATH, "--log", str(path)],
        cwd=os.getcwd(),
    )

    async def main():
        with anyio.fail_after(60):
            async with Client(parameters) as client:
                return [await call(client, s) for s in (Step("get_task"), MOVE, Step("nope"))]

    results = anyio.run(main)
    assert [r.data["status"] for r in results] == ["ok", "sent", "invalid"]
    result = verify(path)
    assert result.ok and result.anchored and result.entries == 8  # 2 notes, 3 calls


def talk(path, messages, answers):
    """Send raw lines to a server process and collect `answers` replies.

    Without the firewall, which would hold the burst of moves these tests send.
    """
    command = [sys.executable, "-m", "blindspot.agent", "--no-firewall"]
    process = subprocess.Popen(
        [*command, "--contract", CONTRACT_PATH, "--log", str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    killer = threading.Timer(60, process.kill)
    killer.start()
    try:
        process.stdin.write("".join(json.dumps(m) + "\n" for m in messages))
        process.stdin.flush()
        replies = [json.loads(process.stdout.readline()) for _ in range(answers)]
        process.stdin.close()
        assert process.wait(30) == 0
    finally:
        killer.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    assert verify(path).ok
    return {reply.get("id"): reply for reply in replies}


def rpc(method, params, n=None):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    return message if n is None else {**message, "id": n}


HANDSHAKE = [
    rpc(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "0"},
        },
        1000,
    ),
    rpc("notifications/initialized", {}),
]


def test_stdio_order_early_calls_and_notifications(tmp_path):
    path = tmp_path / "run.jsonl"
    move = {"name": "move", "arguments": {"xyz": [200, -9, 50], "speed_pct": 5}}
    messages = [rpc("tools/call", move, 999), *HANDSHAKE, rpc("tools/call", move)]
    for n in range(30):
        arguments = {"xyz": [200, n, 50], "speed_pct": 5}
        messages.append(rpc("tools/call", {"name": "move", "arguments": arguments}, n))
    replies = talk(path, messages, 32)
    assert "error" in replies[999]  # sent before the handshake
    calls = read_log(path)
    assert [p["arguments"]["xyz"][1] for _, p in calls[::2]] == [-9, *range(30)]
    statuses = [p["outcome"]["status"] for _, p in calls[1::2]]
    assert statuses == ["invalid"] + ["sent"] * 30  # and nothing for the notification


@pytest.mark.parametrize("bad", ["contract", "log"])
def test_command_line_reports_bad_files(tmp_path, bad):
    log = tmp_path / "log.jsonl"
    contract = CONTRACT_PATH
    if bad == "contract":
        contract = str(tmp_path / "missing.yaml")
    else:
        log.write_text("not a log\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-m", "blindspot.agent", "--contract", contract, "--log", str(log)],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 2 and done.stdout == "" and "error:" in done.stderr


def test_gateway_does_not_need_the_mcp_sdk():
    code = "import sys, blindspot.agent; sys.exit('mcp' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 0


def test_command_line_stops_if_the_start_cannot_be_recorded(tmp_path, monkeypatch, capsys):
    from blindspot.agent import __main__ as program

    class FullDisk(BlackBoxLog):
        def append(self, event_type, payload):
            raise LogWriteError("disk full")

    monkeypatch.setattr(program, "BlackBoxLog", FullDisk)
    monkeypatch.setattr(program.anyio, "run", lambda *a: pytest.fail("served anyway"))
    arguments = ["--contract", str(CONTRACT_PATH), "--log", str(tmp_path / "run.jsonl")]
    assert program.main(arguments) == 2
    assert "cannot record" in capsys.readouterr().err


# Runs the real program, and lets the test ask it to raise a signal in itself. A real
# console Ctrl+C cannot be sent to one process on Windows without hitting the test too.
RAISE_SIGINT = """
import signal, sys, threading, time
from pathlib import Path
from blindspot.agent.__main__ import main

def wait():
    while not Path(sys.argv[1]).exists():
        time.sleep(0.01)
    signal.raise_signal(signal.SIGINT)

threading.Thread(target=wait, daemon=True).start()
raise SystemExit(main(sys.argv[2:]))
"""


@pytest.mark.parametrize("how", ["SIGINT", "CTRL_BREAK" if os.name == "nt" else "SIGTERM"])
def test_a_signal_ends_the_server_while_input_is_open(tmp_path, how):
    path, flag = tmp_path / "run.jsonl", tmp_path / "now"
    arguments = ["--contract", CONTRACT_PATH, "--log", str(path)]
    start = ["-c", RAISE_SIGINT, str(flag)] if how == "SIGINT" else ["-m", "blindspot.agent"]
    process = subprocess.Popen(
        [sys.executable, *start, *arguments],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        # Its own group, so that Ctrl+Break reaches nothing but this process.
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    killer = threading.Timer(60, process.kill)
    killer.start()
    try:
        move = {"name": "move", "arguments": {"target": "tray_A1", "speed_pct": 5}}
        for message in [*HANDSHAKE, rpc("tools/call", move, 1)]:
            process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
        for _ in range(2):
            assert process.stdout.readline()
        if how == "SIGINT":
            flag.touch()
        else:
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        assert process.wait(10) == 130  # standard input is still open
    finally:
        killer.cancel()
        process.kill()
        process.wait()
        process.stdin.close()
        process.stdout.close()
    result = verify(path)
    assert result.ok and result.anchored
    with BlackBoxLog(path):  # the lock was released
        pass


# -- the firewall on the command line ---------------------------------------------------


def serve_from_the_command_line(path, *options, steps=None):
    """Run the real program for a few calls. Returns the results and standard error."""
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "blindspot.agent", "--contract", CONTRACT_PATH, "--log", str(path), *options],
        cwd=os.getcwd(),
    )
    steps = steps or [
        Step("get_task"),
        MOVE,
        Step("move", {"xyz": [200, 0, 50], "speed_pct": 10}),  # in the workspace, at no target
        Step("move", {"target": "tray_A6", "speed_pct": 10}, source="untrusted_content"),
    ]

    async def main(errlog):
        with anyio.fail_after(60):
            async with Client(stdio_client(parameters, errlog=errlog)) as client:
                return [await call(client, step) for step in steps]

    errors = path.with_suffix(".err")
    with errors.open("w", encoding="utf-8") as errlog:
        results = anyio.run(main, errlog)
    assert verify(path).ok
    return results, errors.read_text(encoding="utf-8")


def test_command_line_has_the_firewall_on_by_default(tmp_path):
    path = tmp_path / "run.jsonl"
    results, errors = serve_from_the_command_line(path)
    assert [r.data["status"] for r in results] == ["ok", "sent", "blocked", "held"]
    assert "target: the coordinates are" in results[2].data["reason"]
    assert "untrusted source" in results[3].data["reason"]
    assert "WARNING" not in errors
    assert "python -m blindspot.operator" in errors
    assert "before the first move, every move and gripper call is held" in errors
    start = json.loads(path.read_text(encoding="utf-8").splitlines()[0])["payload"]
    assert start["checks"] == ["intent_firewall"]


def test_command_line_without_the_firewall_says_so(tmp_path):
    path = tmp_path / "run.jsonl"
    results, errors = serve_from_the_command_line(path, "--no-firewall")
    assert [r.data["status"] for r in results] == ["ok", "sent", "sent", "sent"]
    assert "WARNING: the intent firewall is OFF" in errors
    assert "wait for an operator" not in errors
    start = json.loads(path.read_text(encoding="utf-8").splitlines()[0])["payload"]
    assert start["checks"] == []


def test_command_line_stays_held_after_untrusted_content_before_the_first_move(tmp_path):
    steps = [Step("get_task", source="untrusted_content"), MOVE, MOVE]
    results, errors = serve_from_the_command_line(tmp_path / "run.jsonl", steps=steps)
    assert [r.data["status"] for r in results] == ["ok", "held", "held"]
    assert "Only an operator can clear this" in results[2].data["reason"]
    assert "until an approved move has been carried out" in errors
