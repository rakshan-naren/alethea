"""PiperBackend specifics, against the fake SDK. No CAN, no hardware."""

import ast
import importlib.util
import inspect
import re
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from fake_piper import FAULT_BITS, FakeClock, FakePiper

from blindspot.core.contract import load_contract
from blindspot.core.models import Command, DecisionType
from blindspot.drivers import (
    DriverConnectionError,
    DriverDisableError,
    DriverEnableError,
    PiperBackend,
)
from blindspot.drivers.piper_backend import tool_offset_mm

ROOT = Path(__file__).parent.parent
CONTRACT = load_contract(ROOT / "contracts" / "place_samples.yaml")
GOOD = Command("move", "tray_A1", (300.0, 10.0, 100.25), 20.0, "agent", 0.0)
STOP_CALL = ("MotionCtrl_1", 1, 0, 0)


@pytest.fixture
def fake():
    return FakePiper(FakeClock())


def make(fake, contract=CONTRACT, tool_length_mm=0.0, **kwargs):
    return PiperBackend(
        contract,
        sdk_factory=lambda name: fake,
        clock=fake.clock,
        monotonic=fake.clock.monotonic,
        sleep=fake.clock.sleep,
        tool_length_mm=tool_length_mm,
        **kwargs,
    )


@pytest.fixture
def robot(fake):
    return make(fake)


@pytest.fixture
def ready(robot, fake):
    robot.connect()
    robot.enable()
    fake.calls.clear()
    fake.bus.count = 0
    return robot


def assert_refused_silently(robot, fake, match):
    decision = robot.move(GOOD)
    assert decision.decision is DecisionType.HALT
    assert re.search(match, decision.reason), decision.reason
    assert fake.calls == []


def test_fake_matches_real_sdk():
    sdk = pytest.importorskip("piper_sdk")
    for name, method in inspect.getmembers(FakePiper, inspect.isfunction):
        if name[0].isupper():
            real = inspect.signature(getattr(sdk.C_PiperInterface_V2, name))
            assert list(inspect.signature(method).parameters) == list(real.parameters), name


# -- connect / enable / disable ---------------------------------------------------


def test_connect_sends_nothing(robot, fake):
    robot.connect()
    assert fake.bus.count == 0
    assert not robot.is_enabled


def test_connect_times_out_on_silent_bus(robot, fake):
    fake.silent = {"joints"}
    start = fake.clock.now
    with pytest.raises(DriverConnectionError, match="no joint feedback"):
        robot.connect()
    assert fake.clock.now - start < 4
    assert not robot.is_connected
    assert not fake.connected


def test_connect_ignores_feedback_cached_from_before(robot, fake):
    fake.connected = True
    fake.frozen_stamp = fake.clock.now
    with pytest.raises(DriverConnectionError, match="no joint feedback"):
        robot.connect()


def test_connect_wraps_sdk_errors(fake):
    def broken(name):
        raise ConnectionError("['can0' Interface __init__ ERROR]")

    with pytest.raises(DriverConnectionError, match="could not open CAN"):
        PiperBackend(CONTRACT, sdk_factory=broken).connect()


def test_enable_not_confirmed_raises(robot, fake):
    fake.enable_works = False
    robot.connect()
    with pytest.raises(DriverEnableError, match="motor power is|no motor feedback"):
        robot.enable()
    assert not robot.is_enabled


def test_enable_with_unreported_motor_raises(robot, fake):
    fake.reporting[4] = False
    robot.connect()
    with pytest.raises(DriverEnableError, match="no motor feedback"):
        robot.enable()


def test_disable_not_confirmed_raises(ready, fake):
    fake.disable_works = False
    with pytest.raises(DriverDisableError, match="Assume the arm has power"):
        ready.disable()
    assert not ready.is_enabled


def test_disable_without_feedback_is_not_reported_as_success(ready, fake):
    fake.silent = {"low"}
    with pytest.raises(DriverDisableError):
        ready.disable()


