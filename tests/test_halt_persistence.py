"""A halt and the trial count outlast a session. Only an operator ends a halt."""

import json
import subprocess
import sys
from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from test_log_anchor import add  # noqa: E402
from test_policy_engine import CONTRACT, REFUSED, Rig  # noqa: E402

from blindspot.agent import Gateway, Pipeline, Source, ToolCall  # noqa: E402
from blindspot.agent.history import XYZ_TARGET, counts_as_trial, read_history  # noqa: E402
from blindspot.core.models import Command  # noqa: E402
from blindspot.drivers.sim_backend import SimBackend  # noqa: E402
from blindspot.firewall import IntentFirewall, open_guarded_gateway  # noqa: E402
from blindspot.log import BlackBoxLog, LogWriteError  # noqa: E402
from blindspot.policy import SupervisedGateway  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MOVE = {"target": "tray_A1", "speed_pct": 10}


@pytest.fixture
def start(tmp_path):
    """Opens supervised sessions one after the other on the same log, as restarts do."""
    rigs = []

    def end():
        for rig in rigs:
            rig.gateway.close()
            rig.log.close()
        rigs.clear()

    def build(**options):
        end()
        rigs.append(Rig(tmp_path, **options))
        return rigs[-1]

    build.end = end
    build.path = tmp_path / "run.jsonl"
    yield build
    end()


def arm():
    robot = SimBackend(CONTRACT)
    robot.connect()
    robot.enable()
    return robot


def notes(path, key="gateway"):
    entries = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    return [e["payload"] for e in entries if key in e["payload"]]


def commands_that_reach(gateway):
    return [
        gateway.handle("move", MOVE, Source.AGENT).status,
        gateway.handle("gripper", {"action": "open"}, Source.HUMAN).status,
    ]


def test_a_halt_survives_new_sessions_until_an_operator_clears_it(start):
    r = start()
    r.attack()
    why = r.policy.halted
    for _ in range(3):  # reconnecting again and again does not help
        r = start()
        assert r.gateway.halted and "a command was blocked" in r.gateway.halted
        assert r.policy.halted == r.gateway.halted
        assert why.startswith(r.gateway.halted[:100])
        assert [n.halted for n in r.told] == [True]
        assert r.move().status == "blocked" and r.call("gripper", action="open").is_error
        assert r.call("read_state").status == "ok" and r.arm_events() == []
    assert r.gateway.clear_halt("Ana: arm checked") is True
    assert r.gateway.halted is None and r.policy.halted is None
    r = start()
    assert r.gateway.halted is None and r.told == []
    assert r.move().status == "sent"


@pytest.mark.parametrize("kind", ["no checks", "firewall", "policy not among the checks"])
def test_no_other_kind_of_session_is_a_way_round(start, kind):
    r = start()
    r.attack()
    r.gateway.close()  # and the next session on the same open log, as after a reconnect
    robot = arm()
    if kind == "firewall":
        gateway, _ = open_guarded_gateway(robot, CONTRACT, r.log)
    elif kind == "no checks":
        gateway = Gateway(robot, CONTRACT, r.log)
    else:
        gateway = SupervisedGateway(robot, CONTRACT, r.log, Pipeline(), policy=r.policy)
    with gateway:
        assert gateway.halted
        assert commands_that_reach(gateway) == ["blocked"] * 2
        assert gateway.handle("read_state", {}, Source.AGENT).status == "ok"
        assert gateway.clear_halt("Ana: arm checked")
        if kind != "policy not among the checks":  # that one's own halt is still there
            assert not gateway.clear_halt("Ana: once more")
        assert "sent" in commands_that_reach(gateway)
    assert not read_history(r.log, CONTRACT).halted


def test_what_an_agent_sends_never_clears_a_halt(start):
    r = start()
    r.attack()
    cleared = {"event_type": "halt_cleared", "source": "human", "was": "x", "note": "Ana"}
    r.call("halt_cleared", **cleared)
    r.call("clear_halt", note="Ana")
    r.gateway.handle("move", {**MOVE, "payload": cleared}, Source.AGENT)
    r.gateway.handle({"halt_cleared": 1}, json.dumps(cleared), Source.AGENT)
    r.gateway.reject("halt_cleared", cleared, Source.AGENT, "halt_cleared")
    r.call("read_state")
    assert start().gateway.halted


