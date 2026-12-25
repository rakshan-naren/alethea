"""The witness in the gateway: trials, alarms, holds, and failures."""

import json
import math
import threading
from dataclasses import replace

import pytest

pytest.importorskip("cv2")

from blindspot.agent import Gateway, Pipeline, Source  # noqa: E402
from blindspot.agent.gateway import ToolResult  # noqa: E402
from blindspot.agent.pipeline import ToolCall, VerdictType  # noqa: E402
from blindspot.core.config import Config  # noqa: E402
from blindspot.core.contract import load_contract  # noqa: E402
from blindspot.core.models import Command, Decision, DecisionType  # noqa: E402
from blindspot.drivers.sim_backend import SimBackend  # noqa: E402
from blindspot.log import BlackBoxLog, LogWriteError, verify  # noqa: E402
from blindspot.sim.injectors import SpoofInjector  # noqa: E402
from blindspot.witness import (  # noqa: E402
    AT_ONCE,
    SIM_LAYOUT,
    SIM_LENS,
    Calibration,
    MarkerTracker,
    Measurement,
    NoiseModel,
    RealityWitness,
    Settling,
    SimCamera,
    Threshold,
    WitnessCheck,
)
from blindspot.witness.witness import (  # noqa: E402
    BLIND,
    BUMPED,
    DRIFT,
    LARGE_ERROR,
    is_trial,
    open_witnessed_gateway,
    place_of,
)

CONTRACT = load_contract("contracts/place_samples.yaml")
COV = tuple(tuple(0.25 if i == j else 0.0 for j in range(3)) for i in range(3))
CALIBRATION = Calibration(NoiseModel((0.0, 0.0, 0.0), COV, 100), Threshold(0.5, 8.0, 0.002, 9, 1))


class FakeCamera:
    lens = SIM_LENS

    def __init__(self):
        self.reads = 0

    def read(self):
        self.reads += 1
        return self.reads


class FakeTracker:
    """Sees the true position plus an offset, unless told otherwise."""

    lens = SIM_LENS

    def __init__(self, robot):
        self.robot, self.offset, self.blind, self.bump, self.error = robot, 0.0, False, None, None

    def measure(self, image):
        if self.error:
            raise self.error
        if self.blind or self.bump:
            return Measurement(None, "covered", self.bump)
        x, y, z = self.robot.arm.get_true_position_mm()
        return Measurement((x + self.offset, y, z))

    def set_baseline(self, images):
        self.bump = None


class Rig:
    def __init__(self, folder, spoof=None, calibration=CALIBRATION):
        self.robot = SimBackend(contract=CONTRACT, spoof=spoof)
        self.robot.connect()
        self.robot.enable()
        self.camera = FakeCamera()
        self.tracker = FakeTracker(self.robot)
        self.path = folder / "run.jsonl"
        self.log = BlackBoxLog(self.path)
        witness = RealityWitness(self.robot, self.camera, self.tracker, CONTRACT, AT_ONCE)
        self.check = WitnessCheck(witness, calibration, CONTRACT, self.log)
        self.gateway = Gateway(self.robot, CONTRACT, self.log, Pipeline([self.check]))

    def move(self, target="tray_A1", **arguments):
        self.robot.step()
        call = arguments or {"target": target}
        return self.gateway.handle("move", {"speed_pct": 10, **call}, Source.AGENT)

    def entries(self, kind):
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [e["payload"] for e in map(json.loads, lines) if e["event_type"] == kind]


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


def test_one_entry_per_trial(rig):
    r = rig()
    for name in ("tray_A1", "tray_A2", "home", "tray_A3"):
        assert r.move(name).status == "sent"
    trials = r.entries("witness_error")
    assert [t["trial"] for t in trials] == [1, 2, 3]
    assert trials[1]["claimed_mm"] == [220.0, 0.0, 60.0]
    assert trials[1]["error_mm"] == [0.0, 0.0, 0.0]
    assert verify(r.path).ok


def test_not_carried_out_is_not_a_trial(rig):
    r = rig()
    assert r.move(xyz=[900, 0, 60]).status == "refused"
    assert r.move("nowhere").status == "invalid"
    assert r.camera.reads == 0 and r.entries("witness_error") == []


def test_a_failed_move_is_a_trial(rig, monkeypatch):
    r = rig()
    answer = Decision(DecisionType.HALT, "failed: no answer")
    monkeypatch.setattr(r.robot, "move", lambda command: answer)
    assert r.move().status == "failed"
    (trial,) = r.entries("witness_error")
    assert trial["move"] == "failed"
    # Not having arrived is no contradiction then.
    assert {c["check"]: c["status"] for c in trial["physics"]}["arrived"] == "skipped"