def test_disable_works_when_someone_else_enabled(robot, fake):
    fake.power = [True] * 6
    robot.connect()
    robot.disable()
    assert fake.power == [False] * 6


# -- state ------------------------------------------------------------------------


def test_state_units_and_timestamp(ready, fake):
    state = ready.read_state()
    assert state.joint_angles_deg == (1.0, 2.0, -3.0, 4.0, 5.0, 6.0)
    assert state.angles_valid == (True,) * 6
    assert state.tool_xyz_mm == (200.0, 0.0, 150.0)
    assert state.joint_temp_c == (30.0, 31.0, 32.0, 33.0, 34.0, 35.0)
    assert state.timestamp == fake.clock.now


def test_zero_current_kept_raw_but_flagged_unreliable(ready):
    state = ready.read_state()
    assert state.joint_current_a == (1.5, 1.2, 0.9, 0.0, 0.0, 0.0)
    assert state.current_valid == (True, True, True, False, False, False)


def test_one_silent_motor_blanks_all_six(ready, fake):
    fake.reporting[1] = False
    state = ready.read_state()
    assert state.joint_current_a == (None,) * 6
    assert state.joint_temp_c == (None,) * 6


def test_unreported_motor_is_none_even_if_the_rate_looks_fine(ready, fake):
    # The real SDK reports Hz 0 here. This covers the second line of defence.
    fake.reporting[1] = False
    fake.low_hz = 200.0
    state = ready.read_state()
    assert state.joint_current_a[1] is None
    assert state.joint_temp_c[1] is None
    assert not state.temp_valid[1]
    assert state.joint_temp_c[0] == 30.0


@pytest.mark.parametrize("offset", [-10.0, 10.0, -1_799_999_000.0])
def test_stale_or_foreign_timestamps_give_none(ready, fake, offset):
    fake.frozen_stamp = fake.clock.now + offset
    state = ready.read_state()
    assert state.joint_angles_deg == (None,) * 6
    assert state.tool_xyz_mm == (None,) * 3
    assert state.joint_current_a == (None,) * 6


# -- move -------------------------------------------------------------------------


def test_move_sends_mode_then_pose_holding_orientation(ready, fake):
    decision = ready.move(replace(GOOD, speed_pct=20.9))
    assert decision.decision is DecisionType.CONTINUE
    assert "not confirmed" in decision.reason
    assert fake.calls == [
        ("MotionCtrl_2", 0x01, 0x02, 20, 0x00),
        ("EndPoseCtrl", 300_000, 10_000, 100_250, 1000, 85_000, 2000),
    ]


def test_move_refused_if_a_motor_lost_power(ready, fake):
    fake.power[2] = False
    assert_refused_silently(ready, fake, "not all powered")


@pytest.mark.parametrize(
    ("stream", "match"),
    [("low", "motor state unknown"), ("status", "status unknown"), ("pose", "pose unknown")],
)
def test_move_refused_without_feedback(ready, fake, stream, match):
    fake.silent = {stream}
    assert_refused_silently(ready, fake, match)


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("arm_status", 1, "arm status is 1"),
        ("arm_status", 7, "arm status is 7"),
        ("ctrl_mode", 2, "control mode 2"),
        ("err_code", 1, "error code"),
    ],
)
def test_move_refused_when_arm_reports_a_problem(ready, fake, field, value, match):
    setattr(fake.status, field, value)
    assert_refused_silently(ready, fake, match)


def test_mode_frame_failure_means_no_pose_sent(ready, fake):
    fake.bus.fail_from = 0
    decision = ready.move(GOOD)
    assert decision.decision is DecisionType.HALT
    assert decision.reason.startswith("failed: MotionCtrl_2: 0 of 1")
    assert "EndPoseCtrl" not in fake.names()


