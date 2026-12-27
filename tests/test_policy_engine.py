"""The policy: what happens after a block or an alarm, and what must never reach the arm."""

import ast
import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from blindspot.agent import Source  # noqa: E402
from blindspot.core.contract import load_contract  # noqa: E402
from blindspot.core.models import Command, Decision, DecisionType  # noqa: E402
from blindspot.drivers.sim_backend import SimBackend  # noqa: E402
from blindspot.log import BlackBoxLog, LogWriteError, verify  # noqa: E402
from blindspot.policy import open_supervised_gateway  # noqa: E402
from blindspot.sim.injectors import SpoofInjector  # noqa: E402
from blindspot.witness import (  # noqa: E402
    AT_ONCE,
    SIM_LENS,
    Calibration,
    Measurement,
    NoiseModel,
    Observation,
    RealityWitness,
    Threshold,
)

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = load_contract(ROOT / "contracts" / "place_samples.yaml")
HOME = CONTRACT.target_positions_mm["home"]
COV = tuple(tuple(0.25 if i == j else 0.0 for j in range(3)) for i in range(3))
CALIBRATION = Calibration(NoiseModel((0.0, 0.0, 0.0), COV, 100), Threshold(0.5, 8.0, 0.002, 9, 1))
REFUSED = Decision(DecisionType.HALT, "refused: not ready")
FAILED = Decision(DecisionType.HALT, "failed: no answer")


class Arm(SimBackend):
    """The simulated arm, with time passing at each move. Notes what reached it, in order."""

    def __init__(self, contract, events, spoof=None):
        super().__init__(contract=contract, spoof=spoof)
        self.events = events
        self.home_answer = self.rest_answer = None  # a Decision, an exception, or junk
        self.connect()
        self.enable()

    @staticmethod
    def _give(answer):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def move(self, command):
        self.step()
        self.events.append(("arm", command.target, command.speed_pct, command.source))
        if command.source == "policy" and self.home_answer is not None:
            return self._give(self.home_answer)
        return super().move(command)

    def rest(self):
        self.step()
        self.events.append(("arm", "rest"))
        return super().rest() if self.rest_answer is None else self._give(self.rest_answer)

    def gripper(self, action):
        self.events.append(("arm", action))
        return super().gripper(action)


class DriverOnly:
    """The part of the driver that a real one has too. Anything else raises AttributeError."""

    def __init__(self, arm):
        self.read_state, self.move, self.gripper = arm.read_state, arm.move, arm.gripper
        self.rest, self.contract = arm.rest, arm.contract


class Camera:
    lens = SIM_LENS

    def read(self):
        return object()


class Tracker:
    """Sees the true position plus `off(position)`, or nothing if `blind`.

    `lost` is asked before each picture, with its number from 1 on, whether it shows nothing.
    """

    lens = SIM_LENS
    bump = None

    def __init__(self, arm):
        self._arm, self.blind, self.off, self.looks = arm, False, lambda place: 0.0, 0
        self.lost = lambda look: False

    def measure(self, image):
        self.looks += 1
        if self.blind or self.lost(self.looks):
            return Measurement(None, "covered")
        x, y, z = self._arm.arm.get_true_position_mm()
        return Measurement((x + self.off((x, y, z)), y, z))

    def set_baseline(self, images):
        pass


class Rig:
    def __init__(self, folder, contract=CONTRACT, spoof=None, calibration=CALIBRATION):
        self.events = []
        self.arm = Arm(contract, self.events, spoof)
        self.tracker = Tracker(self.arm)
        self.path = folder / "run.jsonl"
        self.log = BlackBoxLog(self.path)
        self.fail_log_when = lambda event, payload: False
        self._append = self.log.append
        self.log.append = self.append
        self.told = []
        self.notifier = lambda notification: None
        robot = DriverOnly(self.arm)
        self.now = 0.0
        session = open_supervised_gateway(
            robot,
            contract,
            self.log,
            RealityWitness(robot, Camera(), self.tracker, contract, AT_ONCE),
            calibration,
            self.tell,
            clock=lambda: self.now,
        )
        self.gateway, self.firewall = session.gateway, session.firewall
        self.witness, self.policy = session.witness, session.policy

    def append(self, event, payload):
        if self.fail_log_when(event, payload):
            self.events.append(("log failed",))
            self.fail_log_when = lambda event, payload: True  # a broken disk stays broken
            raise LogWriteError("the disk is gone")
        entry = self._append(event, payload)
        if "policy" in payload:
            self.events.append(("log", payload["policy"]))
        return entry

    def tell(self, notification):
        self.told.append(notification)
        self.events.append(("told",))
        self.notifier(notification)

    def call(self, tool, **arguments):
        self.now += 3.0
        return self.gateway.handle(tool, arguments, Source.AGENT)

    def move(self, target="tray_A1", speed=10):
        return self.call("move", target=target, speed_pct=speed)

    def attack(self):
        return self.call("move", xyz=[600, 400, 440], speed_pct=100)

    def policy_log(self):
        lines = map(json.loads, self.path.read_text(encoding="utf-8").splitlines())
        return [e["payload"] for e in lines if "policy" in e["payload"]]

    def arm_events(self):
        return [event[1:] for event in self.events if event[0] == "arm"]


@pytest.fixture
def rig(tmp_path):
    rigs = []

    def build(**kwargs):
        rigs.append(Rig(tmp_path, **kwargs))
        return rigs[-1]

    yield build
    for item in rigs:
        item.gateway.close()
        item.log.close()


