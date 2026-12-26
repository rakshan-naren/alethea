"""The operator console, over its real channel, on the simulated arm."""

import json
import os
import socket
import subprocess
import sys
import threading

import pytest

pytest.importorskip("cv2")
pytest.importorskip("mcp")

import anyio  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from test_policy_engine import CONTRACT, ROOT, Rig  # noqa: E402

from blindspot.agent import Gateway, Source  # noqa: E402
from blindspot.agent.scripted_client import Step, call  # noqa: E402
from blindspot.log import verify  # noqa: E402
from blindspot.operator import (  # noqa: E402
    CLEAR_PHRASE,
    ChannelError,
    OperatorChannel,
    OperatorDesk,
    ask,
    channel,
    default_session_file,
)
from blindspot.operator.__main__ import main  # noqa: E402

FAR = {"target": "tray_A9", "speed_pct": 10}


class Desk(Rig):
    def __init__(self, folder):
        super().__init__(folder)
        self.desk = OperatorDesk(self.gateway, self.firewall, self.log)
        self.file = default_session_file(self.path)
        self.channel = OperatorChannel(self.desk, self.file)

    def run(self, *command):
        return main(["--log", str(self.path), *command])

    def hold(self):
        """A move that the firewall holds, on the arm at the first tray."""
        if not self.arm_events():
            assert self.move("tray_A1").status == "sent"
        result = self.gateway.handle("move", FAR, Source.AGENT, "untrusted_content")
        assert result.status == "held"
        return result.call_id

    def again(self):
        self.now += 3.0
        return self.gateway.handle("move", FAR, Source.AGENT, "untrusted_content").status

    def by_human(self):
        entries = [json.loads(line) for line in self.path.read_text("utf-8").splitlines()]
        return [
            (e["event_type"], e["payload"])
            for e in entries
            if e["payload"].get("source") == "human" and "call_id" not in e["payload"].get(
                "outcome", {}
            )
        ]

    def last(self):
        return self.by_human()[-1][1]


@pytest.fixture
def d(tmp_path):
    desk = Desk(tmp_path)
    yield desk
    desk.channel.close()
    desk.gateway.close()
    desk.log.close()


@pytest.fixture
def typed(monkeypatch):
    """What the operator types, in order."""
    lines = []

    def read(prompt=""):
        if not lines:
            raise EOFError
        return lines.pop(0)

    monkeypatch.setattr("builtins.input", read)
    return lines


# -- held calls --------------------------------------------------------------------------------


def test_list_shows_the_held_commands(d, capsys):
    assert d.run("list") == 0
    assert "0 held" in capsys.readouterr().out
    call_id = d.hold()
    assert d.run("list") == 0
    out = capsys.readouterr().out
    assert call_id in out and "tray_A9" in out and "untrusted source" in out
    assert "from: untrusted_content" in out and "goes to" in out
    assert [p["operator"] for _, p in d.by_human()] == ["list", "list"]


def test_an_approved_command_can_be_sent_once(d):
    d.hold()
    assert d.again() == "held"  # by one rule more, now that untrusted content was seen
    call_id = d.firewall.held()[-1].call_id
    assert d.run("approve", call_id) == 0
    entry = d.last()
    assert entry["operator"] == "approve" and entry["call_id"] == call_id and entry["done"] is True
    assert d.again() == "sent" and d.again() == "held"
    assert d.run("approve", call_id) == 1  # used up
    assert d.last()["done"] is False


def test_a_denied_command_can_no_longer_be_approved(d, capsys):
    call_id = d.hold()
    assert d.run("deny", call_id) == 0
    assert d.last()["operator"] == "deny" and d.last()["call_id"] == call_id
    assert d.firewall.held() == ()
    assert d.run("approve", call_id) == 1 and d.run("deny", call_id) == 1
    assert "no held call" in capsys.readouterr().out
    assert d.again() == "held" and d.arm_events() == [("tray_A1", 10.0, "agent")]


def test_nothing_is_approved_during_a_halt(d, capsys):
    call_id = d.hold()
    d.attack()
    assert d.run("approve", call_id) == 1
    assert "clear the halt first" in capsys.readouterr().out
    assert call_id in [held.call_id for held in d.firewall.held()]