def test_successful_automatic_stop_is_reported_with_warning(ready, fake):
    fake.bus.fail_only = 2  # second of the three pose frames
    decision = ready.move(GOOD)
    assert decision.reason.startswith("failed: mode frame sent, but EndPoseCtrl: 2 of 3")
    assert decision.reason.endswith("emergency stop sent, the arm may sink")
    assert fake.calls[-1] == STOP_CALL
    assert not ready.is_enabled


def test_partly_sent_pose_latches_and_tries_to_stop(ready, fake):
    fake.bus.fail_from = 2  # mode ok, first pose frame ok, rest fail
    decision = ready.move(GOOD)
    assert decision.reason.startswith("failed: mode frame sent, but EndPoseCtrl: 1 of 3")
    assert "emergency stop also failed" in decision.reason
    assert fake.calls[-1] == STOP_CALL
    fake.bus.fail_from = None
    fake.calls.clear()
    assert_refused_silently(ready, fake, "incomplete move")
    with pytest.raises(DriverEnableError):
        ready.enable()


def test_sdk_exception_is_reported_as_failure(ready, fake, monkeypatch):
    def EndPoseCtrl(*args):
        raise OSError("bus gone")

    monkeypatch.setattr(fake, "EndPoseCtrl", EndPoseCtrl)
    decision = ready.move(GOOD)
    assert decision.decision is DecisionType.HALT
    assert "bus gone" in decision.reason


# -- gripper, rest, stop ------------------------------------------------------------


def test_gripper_values(ready, fake):
    ready.gripper("open")
    ready.gripper("close")
    assert fake.calls == [("GripperCtrl", 50_000, 1000, 1, 0), ("GripperCtrl", 0, 1000, 1, 0)]


def test_rest_is_slow_and_does_not_cut_power(ready, fake):
    assert ready.rest().decision is DecisionType.CONTINUE
    assert fake.calls == [("MotionCtrl_2", 1, 1, 10, 0), ("JointCtrl", 0, 0, 0, 0, 0, 0)]
    assert fake.power == [True] * 6


def test_rest_not_reached_is_a_failure(ready, fake, monkeypatch):
    def JointCtrl(*args):
        fake._tx("JointCtrl", args, frames=3)  # sent, but the arm does not move

    monkeypatch.setattr(fake, "JointCtrl", JointCtrl)
    fake.angles = [20_000] * 6
    decision = ready.rest()
    assert decision.decision is DecisionType.HALT
    assert "not confirmed" in decision.reason


def test_rest_allowed_after_bad_target_but_move_is_not(ready, fake):
    fake.status.arm_status = 4
    assert_refused_silently(ready, fake, "arm status")
    assert ready.rest().decision is DecisionType.CONTINUE


def test_stop_sends_stop_and_never_the_resume_code(ready, fake):
    ready.stop()
    assert fake.calls == [STOP_CALL]


def test_failed_stop_is_reported_and_still_latches(ready, fake):
    fake.bus.fail_from = 0
    decision = ready.stop()
    assert decision.decision is DecisionType.HALT
    assert "may not have reached" in decision.reason
    fake.calls.clear()
    assert_refused_silently(ready, fake, "stop")


def test_reconnect_does_not_stack_send_recorders(ready, fake):
    for _ in range(3):
        ready.disconnect()
        ready.connect()
    ready.enable()
    assert ready.move(GOOD).decision is DecisionType.CONTINUE


def test_rest_obeys_a_cap_below_the_rest_speed(fake):
    robot = make(fake, speed_cap_pct=4.0)
    robot.connect()
    robot.enable()
    fake.calls.clear()
    robot.rest()
    assert fake.calls[0] == ("MotionCtrl_2", 1, 1, 4, 0)


def test_rest_refused_on_joint_communication_error_only(ready, fake):
    fake.status.arm_status = 4
    fake.status.err_code = 0x0001  # joint 1 communication
    assert "error code" in ready.rest().reason
    assert fake.calls == []
    fake.status.err_code = 0x0100  # joint 1 angle limit, left by the bad target
    assert ready.rest().decision is DecisionType.CONTINUE