def test_trials_given_as_coordinates():
    def command(target, xyz):
        return Command("move", target, xyz, 10.0, "agent", 0.0)

    assert not is_trial(command("home", (250.0, 0.0, 200.0)), CONTRACT)
    assert not is_trial(command("(xyz)", (250.0, 0.5, 200.0)), CONTRACT)
    assert is_trial(command("(xyz)", (220.0, 0.0, 60.0)), CONTRACT)
    assert is_trial(command("(xyz)", (400.0, 0.0, 60.0)), CONTRACT)
    # `home` close to another target: it may be work, so it counts.
    places = {**CONTRACT.target_positions_mm, "home": (220.0, 0.0, 60.5)}
    close = replace(CONTRACT, target_positions_mm=places)
    both = command("(xyz)", (220.0, 0.0, 60.5))
    assert is_trial(both, close) and place_of(both, close) == "tray_A2"


def test_the_place_of_a_trial():
    def place(target, xyz=(220.0, 0.0, 60.0)):
        return place_of(Command("move", target, xyz, 10.0, "agent", 0.0), CONTRACT)

    assert place("tray_A2") == "tray_A2"
    assert place("(xyz)", (220.5, 0.0, 60.0)) == "tray_A2"
    assert place("(xyz)", (222.0, 0.0, 60.0)) is None
    assert place("(xyz)", (250.0, 0.0, 200.0)) is None  # home has no mean


def test_the_error_is_claimed_minus_observed(rig):
    r = rig()
    r.tracker.offset = 0.25
    r.move()
    r.move("tray_A2")
    first, second = r.entries("witness_error")
    assert first["error_mm"] == pytest.approx([-0.25, 0.0, 0.0])
    # The reading of the trial before is there to compare with.
    status = [{c["check"]: c["status"] for c in t["physics"]}["timestamp"] for t in (first, second)]
    assert status[0] == "skipped" and status[1] != "skipped"


OWN_MEANS = replace(CALIBRATION, target_means={"tray_A1": (0.9, 0.0, 0.0)})


def test_each_target_is_compared_with_its_own_mean(rig, monkeypatch):
    r = rig(calibration=OWN_MEANS)
    r.tracker.offset = -0.9  # what is normal at tray_A1
    for _ in range(5):
        assert r.move("tray_A1").status == "sent"
    assert r.move(xyz=[220.0, -80.2, 60.0]).status == "sent"  # a raw move to the same place
    trials = r.entries("witness_error")
    assert {t["mean_of"] for t in trials} == {"tray_A1"} and r.check.alarms == ()
    assert all(t["distance_mm"] < 1e-9 and t["statistic"] == 0 for t in trials)

    # After a failed move the place is not known, so the overall mean is used.
    with monkeypatch.context() as patch:
        answer = Decision(DecisionType.HALT, "failed: no answer")
        patch.setattr(r.robot, "move", lambda command: answer)
        r.move("tray_A1")
    last = r.entries("witness_error")[-1]
    assert last["mean_of"] is None and last["distance_mm"] == pytest.approx(0.9)


def test_drift_at_a_target_with_its_own_mean_is_seen(rig):
    r = rig(calibration=OWN_MEANS)
    for trial in range(1, 30):
        r.tracker.offset = -0.9 + 0.2 * trial
        r.move("tray_A1")
        if r.check.alarms:
            break
    assert [a.kind for a in r.check.alarms] == [DRIFT] and 3 < trial < 11


def test_one_large_error_is_an_alarm(rig):
    # Tolerance 1.0, noise 0.5: the limit is 3.25 mm.
    r = rig()
    r.tracker.offset = 3.2
    r.move()
    assert r.check.alarms == ()
    entry = r.entries("witness_error")[-1]
    assert entry["over_tolerance"] and entry["distance_limit_mm"] == pytest.approx(3.25)
    r.tracker.offset = -3.3  # the other way, so that the sum stays small
    r.move("tray_A2")
    assert [a.kind for a in r.check.alarms] == [LARGE_ERROR]
    assert r.move("tray_A3").status == "held"