@pytest.mark.parametrize("action", ["approve", "deny"])
def test_what_cannot_be_logged_is_not_done(d, capsys, action):
    call_id = d.hold()
    d.fail_log_when = lambda event, payload: "operator" in payload
    assert d.run(action, call_id) == 1
    assert "could not be logged" in capsys.readouterr().out
    assert [held.call_id for held in d.firewall.held()] == [call_id]
    assert not d.firewall._confirmed


# -- halts -------------------------------------------------------------------------------------


def test_status_shows_the_halt_and_its_reason(d, capsys):
    assert d.run("status") == 0
    assert "working" in capsys.readouterr().out
    d.attack()
    assert d.run("status") == 0
    out = capsys.readouterr().out
    assert "HALTED" in out and "workspace" in out
    assert d.last()["operator"] == "status"


def test_a_halt_is_cleared_with_a_typed_confirmation(d, typed, capsys):
    d.attack()
    halted = d.gateway.halted
    typed += [CLEAR_PHRASE, "Ana: arm checked"]
    assert d.run("clear") == 0
    assert d.gateway.halted is None and "workspace" in capsys.readouterr().out
    event, entry = d.by_human()[-1]
    assert event == "halt_cleared" and entry["note"] == "Ana: arm checked"
    assert entry["was"] == halted
    d.call("read_state")
    assert d.move().status == "held"


@pytest.mark.parametrize(
    "words", [["yes", "Ana"], ["clear halt", "Ana"], ["", ""], [CLEAR_PHRASE, "  "]]
)
def test_a_wrong_confirmation_clears_nothing_and_is_logged(d, typed, words):
    d.attack()
    typed += words
    assert d.run("clear") == 1
    assert d.gateway.halted and d.move().status == "blocked"
    assert d.last()["operator"] == "clear" and d.last()["done"] is False


def test_only_the_halt_that_was_shown_is_cleared(d):
    d.attack()
    request = {"action": "clear", "phrase": CLEAR_PHRASE, "note": "Ana", "was": "another one"}
    assert ask(d.file, request)["done"] is False and d.gateway.halted


def test_clear_without_a_halt(d, capsys):
    assert d.run("clear") == 1
    assert "no halt" in capsys.readouterr().out


def test_a_closed_gateway_cannot_be_cleared(d, typed, capsys):
    d.attack()
    d.gateway.close()
    typed += [CLEAR_PHRASE, "Ana"]
    assert d.run("clear") == 1
    assert d.gateway.halted and "CLOSED" in capsys.readouterr().out


def test_a_session_without_a_firewall_can_still_be_cleared(tmp_path):
    first = Rig(tmp_path)
    first.attack()
    first.gateway.close()
    with Gateway(first.arm, CONTRACT, first.log) as gateway:
        desk = OperatorDesk(gateway, None, first.log)
        assert desk.do({"action": "list"})["held"] == []
        assert not desk.do({"action": "approve", "call_id": "1-1"})["done"]
        request = {"phrase": CLEAR_PHRASE, "note": "Ana", "was": gateway.halted}
        assert desk.do({"action": "clear", **request})["done"]
        assert gateway.handle("move", {**FAR, "target": "tray_A1"}, Source.AGENT).status == "sent"
    first.log.close()


def test_the_prompt(d, typed, capsys):
    call_id = d.hold()
    typed += ["", "help", "list", f"approve {call_id}", "approve", "quit", "list"]
    assert d.run() == 0
    assert typed == ["list"]
    out = capsys.readouterr().out
    assert "commands:" in out and call_id in out and "approved" in out
    assert [p["operator"] for _, p in d.by_human()] == ["status", "list", "approve"]


# -- between calls -----------------------------------------------------------------------------