# -- tool tip -----------------------------------------------------------------------


def test_without_tool_length_moves_are_refused_and_position_is_missing(fake):
    robot = make(fake, tool_length_mm=None)
    robot.connect()
    robot.enable()
    fake.calls.clear()
    assert_refused_silently(robot, fake, "tool_length_mm is not set")
    state = robot.read_state()
    assert state.tool_xyz_mm == (None,) * 3
    assert state.tool_xyz_valid == (False,) * 3
    assert state.angles_valid == (True,) * 6


def test_tool_down_move_keeps_the_tip_in_the_workspace(fake):
    fake.pose = [300_000, 0, 300_000, 180_000, 0, 0]
    robot = make(fake, tool_length_mm=145.0)
    robot.connect()
    robot.enable()
    assert robot.read_state().tool_xyz_mm == pytest.approx((300.0, 0.0, 155.0))
    assert robot.move(replace(GOOD, xyz_mm=(300, 0, 20))).decision is DecisionType.CONTINUE
    assert fake.calls[-1] == ("EndPoseCtrl", 300_000, 0, 165_000, 180_000, 0, 0)


def test_j6_below_the_floor_is_refused(fake):
    fake.pose = [300_000, 0, 100_000, 0, 0, 0]  # tool pointing up
    robot = make(fake, tool_length_mm=145.0)
    robot.connect()
    robot.enable()
    fake.calls.clear()
    assert_refused_silently(robot, fake, "J6 point would be at z=-44")


@pytest.mark.parametrize(
    "rotation", [(0, 0, 0), (180_000, 0, 0), (1000, 85_000, 2000), (-30_000, 40_000, 120_000)]
)
def test_tool_offset_matches_the_sdk_demo(rotation):
    spec = importlib.util.find_spec("piper_sdk")
    if spec is None:
        pytest.skip("piper_sdk not installed")
    demo = Path(spec.origin).parent / "demo" / "V2" / "piper_read_tcp_pose.py"
    tree = ast.parse(demo.read_text(encoding="utf-8"))
    tree.body = [n for n in tree.body if getattr(n, "name", "") == "apply_tool_offset"]
    scope = {"math": __import__("math")}
    exec(compile(tree, str(demo), "exec"), scope)
    expected = scope["apply_tool_offset"]((0, 0, 0, *rotation), (0, 0, 0.145))
    assert [round(v * 1000) for v in tool_offset_mm(rotation, 145.0)] == list(expected)


# -- interruptions, sharing, clocks ---------------------------------------------------


def once(action):
    """An `on_sleep` hook that acts the first time only."""
    pending = [action]
    return lambda: pending.pop()() if pending else None


def test_stop_during_enable_ends_it_with_no_more_enable_frames(robot, fake):
    fake.enable_works = False
    robot.connect()
    fake.clock.on_sleep = once(robot.stop)
    with pytest.raises(DriverEnableError, match="stopped by stop"):
        robot.enable()
    assert fake.calls[-1] == STOP_CALL
    assert not robot.is_enabled


def test_stop_as_enable_is_confirmed_still_wins(robot, fake, monkeypatch):
    robot.connect()
    wait = robot._wait_for_power

    def wait_then_stop(*args):
        problem = wait(*args)
        robot.stop()
        return problem

    monkeypatch.setattr(robot, "_wait_for_power", wait_then_stop)
    with pytest.raises(DriverEnableError, match="stopped by stop"):
        robot.enable()
    assert not robot.is_enabled


def test_disable_during_enable_wins(robot, fake):
    robot.connect()
    fake.clock.on_sleep = once(robot.disable)
    with pytest.raises(DriverEnableError, match="disabled"):
        robot.enable()
    assert fake.calls[-1] == ("DisablePiper",)
    assert fake.power == [False] * 6