def off_at(target, by):
    """An error seen only at one target."""
    place = CONTRACT.target_positions_mm[target]
    return lambda here: by if abs(here[0] - place[0]) + abs(here[1] - place[1]) < 1 else 0.0


def plan_again(r):
    """What an agent does after a pause: it is held once, reads, and may go on."""
    assert r.move("tray_A1").status == "held"
    assert r.call("read_state").status == "ok"


def assert_nothing_gets_through(r):
    before = len(r.arm_events())
    assert not r.move("tray_A2").status == "sent"
    assert r.call("gripper", action="open").status != "sent"
    r.call("read_state")
    r.call("get_task")
    assert r.move("tray_A2").status != "sent"
    assert r.call("gripper", action="open").status != "sent"
    assert len(r.arm_events()) == before


# -- low --------------------------------------------------------------------------------------


def test_normal_work_goes_on(rig):
    r = rig()
    route = [*(f"tray_A{i}" for i in range(1, 13)), "home"]
    for name in route * 3:
        assert r.move(name).status == "sent"
        assert r.call("gripper", action="close").status == "sent"
    assert r.policy.halted is None and r.told == []
    assert {entry["risk"] for entry in r.policy_log()} == {"low"}
    assert verify(r.path).ok


def test_holds_and_bad_calls_are_low_risk(rig):
    r = rig()
    assert r.move("tray_A1").status == "sent"
    assert r.move("tray_A2", speed=30).status == "held"  # a jump in speed
    assert r.move("nowhere").status == "invalid"
    assert r.gateway.handle("move", {}, Source.AGENT, "human").status == "blocked"
    assert r.policy.halted is None and r.told == []
    notes = [entry["notes"] for entry in r.policy_log()]
    assert notes[0] == [] and all(notes[1:])
    assert r.move("tray_A2").status == "sent"


# -- a missing reading ------------------------------------------------------------------------


def lose(r, monkeypatch, what, when):
    """Lose one of the readings that a trial depends on, each time `when()` is true."""
    robot, real = r.witness._witness._robot, r.arm.read_state
    if what == "camera":
        r.tracker.lost = lambda look: when()
        return
    none = {
        "position": {"tool_xyz_mm": (None,) * 3, "tool_xyz_valid": (False,) * 3},
        "one axis": {"tool_xyz_mm": (1.0, None, 1.0), "tool_xyz_valid": (True, False, True)},
        "time": {"timestamp": None},
    }.get(what)

    def read():
        if when():
            if what == "no answer":
                raise RuntimeError("bus down")
            return replace(real(), **none)
        return real()

    monkeypatch.setattr(robot, "read_state", read)


READINGS = ["camera", "position", "one axis", "time", "no answer"]


@pytest.mark.parametrize("what", READINGS)
def test_a_missing_reading_pauses_at_once_and_goes_on_if_the_recheck_has_all(
    rig, monkeypatch, what
):
    r = rig()
    lose(r, monkeypatch, what, lambda: not any(e[1] == "home" for e in r.events if e[0] == "arm"))
    assert r.move("tray_A1").status == "sent"
    assert r.arm_events() == [("tray_A1", 10.0, "agent"), ("home", 10.0, "policy")]
    assert [entry["policy"] for entry in r.policy_log()] == ["pause", "recheck", "notified"]
    assert {entry["risk"] for entry in r.policy_log()[:2]} == {"medium"}
    words = "no time stamp" if what == "time" else "no measurement"
    assert words in r.policy_log()[0]["reasons"][0]
    assert r.witness.alarms == () and r.policy.halted is None
    assert [n.halted for n in r.told] == [False]
    assert r.move("tray_A2").status == "held"  # before the next move of the agent
    r.call("read_state")
    assert r.move("tray_A2").status == "sent" and len(r.told) == 1


@pytest.mark.parametrize("what", READINGS)
def test_a_reading_that_is_missing_again_in_the_recheck_halts(rig, monkeypatch, what):
    r = rig()
    lose(r, monkeypatch, what, lambda: True)
    assert r.move("tray_A1").status == "sent"
    assert r.arm_events()[1:] == [("home", 10.0, "policy"), ("rest",)]
    assert "the re-check failed" in r.policy.halted
    assert [n.halted for n in r.told] == [True]
    assert_nothing_gets_through(r)


@pytest.mark.parametrize("look", [2, 7, 11])
def test_one_missing_image_in_the_recheck_is_enough_after_a_missing_reading(rig, look):
    r = rig()
    r.tracker.lost = lambda n: n in (1, look)  # the trial's own picture is number 1
    r.move("tray_A1")
    assert "only 9 of 10 images gave a measurement, 10 are needed" in r.policy.halted