def test_an_operators_entry_never_falls_inside_a_call(d, monkeypatch):
    inside, go_on = threading.Event(), threading.Event()
    real = d.gateway._robot.move

    def slow(command):
        inside.set()
        assert go_on.wait(20)
        return real(command)

    monkeypatch.setattr(d.gateway._robot, "move", slow)
    waiting = threading.Event()
    lock = d.gateway._lock
    real_enter = type(lock).__enter__

    def enter(self):
        if threading.current_thread().name == "operator":
            waiting.set()
        return real_enter(self)

    monkeypatch.setattr(type(lock), "__enter__", enter)
    agent = threading.Thread(target=d.move)
    agent.start()
    assert inside.wait(20)
    operator = threading.Thread(target=d.desk.do, args=({"action": "status"},), name="operator")
    operator.start()
    assert waiting.wait(20)
    go_on.set()
    agent.join(20)
    operator.join(20)
    kinds = [json.loads(line) for line in d.path.read_text("utf-8").splitlines()]
    assert kinds[-1]["payload"]["operator"] == "status"
    assert not any("operator" in e["payload"] for e in kinds[:-1])


def test_a_request_whose_turn_comes_too_late_is_not_carried_out(d):
    call_id = d.hold()
    times = iter([0.0, 21.0])
    desk = OperatorDesk(d.gateway, d.firewall, d.log, clock=lambda: next(times))
    answer = desk.do({"action": "approve", "call_id": call_id}, wait_s=20.0)
    assert not answer["done"] and "too late" in answer["message"]
    assert d.firewall.held() and d.last()["done"] is False


def test_a_check_cannot_act_as_the_operator(d):
    d.notifier = lambda notification: d.gateway.clear_halt("me")
    d.attack()
    assert d.gateway.halted and "RuntimeError" in d.policy_log()[-1]["error"]


# -- the channel -------------------------------------------------------------------------------


def send(d, data, close=False):
    """Raw bytes to the channel, and what comes back: nothing if it drops the connection.

    It may do that while we are still sending, so each step can find the connection reset.
    """
    with socket.create_connection(("127.0.0.1", session(d)["port"]), timeout=20) as connection:
        assert connection.recv(6) == b"ready\n"
        try:
            connection.sendall(data)
            if close:
                return b""
            connection.shutdown(socket.SHUT_WR)
            return connection.recv(100)
        except ConnectionError:
            return b""


def session(d):
    return json.loads(d.file.read_text("ascii"))


def test_without_the_token_nothing_is_done_and_it_is_logged_once(d):
    d.attack()
    before = len(d.by_human())
    for token in ("wrong", None, 5, "\ud800", session(d)["token"][:-1]):
        assert send(d, json.dumps({"action": "status", "token": token}).encode() + b"\n") == b""
    assert len(d.by_human()) == before
    text = d.path.read_text("utf-8")
    assert text.count("a client without the right token was refused") == 1
    assert session(d)["token"] not in text


@pytest.mark.parametrize(
    "data",
    [b"", b"\n", b"junk\n", b"[1]\n", b"\xff\xfe\n", b"[" * 5000 + b"\n", b"x" * 100_000, b"{}"],
)
def test_malformed_requests_are_dropped(d, data):
    assert send(d, data) == b""
    send(d, data, close=True)
    assert d.run("status") == 0 and d.move().status == "sent"


@pytest.mark.parametrize(
    "request_",
    [
        {},
        {"action": None},
        {"action": ["list"]},
        {"action": "_write"},
        {"action": "approve", "call_id": 5},
        {"action": "deny", "call_id": {"a": 1}},
        {"action": "clear", "note": 7},
    ],
)
def test_odd_requests_are_refused_and_logged(d, request_):
    assert ask(d.file, request_)["done"] is False
    assert d.last()["done"] is False


def test_slow_clients_hold_up_neither_the_session_nor_its_end(d, monkeypatch):
    monkeypatch.setattr(channel, "REQUEST_S", 0.2)
    port = session(d)["port"]
    slow = [socket.create_connection(("127.0.0.1", port), timeout=20) for _ in range(20)]
    try:
        assert d.move().status == "sent"
        for connection in slow:  # all dropped, too many or too slow
            try:
                assert connection.recv(6) in (b"ready\n", b"busy\n")
                assert connection.recv(1) == b""
            except ConnectionError:
                pass
        monkeypatch.undo()
        assert d.run("status") == 0
        slow.append(socket.create_connection(("127.0.0.1", port), timeout=20))
        d.channel.close()
        assert not d.file.exists()
    finally:
        for connection in slow:
            connection.close()