@pytest.mark.parametrize("interruption", ["stop", "disable", "disconnect"])
@pytest.mark.parametrize("motion", ["move", "rest"])
def test_interruption_between_mode_and_target_blocks_the_target(
    ready, fake, monkeypatch, motion, interruption
):
    send = ready._send

    def send_then_interrupt(name, *args, **kwargs):
        problem = send(name, *args, **kwargs)
        if name == "MotionCtrl_2":
            getattr(ready, interruption)()
        return problem

    monkeypatch.setattr(ready, "_send", send_then_interrupt)
    decision = ready.move(GOOD) if motion == "move" else ready.rest()
    assert decision.decision is DecisionType.HALT
    assert decision.reason.startswith("failed: ")
    assert "MotionCtrl_2" in fake.names()
    assert "EndPoseCtrl" not in fake.names()
    assert "JointCtrl" not in fake.names()


def test_stop_and_disconnect_end_a_waiting_rest(robot, fake, monkeypatch):
    monkeypatch.setattr(fake, "JointCtrl", lambda *a: fake._tx("JointCtrl", a, frames=3))
    fake.angles = [20_000] * 6
    for action, reason in ((robot.stop, "stopped by stop"), (robot.disconnect, "disconnected")):
        robot.disconnect()
        robot.connect()
        robot.enable()
        start = fake.clock.elapsed
        fake.clock.on_sleep = once(action)
        decision = robot.rest()
        assert decision.decision is DecisionType.HALT
        assert f"interrupted: {reason}" in decision.reason
        assert fake.clock.elapsed - start < 1


def test_stop_does_not_wait_for_a_long_enable(robot, fake):
    fake.enable_works = False
    robot.connect()
    waiting, release = threading.Event(), threading.Event()

    def block():
        waiting.set()
        release.wait(5)

    fake.clock.on_sleep = block
    errors = []

    def enable():
        try:
            robot.enable()
        except DriverEnableError as exc:
            errors.append(exc)

    enabler = threading.Thread(target=enable, daemon=True)
    enabler.start()
    assert waiting.wait(5)
    stopper = threading.Thread(target=robot.stop, daemon=True)
    stopper.start()
    stopper.join(2)
    stopped_in_time = not stopper.is_alive()
    release.set()
    enabler.join(5)
    assert stopped_in_time
    assert errors
    assert fake.calls[-1] == STOP_CALL


def test_disable_works_after_stop(ready, fake):
    ready.stop()
    ready.disable()
    assert fake.power == [False] * 6


def test_disable_with_unsent_frames_is_not_success(robot, fake):
    robot.connect()  # feedback already says "off"
    fake.bus.fail_from = 0
    with pytest.raises(DriverDisableError, match="0 of 1"):
        robot.disable()


def test_power_is_confirmed_only_by_feedback_newer_than_the_command(robot, fake):
    robot.connect()
    fake.power = [True] * 6
    fake.frozen_stamp = fake.clock.now  # says "on", but from before enable()
    with pytest.raises(DriverEnableError):
        robot.enable()


def test_stop_during_connect_is_remembered(robot, fake):
    fake.silent = {"joints"}

    def stop_then_wake():
        robot.stop()
        fake.silent = set()

    fake.clock.on_sleep = once(stop_then_wake)
    robot.connect()
    with pytest.raises(DriverEnableError, match="stopped"):
        robot.enable()


def test_disconnect_closes_the_port(ready, fake):
    ready.disconnect()
    assert not fake.connected


def test_can_name_is_exclusive_until_released(ready, fake):
    other = make(FakePiper(fake.clock))
    with pytest.raises(DriverConnectionError, match="already in use"):
        other.connect()
    assert ready.move(GOOD).decision is DecisionType.CONTINUE
    ready.disconnect()
    other.connect()
    assert other.is_connected


def test_failed_connect_releases_the_name(fake):
    silent = FakePiper(fake.clock)
    silent.silent = {"joints"}
    failed_robot = make(silent)  # kept alive, or the weak registry would drop it anyway
    with pytest.raises(DriverConnectionError, match="no joint feedback"):
        failed_robot.connect()
    make(fake).connect()