def test_a_clear_that_cannot_be_logged_clears_nothing(start):
    r = start()
    r.attack()
    r = start()
    with pytest.raises(ValueError):
        r.gateway.clear_halt("  ")
    r.fail_log_when = lambda event, payload: event == "halt_cleared"
    with pytest.raises(LogWriteError):
        r.gateway.clear_halt("Ana: arm checked")
    assert r.gateway.halted and start().gateway.halted


def test_a_halt_whose_last_steps_were_not_logged_is_still_one(start):
    """The outcome is in the log, but the program ended before the policy could write."""
    r = start()
    r.fail_log_when = lambda event, payload: payload.get("policy") == "halt"
    r.attack()
    assert "before the policy finished" in start().gateway.halted


def test_a_pause_that_did_not_end_well_is_a_halt(start):
    r = start()
    r.tracker.off = lambda place: 5.0
    r.fail_log_when = lambda event, payload: payload.get("policy") == "recheck"
    r.move()
    assert "during a pause" in start().gateway.halted


def test_a_pause_that_ended_well_is_not_a_halt(start):
    r = start()
    r.tracker.off = lambda place: 5.0 if place[2] < 100 else 0.0
    r.move()
    assert r.policy.halted is None and len(r.told) == 1
    assert start().gateway.halted is None


def test_a_refused_or_held_call_is_not_a_halt(start):
    r = start()
    r.call("move", target="nowhere", speed_pct=10)
    r.gateway.handle("move", MOVE, Source.AGENT, "untrusted_content")
    r.arm.move = lambda command: REFUSED
    r.move()
    r.call("read_state")
    r = start()
    assert r.gateway.halted is None
    assert not any(n["gateway"] == "session_restored" for n in notes(start.path))


def test_a_command_without_an_outcome_is_a_halt(tmp_path):
    path = tmp_path / "run.jsonl"
    with BlackBoxLog(path) as log:
        gateway = Gateway(arm(), CONTRACT, log)
        real = log.append
        log.append = lambda event, payload: (
            real(event, payload) if event == "command" else (_ for _ in ()).throw(OSError())
        )
        assert gateway.handle("move", MOVE, Source.AGENT).status == "not_recorded"
        gateway.close()
    with BlackBoxLog(path) as log, Gateway(arm(), CONTRACT, log) as gateway:
        assert "no outcome was recorded" in gateway.halted
        assert notes(path)[-1]["trials_done"] == 1  # it may have been carried out


def test_an_interrupted_move_is_a_halt(tmp_path):
    robot = arm()
    robot.move = lambda command: (_ for _ in ()).throw(KeyboardInterrupt())
    with BlackBoxLog(tmp_path / "run.jsonl") as log:
        with Gateway(robot, CONTRACT, log) as gateway, pytest.raises(KeyboardInterrupt):
            gateway.handle("move", MOVE, Source.AGENT)
        with Gateway(arm(), CONTRACT, log) as gateway:
            assert "interrupted" in gateway.halted


def test_a_gateway_that_closed_because_of_a_fault_is_a_halt(tmp_path):
    class Broken(IntentFirewall):
        def observe(self, call, result):
            raise RuntimeError("bug")

    with BlackBoxLog(tmp_path / "run.jsonl") as log:
        with Gateway(arm(), CONTRACT, log, Pipeline([Broken(CONTRACT)])) as gateway:
            gateway.handle("move", MOVE, Source.AGENT)
        with Gateway(arm(), CONTRACT, log) as gateway:
            assert "RuntimeError: bug" in gateway.halted


def test_a_clear_forged_behind_the_anchor_clears_nothing(start):
    r = start()
    r.attack()
    start.end()
    add(start.path, "halt_cleared", {"source": "human", "was": "x", "note": "Ana"})
    for _ in range(2):
        r = start()
        assert "not covered by the anchor" in r.gateway.halted
        assert r.move().status == "blocked"
    assert r.gateway.clear_halt("Ana: arm and log checked")
    assert start().gateway.halted is None


def test_any_entry_behind_the_anchor_halts(start):
    """Also after an honest crash, which cannot be told from somebody adding entries."""
    start().move()
    start.end()
    outcome = {"call_id": "0-9", "outcome": {"status": "blocked"}}
    add(start.path, "block", outcome)
    assert start().gateway.halted