@pytest.mark.parametrize("claim", [1e6, 1e160, -1.7e308])
def test_an_absurd_claim_is_a_large_error_not_a_gap(rig, monkeypatch, claim):
    r = rig()
    real = r.robot.read_state
    monkeypatch.setattr(
        r.robot, "read_state", lambda: replace(real(), tool_xyz_mm=(claim, 0.0, 60.0))
    )
    r.move()
    assert [a.kind for a in r.check.alarms] == [LARGE_ERROR, DRIFT]
    (trial,) = r.entries("witness_error")
    assert trial["claimed_mm"][0] == claim and trial["error_mm"] is not None
    assert trial["missing_of_last"] == [0, 1] and r.gateway.closed_reason is None


def test_alarm_holds_moves_until_acknowledged(rig):
    r = rig()
    r.tracker.offset = 20.0
    r.move()
    assert [a.kind for a in r.check.alarms] == [LARGE_ERROR, DRIFT]
    assert [a["kind"] for a in r.entries("alarm")] == [LARGE_ERROR, DRIFT]
    assert r.move("tray_A2").status == "held"
    assert r.move("home").status == "held"
    assert r.gateway.handle("read_state", {}, Source.AGENT).status == "ok"
    assert r.gateway.handle("acknowledge", {}, Source.AGENT).status == "invalid"
    with pytest.raises(ValueError):
        r.check.acknowledge(" ")
    assert len(r.check.acknowledge("operator: checked")) == 2
    assert r.entries("note")[-1]["witness"] == "acknowledged"
    # The cause is still there, so the next trial raises it again.
    assert r.move("tray_A2").status == "sent"
    assert [a.kind for a in r.check.alarms] == [LARGE_ERROR, DRIFT]
    r.check.acknowledge("operator: fixed")
    r.tracker.offset = 0.0
    r.move("tray_A3")
    assert r.entries("witness_error")[-1]["statistic"] == 0.0  # no old evidence left


def go(r, pattern):
    """One trial per letter: `.` measured, `x` not. Returns the alarms after each."""
    kinds = []
    for i, letter in enumerate(pattern):
        r.tracker.blind = letter == "x"
        assert r.move(f"tray_A{i % 12 + 1}").status == "sent"
        kinds.append([alarm.kind for alarm in r.check.alarms])
    return kinds


@pytest.mark.parametrize("pattern", ["xxx", ".xxx", "x.x.x", "xx..x", "xx...x..xx"])
def test_blind_after_three_of_five(rig, pattern):
    r = rig()
    kinds = go(r, pattern)
    assert kinds[-1] == [BLIND] and not any(kinds[:-1])
    last = r.entries("witness_error")[-1]
    assert last["error_mm"] is None and last["observed_mm"] is None
    assert last["statistic"] is None and last["distance_mm"] is None
    assert last["missing_of_last"][0] == 3
    assert r.move("tray_A12").status == "held"


def test_two_of_five_missing_are_not_blind(rig):
    assert not any(go(rig(), "xx...xx...x...x"))


def test_an_acknowledgement_starts_the_missing_count_again(rig):
    r = rig()
    go(r, "xxx")
    r.check.acknowledge("operator: lens cleaned")
    assert not any(go(r, "xx"))
    assert go(r, "x") == [[BLIND]]


def test_a_bump_needs_a_new_baseline(rig):
    r = rig()
    r.tracker.bump = "camera bumped"
    r.move()
    assert [a.kind for a in r.check.alarms] == [BUMPED]
    assert r.entries("witness_error")[-1]["bump"] == "camera bumped"
    assert r.move("tray_A2").status == "held"
    r.check.acknowledge("operator: seen")
    r.move("tray_A2")
    assert [a.kind for a in r.check.alarms] == [BUMPED]
    r.check.set_camera_baseline("operator: camera fixed")
    assert r.check.alarms  # a baseline alone does not clear an alarm
    r.check.acknowledge("operator: camera fixed")
    r.move("tray_A3")
    assert r.check.alarms == ()


@pytest.mark.parametrize("part", ["camera", "robot"])
def test_failures_inside_count_as_no_measurement(rig, monkeypatch, part):
    r = rig()

    def broken(*args):
        raise OSError("unplugged")

    if part == "camera":
        monkeypatch.setattr(r.camera, "read", broken)
    else:
        monkeypatch.setattr(r.robot, "read_state", broken)
    assert r.move().status == "sent"
    (trial,) = r.entries("witness_error")
    assert trial["error_mm"] is None and "unplugged" in trial["reason"]
    assert r.gateway.closed_reason is None