def test_wall_clock_step_does_not_stretch_timeouts(ready, fake, monkeypatch):
    monkeypatch.setattr(fake, "JointCtrl", lambda *a: fake._tx("JointCtrl", a, frames=3))
    fake.angles = [20_000] * 6

    def step_back():
        fake.clock.now -= 3600

    fake.clock.on_sleep = once(step_back)
    start = fake.clock.elapsed
    assert "not confirmed" in ready.rest().reason
    assert fake.clock.elapsed - start < 31


# -- round 2 review ---------------------------------------------------------------------


def with_tool(fake, pose):
    fake.pose = pose
    robot = make(fake, tool_length_mm=145.0)
    robot.connect()
    robot.enable()
    fake.calls.clear()
    return robot


def test_j6_target_near_the_base_is_refused(fake):
    robot = with_tool(fake, [200_000, 0, 150_000, 0, 85_000, 0])  # tool almost horizontal
    decision = robot.move(replace(GOOD, xyz_mm=(150, 0, 100)))
    assert decision.reason.startswith("refused: the J6 point would be at x=5.6")
    assert fake.calls == []


def test_j6_target_outside_sideways_is_refused(fake):
    robot = with_tool(fake, [300_000, 0, 150_000, -90_000, 0, 0])  # tool along +y
    decision = robot.move(replace(GOOD, xyz_mm=(300, -150, 100)))
    assert "J6 point would be at y=-295" in decision.reason
    assert fake.calls == []


def test_j6_may_be_above_the_top_and_on_the_edge(fake):
    robot = with_tool(fake, [300_000, 0, 300_000, 180_000, 0, 0])  # tool down
    for xyz in ((150, -200, 300), (450, 200, 300)):
        assert robot.move(replace(GOOD, xyz_mm=xyz)).decision is DecisionType.CONTINUE
        assert fake.calls[-1][3] == 445_000


def test_outside_start_is_judged_by_the_tip_not_j6(fake):
    robot = with_tool(fake, [200_000, 0, 100_000, 180_000, 0, 0])  # J6 inside, tip at z=-45
    decision = robot.move(replace(GOOD, speed_pct=20))
    assert "outside the workspace, where moves are limited" in decision.reason
    assert fake.calls == []


@pytest.mark.parametrize("running", ["move", "rest"])
def test_motion_commands_never_mix_across_threads(ready, fake, monkeypatch, running):
    """A second thread acts right after the first one's mode frame."""
    mode = fake.MotionCtrl_2
    results = {}

    def mode_then_others(*args):
        mode(*args)
        others = {
            "move": lambda: ready.move(replace(GOOD, speed_pct=30)),
            "gripper": lambda: ready.gripper("open"),
            "rest": ready.rest,
        }
        for name, call in others.items():
            thread = threading.Thread(target=lambda n=name, c=call: results.update({n: c()}))
            thread.start()
            thread.join(5)
            assert not thread.is_alive()

    monkeypatch.setattr(fake, "MotionCtrl_2", mode_then_others)
    decision = ready.move(replace(GOOD, speed_pct=5)) if running == "move" else ready.rest()
    assert decision.decision is DecisionType.CONTINUE
    assert fake.names() == ["MotionCtrl_2", "EndPoseCtrl" if running == "move" else "JointCtrl"]
    assert len(results) == 3
    assert all("refused: another motion" in d.reason for d in results.values())