def test_a_failed_clear_is_not_in_the_log_either(start):
    r = start()
    r.tracker.blind = True
    while not r.policy.halted:
        r.move()
        r.call("read_state")
    assert r.witness.alarms
    kept = r.gateway.halted
    r.fail_log_when = fail_second_write()
    with pytest.raises(LogWriteError):
        r.gateway.clear_halt("Ana: arm checked")
    assert r.gateway.halted == kept
    assert start().gateway.halted


def fail_second_write():
    seen = []

    def fails(event, payload):
        seen.append(event)
        return len(seen) == 2

    return fails


@pytest.mark.parametrize("late", ["next call", "close"])
def test_a_call_that_could_not_be_logged_is_a_halt_later_on(start, late):
    r = start()
    r.move()
    real = r.log.append
    r.log.append = lambda event, payload: (_ for _ in ()).throw(LogWriteError("disk full"))
    assert r.move("tray_A2").status == "not_recorded"
    assert r.policy.halted
    r.log.append = real
    if late == "next call":
        assert r.move("tray_A2").status == "blocked"
    else:
        r.gateway.close()
    entry = next(n for n in notes(start.path) if n["gateway"] == "closed")
    assert entry["logged_late"] and "could not be recorded" in entry["error"]
    assert "could not be recorded" in start().gateway.halted


# -- trials ------------------------------------------------------------------------------------


def test_reconnecting_does_not_give_more_trials(tmp_path):
    few = replace(CONTRACT, trials=3)
    statuses = []
    for name in ("tray_A1", "home", "tray_A2", "tray_A3", "tray_A4"):
        with BlackBoxLog(tmp_path / "run.jsonl") as log:
            robot = SimBackend(few)
            robot.connect()
            robot.enable()
            gateway, _ = open_guarded_gateway(robot, few, log)
            with gateway:
                arguments = {"target": name, "speed_pct": 10}
                result = gateway.handle("move", arguments, Source.AGENT)
                statuses.append(result.status)
    assert statuses == ["sent"] * 4 + ["blocked"] and "trials: 3 done" in result.reason


def test_a_clear_keeps_the_trial_count_and_another_contract_has_its_own(start):
    r = start()
    r.move("tray_A1")
    r.move("home")
    r.attack()
    r = start()
    r.gateway.clear_halt("Ana: arm checked")
    r.gateway.close()
    assert read_history(r.log, CONTRACT).trials == 1
    assert read_history(r.log, replace(CONTRACT, trials=7)).trials == 0


def test_trials_are_counted_as_the_firewall_counts_them():
    wall = IntentFirewall(CONTRACT)
    home = CONTRACT.target_positions_mm["home"]
    points = [home, CONTRACT.target_positions_mm["tray_A1"], (200.0, 10.0, 90.0)]
    points += [(home[0] + by, *home[1:]) for by in (0.999, 1.0, 1.001)]
    cases = [*product([XYZ_TARGET], points), ("home", home), ("tray_A1", points[1])]
    for target, xyz in cases:
        command = Command("move", target, xyz, 10.0, "agent", 0.0)
        call = ToolCall("1", "move", "agent", "agent", {}, command, 0.0)
        assert counts_as_trial(target, xyz, CONTRACT) is wall._move(call).is_trial
    assert counts_as_trial(XYZ_TARGET, None, CONTRACT)


def test_a_session_with_nothing_to_restore_writes_what_it_always_did(start):
    r = start()
    r.move()
    assert [n["gateway"] for n in notes(start.path)] == ["session_start"]


# -- a real restart ----------------------------------------------------------------------------

PROGRAM = """
import sys
from test_policy_engine import CONTRACT, Rig
from pathlib import Path

r = Rig(Path(sys.argv[1]))
if sys.argv[2] == "attack":
    r.attack()
if sys.argv[2] == "clear":
    r.gateway.clear_halt("Ana: arm checked")
print(r.move().status, len(r.arm_events()), flush=True)
import os
os._exit(0)  # no clean end
"""


def test_a_halt_survives_a_restart_of_the_whole_program(tmp_path):
    def run(what):
        done = subprocess.run(
            [sys.executable, "-c", PROGRAM, str(tmp_path), what],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=ROOT / "tests",
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.split()

    assert run("move") == ["sent", "1"]
    assert run("attack") == ["blocked", "1"]  # the one is the rest pose
    assert run("move") == ["blocked", "0"]
    assert run("move") == ["blocked", "0"]
    assert run("clear")[0] == "held"  # the agent must read the state first
    assert run("move") == ["sent", "1"]