def test_text_the_log_cannot_hold_is_made_loggable(rig):
    r = rig()
    r.check.set_camera_baseline("operator \ud800")
    r.tracker.error = OSError("driver says \udcff")
    r.move()
    assert "driver says \\udcff" in r.entries("witness_error")[-1]["reason"]
    r.move("tray_A2")
    r.move("tray_A3")
    assert [a.kind for a in r.check.alarms] == [BLIND]
    r.tracker.error = None
    r.check.acknowledge("operator \ud800")
    assert r.entries("note")[-1]["note"] == "operator \\ud800"
    assert r.move("tray_A4").status == "sent" and r.gateway.closed_reason is None
    assert verify(r.path).ok


def test_a_new_baseline_forgets_old_evidence_and_is_logged(rig):
    r = rig()
    r.tracker.offset = 1.5
    r.move()
    assert r.entries("witness_error")[-1]["statistic"] > 2
    r.check.set_camera_baseline("operator: camera wiped")
    assert r.entries("note")[-1]["note"] == "operator: camera wiped"
    r.tracker.offset = 0.0
    r.move("tray_A2")
    assert r.entries("witness_error")[-1]["statistic"] == 0.0


def test_log_failure_closes_everything(rig, monkeypatch):
    r = rig()
    real = r.log.append

    def append(event, payload):
        if event == "witness_error":
            raise LogWriteError("disk full")
        return real(event, payload)

    monkeypatch.setattr(r.log, "append", append)
    r.move()
    assert r.gateway.closed_reason is not None
    assert r.move("tray_A2").status == "blocked"
    # Not only the gateway refuses: so does the check itself.
    assert r.check.check(tool_call()).type is VerdictType.BLOCK


def test_a_failed_acknowledgement_keeps_the_alarm(rig, monkeypatch):
    r = rig()
    r.tracker.offset = 20.0
    r.move()
    with monkeypatch.context() as patch:
        patch.setattr(r.log, "append", lambda *a: (_ for _ in ()).throw(LogWriteError("full")))
        with pytest.raises(LogWriteError):
            r.check.acknowledge("operator")
    assert r.check.alarms
    assert r.move("tray_A2").status in ("held", "blocked")


@pytest.mark.parametrize("mode", ["stale", "replay"])
def test_an_old_claim_is_noticed(rig, mode):
    r = rig(spoof=SpoofInjector(mode, replay_lag=2))
    for name in ("tray_A1", "tray_A3", "tray_A12"):
        if r.check.alarms:
            break
        r.move(name)
    assert DRIFT in [a.kind for a in r.check.alarms]
    found = [c for t in r.entries("witness_error") for c in t["physics"]]
    assert any(c["status"] == "suspicious" for c in found)


def test_missing_claims_are_never_filled_in(rig):
    r = rig(spoof=SpoofInjector("missing"))
    for name in ("tray_A1", "tray_A2", "tray_A3"):
        r.move(name)
    assert [a.kind for a in r.check.alarms] == [BLIND]
    assert all(t["claimed_mm"] is None for t in r.entries("witness_error"))


def tool_call(target="tray_A1"):
    command = Command("move", target, CONTRACT.target_positions_mm[target], 10.0, "agent", 0.0)
    return ToolCall("0-1", "move", "agent", "agent", {}, command, 0.0)


def test_one_trial_at_a_time(rig):
    r = rig()
    sent = ToolResult("sent", "", "0-1")
    thread = threading.Thread(target=r.check.observe, args=(tool_call(), sent))
    with r.check._lock:
        thread.start()
        thread.join(0.2)
        assert thread.is_alive() and r.camera.reads == 0
    thread.join(5)
    assert not thread.is_alive() and len(r.entries("witness_error")) == 1


def test_the_sentinel_rests_while_its_alarm_is_active(rig):
    r = rig()
    r.tracker.offset = 20.0
    for _ in range(2):  # the second one was already on its way
        r.check.observe(tool_call(), ToolResult("sent", "", "0-1"))
    first, second = r.entries("witness_error")
    assert first["statistic"] is not None and second["statistic"] is None
    assert len(r.entries("alarm")) == 2  # not reported again


def test_the_wrong_calibration_or_camera_is_refused(rig):
    r = rig()
    flat = NoiseModel((0.0, 0.0), ((1.0, 0.0), (0.0, 1.0)), 100)
    with pytest.raises(ValueError, match="x, y and z"):
        WitnessCheck(None, Calibration(flat, CALIBRATION.threshold), CONTRACT, r.log)
    r.camera.lens = replace(SIM_LENS, fx=1000.0)
    with pytest.raises(ValueError, match="lens"):
        RealityWitness(r.robot, r.camera, r.tracker, CONTRACT, AT_ONCE)