def test_motion_is_refused_while_rest_is_waiting(ready, fake, monkeypatch):
    monkeypatch.setattr(fake, "JointCtrl", lambda *a: fake._tx("JointCtrl", a, frames=3))
    fake.angles = [20_000] * 6
    seen = []

    def act():
        seen.extend([ready.move(GOOD), ready.gripper("open"), ready.rest()])
        fake.angles = [0] * 6

    fake.clock.on_sleep = once(act)
    assert ready.rest().decision is DecisionType.CONTINUE
    assert ["another motion" in d.reason for d in seen] == [True] * 3
    assert fake.names() == ["MotionCtrl_2", "JointCtrl"]
    assert ready.move(replace(GOOD, speed_pct=5)).decision is DecisionType.CONTINUE  # released


@pytest.mark.parametrize(("motion", "target"), [("move", "EndPoseCtrl"), ("rest", "JointCtrl")])
def test_mode_sent_without_any_target_frame_latches_and_stops(
    ready, fake, monkeypatch, motion, target
):
    def nothing_sent(*args):
        fake.bus.fail_from = fake.bus.count
        fake._tx(target, args, frames=3)
        fake.bus.fail_from = None

    monkeypatch.setattr(fake, target, nothing_sent)
    decision = ready.move(GOOD) if motion == "move" else ready.rest()
    assert decision.reason.startswith(f"failed: mode frame sent, but {target}: 0 of 3")
    assert decision.reason.endswith("emergency stop sent, the arm may sink")
    assert fake.calls[-1] == STOP_CALL
    assert not ready.is_enabled


def test_stop_is_retried_until_sent(ready, fake):
    fake.bus.fail_only = 0
    assert ready.stop().decision is DecisionType.CONTINUE
    assert fake.calls == [STOP_CALL] * 2


def test_stop_retries_are_bounded(ready, fake):
    fake.bus.fail_from = 0
    start = fake.clock.elapsed
    assert "may not have reached" in ready.stop().reason
    assert fake.calls == [STOP_CALL] * 5
    assert fake.clock.elapsed - start < 0.2


def test_disconnect_during_connect_is_honoured(robot, fake):
    fake.silent = {"joints"}

    def disconnect_then_wake():
        robot.disconnect()
        fake.silent = set()

    fake.clock.on_sleep = once(disconnect_then_wake)
    with pytest.raises(DriverConnectionError, match="disconnect"):
        robot.connect()
    assert not robot.is_connected
    assert not fake.connected
    robot.connect()  # the name was released and the request is not remembered
    assert robot.is_connected


def test_positions_are_read_after_waiting_for_motor_feedback(ready, fake):
    fake.silent = {"low"}

    def arm_moves():
        fake.angles = [round(fake.clock.elapsed * 1000)] * 6

    fake.clock.on_sleep = arm_moves
    state = ready.read_state()
    assert state.joint_angles_deg[0] == pytest.approx(fake.clock.elapsed, abs=0.001)
    assert state.timestamp == fake.clock.now


def test_enable_begun_during_disable_is_refused(ready, fake):
    errors = []

    def try_enable():
        with pytest.raises(DriverEnableError, match="disabled") as caught:
            ready.enable()
        errors.append(caught)

    fake.clock.on_sleep = once(try_enable)
    ready.disable()
    assert errors
    assert "EnablePiper" not in fake.names()
    assert fake.power == [False] * 6


def test_stop_during_gripper_checks_blocks_the_gripper_frame(ready, fake, monkeypatch):
    status = fake.GetArmStatus

    def status_then_stop():
        ready.stop()
        return status()

    monkeypatch.setattr(fake, "GetArmStatus", status_then_stop)
    assert ready.gripper("close").reason.startswith("failed: stopped by stop")
    assert fake.calls == [STOP_CALL]


def test_stop_waits_for_the_sdk_call_in_progress(ready, fake, monkeypatch):
    stopper = threading.Thread(target=ready.stop, daemon=True)

    def slow_pose(*args):
        stopper.start()
        stopper.join(0.2)  # must not get in while the target is being sent
        fake._tx("EndPoseCtrl", args, frames=3)

    monkeypatch.setattr(fake, "EndPoseCtrl", slow_pose)
    ready.move(GOOD)
    stopper.join(5)
    assert fake.names() == ["MotionCtrl_2", "EndPoseCtrl", "MotionCtrl_1"]