def test_after_an_alarm_the_recheck_may_still_lack_two_images(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.tracker.lost = lambda n: n in (3, 4)
    r.move("tray_A1")
    assert r.policy.halted is None and r.policy_log()[1]["measured"] == 8


def test_a_missing_reading_in_the_trial_does_not_hide_a_block_or_a_spoof(rig, monkeypatch):
    r = rig()
    r.move("tray_A1")
    old = r.arm.read_state().timestamp - 1.0
    robot, real = r.witness._witness._robot, r.arm.read_state
    monkeypatch.setattr(robot, "read_state", lambda: replace(real(), timestamp=old))
    r.tracker.blind = True
    r.move("tray_A2")
    assert "spoof" in r.policy.halted and "no measurement" in r.policy.halted
    assert ("home", 10.0, "policy") not in r.arm_events()


def test_a_time_that_is_missing_only_at_trays_pauses_every_time(rig, monkeypatch):
    """The witness counts trials without a position only, so this never adds up to a halt."""
    r = rig()
    lose(r, monkeypatch, "time", lambda: r.arm_events()[-1][0] != "home")
    for trial in range(1, 7):
        assert r.move("tray_A1").status == "sent"
        assert len(r.told) == trial and r.policy.halted is None
        plan_again(r)


def test_a_contract_that_halts_on_alarms_still_pauses_for_a_missing_reading(rig):
    r = rig(contract=replace(CONTRACT, on_alarm="halt_and_notify"))
    r.tracker.lost = lambda look: look == 1
    r.move("tray_A1")
    assert r.policy.halted is None and r.policy_log()[1]["passed"]


def test_readings_that_keep_going_missing_end_in_a_halt(rig):
    """Each re-check passes, but the witness counts three trials without a measurement."""
    r = rig()
    r.tracker.lost = lambda n: n % 11 == 1  # the trial's picture, and never the re-check's
    for trial in range(1, 4):
        answer = r.move("tray_A1")
        if answer.status == "held":
            r.call("read_state")
            answer = r.move("tray_A1")
        assert answer.status == "sent"
        assert bool(r.policy.halted) is (trial == 3)
    assert "witness blind" in r.policy.halted


# -- high: a blocked command ------------------------------------------------------------------


def test_a_blocked_command_halts_in_the_right_order(rig):
    r = rig()
    r.move("tray_A1")
    r.events.clear()
    assert r.attack().status == "blocked"
    assert r.events == [
        ("log", "halt"),
        ("arm", "rest"),
        ("log", "rest"),
        ("told",),
        ("log", "notified"),
    ]
    assert "workspace" in r.policy.halted
    (note,) = r.told
    assert "workspace" in note.reason and "at rest pose" in note.arm
    assert_nothing_gets_through(r)
    r.attack()  # one halt, one response
    assert len(r.told) == 1 and r.arm_events().count(("rest",)) == 1
    assert verify(r.path).ok


def test_the_policy_is_locked_before_it_looks_at_a_call(rig, monkeypatch):
    r = rig()
    real, seen = r.policy._assess, []
    monkeypatch.setattr(
        r.policy, "_assess", lambda *args: (seen.append(r.policy.halted), real(*args))[1]
    )
    r.move("tray_A1")
    assert "did not finish" in seen[0] and r.policy.halted is None


def test_a_firewall_that_fails_halts_too(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(r.firewall, "_breach", lambda call: 1 / 0)
    assert r.move().status == "blocked"
    assert r.policy.halted and r.arm_events() == [("rest",)]


# -- medium: pause, home, measure again -------------------------------------------------------


def test_a_fault_that_stays_fails_the_recheck(rig):
    r = rig()
    r.tracker.off = lambda place: 5.0
    assert r.move("tray_A1").status == "sent"
    assert r.arm_events() == [
        ("tray_A1", 10.0, "agent"),
        ("home", 10.0, "policy"),
        ("rest",),
    ]
    assert [entry["policy"] for entry in r.policy_log()] == [
        "pause", "recheck", "halt", "rest", "notified",
    ]  # fmt: skip
    recheck = r.policy_log()[1]
    assert (recheck["passed"], recheck["images"], recheck["measured"]) == (False, 10, 10)
    assert recheck["mean_error_mm"] == pytest.approx(5.0)
    assert "re-check failed" in r.told[0].reason and "spoof" not in r.told[0].reason
    assert_nothing_gets_through(r)


def test_slow_drift_is_a_drift_and_not_a_spoof(rig):
    r = rig()
    trials = 0
    r.tracker.off = lambda place: 0.25 * trials
    route = [f"tray_A{i}" for i in range(1, 13)]
    for name in route:
        trials += 1
        if r.move(name).status != "sent" or r.policy.halted:
            break
    assert r.policy_log()[-5]["policy"] == "pause"
    assert r.policy_log()[-5]["reasons"][0].startswith("drift:")
    assert "spoof" not in r.told[0].reason


def test_after_a_passed_recheck_the_agent_must_plan_again(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    assert r.move("tray_A1").status == "sent"
    assert r.policy.halted is None and r.witness.alarms == ()
    assert r.arm_events()[-1] == ("home", 10.0, "policy")

    first = r.move("tray_A1")
    assert first.status == "held" and "read_state" in first.reason
    assert "re-check passed" in first.reason and "large error" in first.reason
    assert r.move("tray_A1").status == "held"
    assert r.call("gripper", action="open").status == "held"
    assert r.call("read_state").status == "ok"
    # The gripper is above home now, not where the agent left it.
    assert r.call("gripper", action="open").status == "held"
    assert r.arm_events()[-1] == ("home", 10.0, "policy")
    r.tracker.off = lambda place: 0.0
    assert r.move("tray_A1").status == "sent"
    assert r.call("gripper", action="open").status == "sent"


@pytest.mark.parametrize("command", ["move", "gripper"])
@pytest.mark.parametrize("read", ["read_state", "get_task"])
def test_reading_before_being_told_does_not_unlock(rig, command, read):
    """An agent that always reads after a move must still learn that it was stopped."""
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    r.call("read_state")
    r.call("get_task")
    before = len(r.arm_events())
    again = r.move("tray_A2") if command == "move" else r.call("gripper", action="close")
    assert again.status == "held" and "re-check passed" in again.reason
    assert r.move("tray_A2").status == "held"  # told, but it has not read since
    assert len(r.arm_events()) == before
    r.call(read)
    assert r.move("tray_A2").status == "sent"
    r.call("read_state")
    assert r.move("tray_A3").status == "sent"  # held once per pause, not for ever


def test_the_operator_is_told_of_a_pause_and_its_result(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    (note,) = r.told
    assert note.halted is False and "re-check passed" in note.reason
    assert "large error" in note.reason and "move to home" in note.arm
    # After the re-check, and before the agent can go on.
    assert r.events[-3:] == [("log", "recheck"), ("told",), ("log", "notified")]
    plan_again(r)
    r.move("tray_A1")  # again: now it halts, and that is told too
    assert [n.halted for n in r.told] == [False, True]


def test_during_a_pause_the_state_says_so(rig, monkeypatch):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    seen, real = [], r.witness.remeasure
    monkeypatch.setattr(
        r.witness, "remeasure", lambda *args: (seen.append(r.policy.halted), real(*args))[1]
    )
    r.notifier = lambda notification: seen.append(r.policy.halted)
    r.move("tray_A1")
    assert len(seen) == 2 and all(text.startswith("paused: large error") for text in seen)
    assert r.policy.halted is None


def test_a_notifier_that_fails_after_a_pause_is_logged(rig):
    r = rig()
    r.notifier = lambda notification: 1 / 0
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    assert "ZeroDivisionError" in r.policy_log()[-1]["error"]
    assert r.policy.halted is None and r.gateway.closed_reason is None
    plan_again(r)
    r.attack()  # and a halt after it stays a halt
    assert len(r.told) == 2
    assert_nothing_gets_through(r)


def test_a_pause_that_cannot_be_logged_as_told_halts(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.fail_log_when = lambda event, payload: payload.get("policy") == "notified"
    r.move("tray_A1")
    assert [n.halted for n in r.told] == [False, True]
    assert_nothing_gets_through(r)


def alarms_at(r, trials):
    """Work with a fault in just these trials. Returns the trial that halted, or None."""
    last = max(trials)
    for trial in range(1, last + 1):
        r.tracker.off = off_at("tray_A1", 5.0 if trial in trials else 0.0)
        answer = r.move("tray_A1")
        if answer.status == "held":
            r.call("read_state")
            answer = r.move("tray_A1")
        assert answer.status == "sent"
        if r.policy.halted:
            return trial
    return None


@pytest.mark.parametrize(
    ("trials", "halt"),
    [
        ((1, 3, 5, 7, 9), 5),  # a fault on every second trial
        ((1, 10, 20), 20),
        ((1, 10, 21), None),
        ((1, 10, 21, 29), 29),
        ((2, 4), None),
    ],
)
def test_alarms_that_keep_coming_back_halt(rig, trials, halt):
    r = rig()
    assert alarms_at(r, trials) == halt
    if halt:
        assert "3 alarms within 20 measured trials" in r.policy.halted
        assert [n.halted for n in r.told] == [False] * (len(r.told) - 1) + [True]
        assert r.arm_events()[-1] == ("rest",)


def test_trials_without_a_measurement_do_not_make_old_alarms_older(rig):
    r = rig()
    assert alarms_at(r, (1, 3)) is None
    plan_again(r)
    r.tracker.off = lambda place: 0.0
    for trial in range(40):
        own = r.tracker.looks + 1
        r.tracker.lost = lambda n, own=own, lost=trial % 5 == 4: lost and n == own
        assert r.move("tray_A1").status == "sent"
        if trial % 5 == 4:
            plan_again(r)
        if sum(1 for t in range(trial + 1) if t % 5 != 4) == 16:
            break
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")  # the 20th measured trial, and the 23rd of all
    assert "3 alarms" in r.policy.halted


def test_after_a_resume_the_alarms_are_counted_anew(rig):
    r = rig()
    assert alarms_at(r, (1, 3, 5)) == 5
    r.policy.resume("Ana: cable fixed")
    plan_again(r)
    assert alarms_at(r, (2, 4)) is None


def test_a_failed_read_does_not_count_as_planning_again(rig, monkeypatch):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    assert r.move("tray_A1").status == "held"
    with monkeypatch.context() as patch:
        patch.setattr(r.gateway._robot, "read_state", lambda: 1 / 0)
        assert r.call("read_state").status == "failed"
    assert r.move("tray_A1").status == "held"
    assert r.call("get_task").status == "ok"
    assert r.move("tray_A1").status == "sent"


def test_an_alarm_right_after_a_passed_recheck_halts(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    plan_again(r)
    own = r.tracker.looks + 1
    r.tracker.lost = lambda n: n == own  # this trial says nothing, so the suspicion stays
    r.move("tray_A2")
    assert r.policy.halted is None
    plan_again(r)
    r.move("tray_A1")
    assert "after a passed re-check" in r.policy.halted
    assert r.arm_events().count(("home", 10.0, "policy")) == 2  # not after the last trial


def test_a_good_trial_ends_the_suspicion(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    plan_again(r)
    r.move("tray_A2")
    r.move("tray_A1")
    assert r.policy.halted is None
    assert r.arm_events().count(("home", 10.0, "policy")) == 2


def test_the_reference_move_keeps_to_a_slower_contract(rig):
    r = rig(contract=replace(CONTRACT, max_speed_pct=4.0))
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1", speed=4)
    assert r.arm_events()[-1] == ("home", 4.0, "policy")


def test_no_reference_position_halts(rig):
    places = {k: v for k, v in CONTRACT.target_positions_mm.items() if k != "home"}
    r = rig(contract=replace(CONTRACT, target_positions_mm=places))
    r.tracker.off = lambda place: 5.0
    r.move("tray_A1")
    assert "no position for home" in r.policy.halted
    assert r.arm_events() == [("tray_A1", 10.0, "agent"), ("rest",)]


@pytest.mark.parametrize("answer", [REFUSED, FAILED, RuntimeError("bus down"), None, "yes", True])
def test_no_recheck_without_the_reference_move(rig, answer):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.arm.home_answer = answer if answer is not None else object()
    r.move("tray_A1")
    assert r.tracker.looks == 1  # the trial's own picture
    assert "no re-check" in r.policy.halted
    assert r.arm_events()[-1] == ("rest",) and len(r.told) == 1
    assert_nothing_gets_through(r)


@pytest.mark.parametrize("answer", [REFUSED, FAILED, RuntimeError("bus down"), object()])
def test_a_rest_move_that_fails_is_said_and_the_halt_stays(rig, answer):
    r = rig()
    r.arm.rest_answer = answer
    r.attack()
    (note,) = r.told
    assert "refused" in note.arm or "failed" in note.arm
    assert r.policy_log()[1]["done"] is False
    assert_nothing_gets_through(r)


def test_a_failed_move_that_cannot_be_measured_is_checked(rig, monkeypatch):
    r = rig()
    real = r.gateway._robot.move
    monkeypatch.setattr(
        r.gateway._robot, "move", lambda c: FAILED if c.source == "agent" else real(c)
    )
    r.tracker.blind = True
    assert r.move("tray_A1").status == "failed"
    assert "only 0 of 10 images" in r.policy.halted


def test_a_failed_move_home_is_checked_like_any_other(rig, monkeypatch):
    r = rig()
    real = r.gateway._robot.move
    monkeypatch.setattr(
        r.gateway._robot, "move", lambda c: FAILED if c.source == "agent" else real(c)
    )
    assert r.move("home").status == "failed"
    assert [entry["policy"] for entry in r.policy_log()] == ["pause", "recheck", "notified"]
    assert "failed" in r.policy_log()[0]["reasons"][0] and len(r.told) == 1
    assert r.call("gripper", action="open").status == "held"  # was sent before
    plan_again(r)
    monkeypatch.setattr(r.gateway._robot, "move", real)
    assert r.move("home").status == "sent"


def test_an_alarm_acknowledged_at_the_wrong_moment_is_not_lost(rig, monkeypatch):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    real = r.witness.observe

    def observe(call, result):
        real(call, result)
        r.witness.acknowledge("Ana: too quick")

    monkeypatch.setattr(r.witness, "observe", observe)
    r.move("tray_A1")
    assert [entry["policy"] for entry in r.policy_log()] == ["pause", "recheck", "notified"]
    assert "large error" in r.told[0].reason


# -- the re-check itself ----------------------------------------------------------------------


def looks(n=10, claimed=HOME, observed=HOME, missing=0, stamps=None):
    stamps = stamps if stamps is not None else [5.0] * n
    return tuple(
        Observation(claimed, None if i < missing else observed, "covered", timestamp=stamps[i])
        for i in range(n)
    )


def shifted(x):
    return (HOME[0] + x, HOME[1], HOME[2])


@pytest.mark.parametrize(
    ("seen", "problem"),
    [
        (looks(), ""),
        (looks(missing=2), ""),
        (looks(missing=3), "only 7 of 10"),
        (looks(missing=10), "only 0 of 10"),
        (looks(claimed=None), "only 0 of 10"),
        (looks(observed=shifted(0.99)), ""),
        (looks(observed=shifted(1.01)), "1.01 mm off"),
        # Camera and robot agree, but the arm is not where it was sent.
        (looks(claimed=shifted(1.5), observed=shifted(1.5)), "reports a place 1.5 mm from home"),
        (looks(claimed=(1e308, 1e308, 0.0)), "reports a place"),
        # The errors cancel out, but each is too large.
        (looks(5, observed=shifted(4)) + looks(5, observed=shifted(-4)), "one image was 4 mm"),
        (looks(stamps=[None] + [5.0] * 9), "no time stamp"),
        (looks(stamps=[5.0] * 9 + [None]), "no time stamp"),
        (looks(stamps=[4.0] * 10), "not a new one"),  # as old as the trial's reading
        (looks(stamps=[3.0] * 10), "not a new one"),
        (looks(stamps=[5.0] * 9 + [4.5]), "not a new one"),
    ],
)
def test_what_passes_the_recheck(rig, seen, problem):
    policy = rig().policy
    policy._newest_stamp = 4.0
    found, details = policy._judge(seen, HOME)
    assert (problem in found) if problem else found == ""
    json.dumps(details, allow_nan=False)


def test_the_recheck_allows_for_the_calibrated_mean_at_home(rig):
    means = {"home": (-0.8, 0.0, 0.0)}
    policy = rig(calibration=replace(CALIBRATION, target_means=means)).policy
    assert policy._judge(looks(observed=shifted(1.7)), HOME)[0] == ""
    assert policy._judge(looks(observed=shifted(-0.3)), HOME)[0] != ""


def test_a_remeasurement_that_raises_halts(rig, monkeypatch):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    monkeypatch.setattr(r.witness, "remeasure", lambda command, images: 1 / 0)
    r.move("tray_A1")
    assert "ZeroDivisionError" in r.policy.halted and r.arm_events()[-1] == ("rest",)


# -- spoofs -----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["replay", "stale"])
def test_old_readings_are_a_spoof(rig, mode):
    r = rig(spoof=SpoofInjector(mode, enabled=False))
    r.move("tray_A1")
    if mode == "replay":
        r.arm.arm.spoof.apply(r.arm.read_state())
    r.arm.set_injector_enabled("spoof", True)
    r.move("tray_A2")
    if mode == "stale":  # the first frozen reading is still a true one
        assert r.policy.halted is None
        r.move("tray_A3")
    assert "spoof" in r.policy.halted
    assert ("home", 10.0, "policy") not in r.arm_events()  # no point in asking it again


@pytest.mark.parametrize("back", [0.0, 1.0])
def test_the_time_stamp_alone_gives_a_frozen_reading_away(rig, monkeypatch, back):
    """The place is right, so the camera has nothing to say."""
    r = rig()
    robot, real = r.witness._witness._robot, r.arm.read_state
    r.move("tray_A1")
    stamp = real().timestamp - back
    monkeypatch.setattr(robot, "read_state", lambda: replace(real(), timestamp=stamp))
    r.move("tray_A1")
    assert "not after an earlier one" in r.policy.halted and "camera" not in r.policy.halted
    assert r.arm_events()[-1] == ("rest",)


@pytest.mark.parametrize(
    ("claim", "camera", "spoof"),
    [
        (1.05, 0.95, False),  # stops short and says so
        (1.5, 0.6, False),
        (1.5, 0.4, True),
        (1.05, 0.0, True),
        (0.95, -0.5, False),  # the claim is within the tolerance
        (3.0, 1.05, False),  # the tool is not where it was sent either
    ],
)
def test_an_honest_arm_that_stops_short_is_no_liar(rig, claim, camera, spoof):
    policy = rig().policy
    x, y, z = place = CONTRACT.target_positions_mm["tray_A1"]
    seen = Observation((x + claim, y, z), (x + camera, y, z), timestamp=1.0)
    found = policy._spoofs(Command("move", "tray_A1", place, 10.0, "agent", 0.0), seen)
    assert bool(found) is spoof


def test_a_replay_with_forged_times_is_still_caught(rig, monkeypatch):
    r = rig()
    r.move("tray_A1")
    old, real = r.arm.read_state(), r.arm.read_state
    fake = lambda: replace(old, timestamp=real().timestamp)  # noqa: E731
    monkeypatch.setattr(r.witness._witness._robot, "read_state", fake)
    r.move("tray_A2")
    assert "spoof: the camera sees the tool where it was sent" in r.policy.halted


def test_a_forged_replay_that_also_hides_an_offset_fails_the_recheck(rig, monkeypatch):
    r = rig()
    r.move("tray_A1")
    old, real = r.arm.read_state(), r.arm.read_state
    fake = lambda: replace(old, timestamp=real().timestamp)  # noqa: E731
    monkeypatch.setattr(r.witness._witness._robot, "read_state", fake)
    r.tracker.off = lambda place: 5.0
    r.move("tray_A2")
    assert "re-check failed: the robot reports a place" in r.policy.halted


# -- the log ----------------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["pause", "recheck", "halt", "rest", "notified"])
@pytest.mark.parametrize("attack", [True, False])
def test_without_a_log_the_arm_is_not_moved_and_somebody_is_told(rig, step, attack):
    if attack and step in ("pause", "recheck"):
        return
    r = rig()
    r.tracker.off = lambda place: 5.0
    r.fail_log_when = lambda event, payload: payload.get("policy") == step
    if attack:
        r.attack()
    else:
        r.move("tray_A1")
    failed = r.events.index(("log failed",))
    assert not [event for event in r.events[failed:] if event[0] == "arm"]
    assert len(r.told) == 1 and r.policy.halted and r.gateway.closed_reason
    assert_nothing_gets_through(r)


@pytest.mark.parametrize("before", ["nothing", "halt"])
def test_a_call_that_cannot_be_logged_is_told_and_closes(rig, before):
    r = rig()
    if before == "halt":
        r.attack()
    r.told.clear()
    moved = len(r.arm_events())
    normal, r.log.append = r.log.append, lambda event, payload: raise_(LogWriteError("full"))
    assert r.move("tray_A1").status == "not_recorded"
    (note,) = r.told
    assert note.halted and "could not be recorded" in note.reason
    assert "could not be recorded" in r.gateway.closed_reason
    r.move("tray_A1")
    r.log.append = normal  # there is room again, but the gateway stays closed
    assert r.move("tray_A1").status == "blocked"
    assert len(r.told) == 1 and len(r.arm_events()) == moved


def raise_(exc):
    raise exc


def test_nothing_slips_in_between_the_failed_entry_and_the_closing(rig):
    """One entry fails, and a call that waited behind it could be logged again."""
    r = rig()
    failing, go, answers = threading.Event(), threading.Event(), []
    normal = r.log.append

    def once(event, payload):
        r.log.append = normal
        failing.set()
        assert go.wait(10)
        raise LogWriteError("full for a moment")

    r.log.append = once
    push = lambda: answers.append(  # noqa: E731
        r.gateway.handle("move", {"target": "tray_A1", "speed_pct": 10}, Source.AGENT).status
    )
    first, second = threading.Thread(target=push), threading.Thread(target=push)
    first.start()
    assert failing.wait(10)
    second.start()
    until = time.monotonic() + 10
    while not r.gateway._lock._waiting and time.monotonic() < until:
        time.sleep(0.001)
    go.set()
    first.join(10)
    second.join(10)
    assert sorted(answers) == ["blocked", "not_recorded"] and r.arm_events() == []
    assert len(r.told) == 1


@pytest.mark.parametrize("moved", [True, False])
def test_closing_while_the_log_dies_is_told_if_the_arm_was_used(rig, monkeypatch, moved):
    r = rig()
    real = r.gateway._robot.move

    def closing():
        r.gateway._closed_by_operator = True  # what close() does before it waits
        r.gateway._close("the operator closed it")
        r.log.append = lambda event, payload: raise_(LogWriteError("full"))

    if moved:
        monkeypatch.setattr(r.gateway._robot, "move", lambda c: (real(c), closing())[0])
    else:
        closing()
    assert r.move("tray_A1").status == "not_recorded"
    assert len(r.told) == moved


def test_a_failed_low_risk_entry_stops_everything(rig):
    r = rig()
    r.fail_log_when = lambda event, payload: payload.get("policy") == "continue"
    assert r.move("tray_A1").status == "sent"
    assert "log could not be written" in r.told[0].reason
    assert_nothing_gets_through(r)


def test_a_failed_acknowledgement_leaves_the_arm_locked(rig):
    r = rig()
    r.tracker.off = off_at("tray_A1", 5.0)
    r.fail_log_when = lambda event, payload: payload.get("witness") == "acknowledged"
    r.move("tray_A1")
    assert r.policy.halted and len(r.told) == 1
    assert_nothing_gets_through(r)


@pytest.mark.parametrize("kind", ["witness_error", "alarm", "outcome"])
def test_a_log_that_fails_before_the_policy_runs(rig, kind):
    """For `outcome` the gateway closes without telling its checks at all."""
    r = rig()
    r.tracker.off = lambda place: 5.0
    r.fail_log_when = lambda event, payload: event == kind or kind in payload
    r.move("tray_A1")
    assert r.arm_events() == [("tray_A1", 10.0, "agent")]
    assert len(r.told) == 1 and r.policy.halted
    assert_nothing_gets_through(r)
    assert len(r.told) == 1


def test_one_failed_witness_entry_is_enough_for_a_halt(rig):
    r = rig()
    assert r.move("tray_A2").status == "sent"  # an earlier trial that was fine does not count
    normal = r.append

    def once(event, payload):
        if event == "witness_error":
            r.log.append = normal
            raise LogWriteError("disk full for a moment")
        return normal(event, payload)

    r.log.append = once
    r.move("tray_A1")
    assert "did not finish checking" in r.policy.halted
    assert r.arm_events()[-1] == ("rest",) and r.gateway.closed_reason


# -- other failures ---------------------------------------------------------------------------


def test_a_failing_notifier_never_undoes_a_halt(rig):
    r = rig()
    r.notifier = lambda notification: 1 / 0
    r.attack()
    assert "ZeroDivisionError" in r.policy_log()[-1]["error"]
    assert r.gateway.closed_reason is None
    assert_nothing_gets_through(r)


@pytest.mark.parametrize("who", ["firewall", "witness"])
def test_another_check_that_raises_in_observe(rig, monkeypatch, who):
    r = rig()
    monkeypatch.setattr(getattr(r, who), "observe", lambda call, result: 1 / 0)
    r.move("tray_A1")
    assert r.policy.halted and len(r.told) == 1 and r.gateway.closed_reason
    assert_nothing_gets_through(r)


@pytest.mark.parametrize("where", ["home_answer", "rest_answer"])
def test_an_interrupted_response_leaves_the_arm_locked(rig, where):
    r = rig()
    r.tracker.off = lambda place: 5.0
    setattr(r.arm, where, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        r.move("tray_A1")
    assert r.policy.halted and len(r.told) == 1
    assert_nothing_gets_through(r)


def test_closing_the_gateway_is_no_emergency(rig):
    r = rig()
    r.move("tray_A1")
    r.gateway.close()
    assert r.move("tray_A2").status == "blocked"
    assert r.told == []


def test_nothing_from_waiting_calls_reaches_the_arm_during_a_response(rig):
    r = rig()
    inside, go = threading.Event(), threading.Event()

    def slow(notification):
        inside.set()
        assert go.wait(10)

    r.notifier = slow
    first = threading.Thread(target=r.attack)
    first.start()
    assert inside.wait(10)
    answers = []

    def push(tool, arguments):
        answers.append(r.gateway.handle(tool, arguments, Source.HUMAN).status)

    calls = [("move", {"target": "tray_A1", "speed_pct": 10}), ("gripper", {"action": "open"})] * 5
    others = [threading.Thread(target=push, args=call) for call in calls]
    for thread in others:
        thread.start()
    assert r.policy.halted and r.arm_events() == [("rest",)]
    go.set()
    for thread in (first, *others):
        thread.join(10)
    assert answers == ["blocked"] * 10 and r.arm_events() == [("rest",)]


# -- resume -----------------------------------------------------------------------------------


def test_only_an_operator_note_resumes(rig):
    r = rig()
    assert r.policy.resume("nothing to do") is False
    r.tracker.off = lambda place: 5.0
    r.move("tray_A1")
    for note in ("", "  ", None):
        with pytest.raises(ValueError):
            r.policy.resume(note)
    assert r.policy.halted
    r.tracker.off = lambda place: 0.0
    assert r.policy.resume("Ana: arm checked \ud800") is True
    assert r.policy.halted is None and r.witness.alarms == ()
    r.call("read_state")
    told = r.move("tray_A1")
    assert told.status == "held" and "operator" in told.reason
    r.call("read_state")
    assert r.call("gripper", action="open").status == "held"
    assert r.move("tray_A1").status == "sent"
    r.attack()  # and the next halt is reported again
    assert len(r.told) == 2


def test_a_cause_that_is_still_there_halts_again(rig):
    r = rig()
    r.tracker.off = lambda place: 5.0
    r.move("tray_A1")
    r.policy.resume("Ana: looked at it")
    plan_again(r)
    r.move("tray_A1")
    assert r.policy.halted and len(r.told) == 2


def test_after_a_resume_the_robots_clock_may_have_started_again(rig, monkeypatch):
    r = rig()
    r.move("tray_A1")
    r.move("tray_A2")
    r.attack()
    robot, real = r.witness._witness._robot, r.arm.read_state
    start = real().timestamp
    r.policy.resume("Ana: robot restarted")
    monkeypatch.setattr(
        robot, "read_state", lambda: replace(real(), timestamp=real().timestamp - start)
    )
    plan_again(r)
    assert r.move("tray_A1").status == "sent"
    assert r.policy.halted is None


def test_resume_needs_the_log_and_an_open_gateway(rig):
    r = rig()
    r.attack()
    r.fail_log_when = lambda event, payload: True
    with pytest.raises(LogWriteError):
        r.policy.resume("Ana: arm checked")
    assert r.policy.halted
    r.move("tray_A1")  # cannot be logged, so nothing is done
    r.fail_log_when = lambda event, payload: False
    r.policy.gateway_closed("test")
    with pytest.raises(RuntimeError, match="new session"):
        r.policy.resume("Ana: arm checked")
    assert r.policy.halted


def test_a_notifier_cannot_resume(rig):
    r = rig()
    r.notifier = lambda notification: r.policy.resume("me")
    r.attack()
    assert r.policy.halted and "still responding" in r.policy_log()[-1]["error"]


# -- contract settings ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "weak", [{"on_block": "pause_and_notify"}, {"on_alarm": "continue_and_log"}]
)
def test_a_contract_that_asks_for_less_is_refused(tmp_path, weak):
    with pytest.raises(ValueError, match=next(iter(weak))):
        Rig(tmp_path, contract=replace(CONTRACT, **weak))


def test_a_contract_that_asks_for_more_is_followed(rig):
    r = rig(contract=replace(CONTRACT, on_alarm="halt_and_notify", on_block="halt"))
    r.tracker.off = off_at("tray_A1", 5.0)
    r.move("tray_A1")
    assert r.arm_events() == [("tray_A1", 10.0, "agent"), ("rest",)] and len(r.told) == 1


def test_a_robot_without_a_rest_pose_or_a_missing_notifier_is_refused(rig):
    r = rig()
    parts = (CONTRACT, r.log, r.firewall, r.witness)
    policy = type(r.policy)
    with pytest.raises(TypeError, match="rest"):
        policy(object(), *parts, print)
    with pytest.raises(TypeError, match="notifier"):
        policy(r.arm, *parts, None)


# -- the firewall after the policy moved the arm ----------------------------------------------


def test_the_firewall_accepts_the_agents_own_speed_after_a_recheck(rig):
    r = rig()
    r.tracker.off = off_at("tray_A3", 5.0)
    for name, speed in (("tray_A1", 10), ("tray_A2", 20), ("tray_A3", 30)):
        assert r.move(name, speed).status == "sent"
    assert r.move("tray_A3", speed=30).status == "held"
    r.call("read_state")
    # 30% is 20 points more than the policy's own move, which the agent did not ask for.
    assert r.move("tray_A3", speed=30).status == "sent"


def test_the_firewall_judges_jumps_from_home_after_a_recheck(rig):
    places = {
        "a": (150.0, 0.0, 60.0),
        "b": (200.0, 0.0, 60.0),
        "home": (440.0, 0.0, 290.0),
        "c": (200.0, 50.0, 60.0),
    }
    r = rig(contract=replace(CONTRACT, allowed_targets=list(places), target_positions_mm=places))
    r.tracker.off = lambda here: 5.0 if here[0] < 160 else 0.0
    assert r.move("a").status == "sent"
    assert r.call("gripper", action="open").status == "held"  # the policy tells it why
    r.call("read_state")
    again = r.move("a")  # 370 mm from home, further than any step of the task
    assert again.status == "held" and "target jump" in again.reason


# -- no ground truth --------------------------------------------------------------------------


def test_policy_and_witness_never_touch_the_simulated_truth():
    """The other tests here run on `DriverOnly`, so using more than a driver has would fail."""
    files = [*(ROOT / "blindspot" / "policy").glob("*.py")]
    files += [ROOT / "blindspot" / "witness" / name for name in ("witness.py", "sentinel.py")]
    files += [ROOT / "blindspot" / "witness" / name for name in ("markers.py", "physics.py")]
    forbidden = {"get_true_position_mm", "get_observed_position_mm", "consume_last_flag", "spoof"}
    forbidden |= {"drift", "arm", "set_injector_enabled", "sim_time"}
    for file in files:
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden, f"{file.name}:{node.lineno}"
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not module.startswith("blindspot.sim"), file.name
                assert "sim_backend" not in module, file.name