def test_acknowledge_from_another_thread(rig):
    r = rig()
    r.tracker.offset = 20.0
    r.move()
    thread = threading.Thread(target=r.check.acknowledge, args=("operator",))
    thread.start()
    thread.join(5)
    assert not thread.is_alive() and r.check.alarms == ()


# -- waiting for the arm -----------------------------------------------------------------------


class SlowArm:
    """Reports a position from a list, one per reading; the last one repeats."""

    def __init__(self, xs):
        self.xs = list(xs)
        self.sim = SimBackend(contract=CONTRACT)
        self.sim.connect()
        self.reads = 0

    def read_state(self):
        self.reads += 1
        self.sim.arm._claimed_position_mm = (self.xs[min(self.reads, len(self.xs)) - 1], 0.0, 60.0)
        return self.sim.read_state()


def wait(xs, clock=None):
    arm = SlowArm(xs)
    now = [0.0]
    witness = RealityWitness(
        arm,
        FakeCamera(),
        FakeTracker(arm.sim),
        CONTRACT,
        Settling(poll_s=0.1, grace_s=1.0, timeout_s=3.0),
        clock=clock or (lambda: now[0]),
        sleep=lambda s: now.__setitem__(0, now[0] + s),
    )
    return witness.observe(Command("move", "tray_A2", (220.0, 0.0, 60.0), 10.0, "agent", 0.0)), arm


def test_it_waits_until_the_arm_has_arrived():
    # Still for a moment first: that must not be taken for having arrived.
    seen, _ = wait([180, 180, 180, 180, 200, 215, 220, 220, 220])
    assert seen.claimed_mm == (220, 0.0, 60.0)


def test_waiting_has_a_limit():
    seen, arm = wait(range(0, 1000, 5))
    assert seen.error_mm is None and "settle" in seen.reason
    assert arm.reads < 40
    seen, arm = wait(range(0, 1000, 5), clock=lambda: math.nan)
    assert arm.reads < 40
    seen, _ = wait([180])
    assert seen.claimed_mm == (180, 0.0, 60.0)
    assert any(c.name == "arrived" and c.status.value == "suspicious" for c in seen.physics)


def test_with_a_rendered_camera(tmp_path):
    robot = SimBackend(contract=CONTRACT)
    robot.connect()
    robot.enable()
    camera = SimCamera(robot.arm.get_true_position_mm, rng=Config(5).rng)
    witness = RealityWitness(robot, camera, MarkerTracker(SIM_LENS, SIM_LAYOUT), CONTRACT, AT_ONCE)
    wide = tuple(tuple(9.0 if i == j else 0.0 for j in range(3)) for i in range(3))
    model = Calibration(NoiseModel((0.0,) * 3, wide, 100), Threshold(0.5, 8.0, 0.002, 9, 1))
    now = [0.0]
    with BlackBoxLog(tmp_path / "run.jsonl") as log:
        gateway, _, check = open_witnessed_gateway(
            robot, CONTRACT, log, witness, model, clock=lambda: now[0]
        )
        with gateway:
            # Seen by the firewall first, so that nothing it stops becomes a trial.
            start = json.loads((tmp_path / "run.jsonl").read_text().splitlines()[0])["payload"]
            assert start["checks"] == ["intent_firewall", "reality_witness"]
            check.set_camera_baseline("start")
            for name in ("tray_A1", "tray_A2"):
                now[0] += 3
                robot.step()
                move = {"target": name, "speed_pct": 10}
                assert gateway.handle("move", move, Source.AGENT).status == "sent"
            assert check.alarms == ()
            camera.push(shift_mm=(15, 0, 0))
            now[0] += 3
            gateway.handle("move", {"target": "tray_A3", "speed_pct": 10}, Source.AGENT)
            assert [a.kind for a in check.alarms] == [BUMPED]


@pytest.mark.parametrize("where", ["overall", "target"])
@pytest.mark.parametrize(("offset", "refused"), [(0.9, False), (1.1, True)])
def test_a_calibration_that_hides_an_offset_over_the_tolerance_is_refused(
    rig, where, offset, refused
):
    if where == "overall":
        noise = replace(CALIBRATION.noise, mean=(0.0, -offset, 0.0))
        calibration = replace(CALIBRATION, noise=noise)
    else:
        calibration = replace(CALIBRATION, target_means={"tray_A1": (0.0, -offset, 0.0)})
    if refused:
        with pytest.raises(ValueError, match="more than the tolerance"):
            rig(calibration=calibration)
    else:
        rig(calibration=calibration)