def test_can_name_is_held_until_the_port_is_closed(ready, fake, monkeypatch):
    other = make(FakePiper(fake.clock))
    close = fake.DisconnectPort
    refusals = []

    def close_while_other_connects(*args):
        with pytest.raises(DriverConnectionError, match="already in use") as caught:
            other.connect()
        refusals.append(caught)
        close()

    monkeypatch.setattr(fake, "DisconnectPort", close_while_other_connects)
    ready.disconnect()
    assert refusals


# -- documentation --------------------------------------------------------------------


@pytest.mark.parametrize("bit", FAULT_BITS)
def test_motor_fault_refuses_motion_but_not_stop_or_disable(ready, fake, bit):
    fake.faults[1] = {bit}
    for decision in (ready.move(GOOD), ready.gripper("open"), ready.rest()):
        assert decision.decision is DecisionType.HALT
        assert decision.reason == f"refused: motor fault reported: joint 2 {bit}"
    assert fake.calls == []
    assert ready.stop().decision is DecisionType.CONTINUE
    ready.disable()
    assert fake.power == [False] * 6


@pytest.mark.parametrize(("motion", "target"), [("move", "EndPoseCtrl"), ("rest", "JointCtrl")])
def test_ctrl_c_during_a_target_latches_and_stops(ready, fake, monkeypatch, motion, target):
    def interrupted(*args):
        fake._tx(target, args, frames=1)
        raise KeyboardInterrupt

    monkeypatch.setattr(fake, target, interrupted)
    with pytest.raises(KeyboardInterrupt):
        ready.move(GOOD) if motion == "move" else ready.rest()
    assert fake.calls[-1] == STOP_CALL
    assert not ready.is_enabled
    assert "incomplete move" in ready.move(GOOD).reason


def test_motion_lock_is_released_after_an_exception(ready, fake, monkeypatch):
    def boom():
        raise RuntimeError("SDK bug")

    with monkeypatch.context() as patch:
        patch.setattr(fake, "GetArmStatus", boom)
        with pytest.raises(RuntimeError):
            ready.move(GOOD)
    assert ready.move(GOOD).decision is DecisionType.CONTINUE


def test_move_does_not_survive_a_reconnect(ready, fake, monkeypatch):
    """Another thread disconnects, reconnects and re-enables before the target is sent."""
    original = fake.MotionCtrl_2

    def mode_then_reconnect(*args):
        original(*args)
        fake.clock.sleep(0.01)  # so that the reconnect sees new feedback

    def reconnect():
        ready.disconnect()
        fake.clock.on_sleep = None
        ready.connect()
        ready.enable()

    real_stamp = fake.GetArmJointMsgs

    def advancing():
        fake.clock.now += 0.001  # feedback keeps arriving
        return real_stamp()

    monkeypatch.setattr(fake, "GetArmJointMsgs", advancing)
    monkeypatch.setattr(fake, "MotionCtrl_2", mode_then_reconnect)
    fake.clock.on_sleep = once(reconnect)
    decision = ready.move(GOOD)
    assert decision.decision is DecisionType.HALT, decision.reason
    assert ready.is_enabled  # the new session is unaffected
    assert "EndPoseCtrl" not in fake.names()


def test_every_unverified_tag_is_in_decisions():
    pattern = re.compile(r"UNVERIFIED\[(P\d+)\]")
    code = set()
    for path in (ROOT / "blindspot" / "drivers").glob("*.py"):
        code |= set(pattern.findall(path.read_text(encoding="utf-8")))
    decisions = set(pattern.findall((ROOT / "DECISIONS.md").read_text(encoding="utf-8")))
    assert len(code) >= 18
    assert code == decisions


def test_docstring_warns_about_dropping():
    assert "DROP" in PiperBackend.disable.__doc__
    assert "SINK" in PiperBackend.stop.__doc__