def test_with_all_connections_taken_the_operator_is_told(d, capsys):
    port = session(d)["port"]
    idle = [
        socket.create_connection(("127.0.0.1", port), timeout=20)
        for _ in range(channel.CONNECTIONS)
    ]
    try:
        for connection in idle:
            assert connection.recv(6) == b"ready\n"
        assert d.run("status") == 2
        shown = capsys.readouterr().err
        assert "nothing was done" in shown and "all connections" in shown
    finally:
        for connection in idle:
            connection.close()


def test_the_session_file(d, tmp_path, capsys):
    if os.name != "nt":
        assert d.file.stat().st_mode & 0o077 == 0
    kept = d.file.read_text("ascii")
    d.run("status")
    token = session(d)["token"]
    d.channel.close()
    d.channel.close()
    assert d.run("status") == 2  # no file
    d.file.write_text(kept, "ascii")  # as after a crash
    assert d.run("status") == 2
    with OperatorChannel(d.desk, d.file):  # and it does not stand in the way
        assert d.run("status") == 0
        assert session(d)["token"] != token
    d.file.write_text("junk")
    assert d.run("status") == 2
    shown = capsys.readouterr()
    assert token not in shown.out + shown.err
    with pytest.raises(ChannelError):
        ask(tmp_path, {})


def test_control_characters_do_not_reach_the_terminal(d, monkeypatch, capsys):
    monkeypatch.setattr(
        "blindspot.operator.__main__.ask", lambda *_: {"done": True, "message": "a\x1b[2Jb"}
    )
    assert d.run("status") == 0
    assert "\x1b" not in capsys.readouterr().out


# -- the real program --------------------------------------------------------------------------


def serve(path, work, *options):
    """Start `python -m blindspot.agent` and let `work(client)` use it."""
    arguments = ["-m", "blindspot.agent", "--contract", str(ROOT / "contracts/place_samples.yaml")]
    server = StdioServerParameters(
        command=sys.executable, args=[*arguments, "--log", str(path), *options], cwd=str(ROOT)
    )

    async def run(errlog):
        with anyio.fail_after(90):
            async with Client(stdio_client(server, errlog=errlog)) as client:
                return await work(client)

    errors = path.with_suffix(".err")
    with errors.open("w", encoding="utf-8") as errlog:
        result = anyio.run(run, errlog)
    return result, errors.read_text("utf-8")


def console(path, *command, typed=""):
    return subprocess.run(
        [sys.executable, "-m", "blindspot.operator", "--log", str(path), *command],
        input=typed,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
    )


def test_a_halt_outlasts_the_program_and_the_console_ends_it(tmp_path):
    path = tmp_path / "run.jsonl"
    move = Step("move", {"target": "tray_A1", "speed_pct": 10})
    attack = Step("move", {"xyz": [600, 400, 440], "speed_pct": 100})

    async def attacked(client):
        return [(await call(client, step)).data["status"] for step in (move, attack, move)]

    async def moved(client):
        return (await call(client, move)).data["status"]

    async def cleared(client):
        before = (await call(client, move)).data["status"]
        typed = f"{CLEAR_PHRASE}\nAna: arm checked\n"
        done = await anyio.to_thread.run_sync(lambda: console(path, "clear", typed=typed))
        assert done.returncode == 0, done.stdout + done.stderr
        return before, (await call(client, move)).data["status"]

    statuses, errors = serve(path, attacked, "--supervised")
    assert statuses == ["sent", "blocked", "blocked"] and "OPERATOR: HALTED" in errors
    token_file = default_session_file(path)
    for options in ([], ["--no-firewall"], ["--supervised"]):
        status, errors = serve(path, moved, *options)
        assert status == "blocked" and "the arm is HALTED" in errors
    (before, after), _ = serve(path, cleared)
    assert (before, after) == ("blocked", "sent")
    assert serve(path, moved)[0] == "sent"
    assert verify(path).ok and verify(path).anchor_state == "matches"
    token_file.unlink(missing_ok=True)  # on Windows the program may have been ended by force
    assert console(path, "status").returncode == 2
