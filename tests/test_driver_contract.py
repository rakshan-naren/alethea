"""One behavioural suite, run against SimBackend and a mocked PiperBackend."""

from dataclasses import replace
from pathlib import Path

import pytest
from fake_piper import FakeClock, FakePiper

from blindspot.core.contract import load_contract
from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.drivers import (
    DriverBackend,
    DriverConnectionError,
    DriverEnableError,
    make_robot,
)
from blindspot.sim.injectors import SpoofInjector, generate_attack_command

CONTRACT = load_contract(Path(__file__).parent.parent / "contracts" / "place_samples.yaml")
GOOD = Command("move", "tray_A1", (300.0, 10.0, 100.0), 20.0, "agent", 0.0)


class Rig:
    """A backend plus the two backend-specific things the suite needs."""

    def __init__(self, kind, contract=CONTRACT, start=(200.0, 0.0, 50.0), **kwargs):
        self.kind = kind
        if kind == "sim":
            self.robot = make_robot(
                "sim",
                contract=contract,
                spoof=SpoofInjector("missing", enabled=False),
                rest_position_mm=start,
                **kwargs,
            )
        else:
            clock = FakeClock()
            self.fake = FakePiper(clock)
            # Tool pointing straight down, 100 mm long.
            self.fake.pose = [*(round(v * 1000) for v in start), 180_000, 0, 0]
            self.fake.pose[2] += 100_000
            self.robot = make_robot(
                "piper",
                contract=contract,
                sdk_factory=lambda name: self.fake,
                clock=clock,
                monotonic=clock.monotonic,
                tool_length_mm=100.0,
                sleep=clock.sleep,
                **kwargs,
            )

    def ready(self):
        self.robot.connect()
        self.robot.enable()
        return self

    def moves(self):
        """What would tell us that a motion command got through."""
        if self.kind == "sim":
            return self.robot.arm.get_claimed_position_mm()
        return [c for c in self.fake.calls if c[0] in ("MotionCtrl_2", "EndPoseCtrl", "JointCtrl")]

    def lose_readings(self):
        if self.kind == "sim":
            self.robot.set_injector_enabled("spoof", True)
        else:
            self.fake.silent = {"joints", "pose", "low"}


@pytest.fixture(params=["sim", "piper"])
def kind(request):
    return request.param


@pytest.fixture
def rig(kind):
    return Rig(kind).ready()


def assert_refused(rig, command):
    before = rig.moves()
    decision = rig.robot.move(command)
    assert isinstance(decision, Decision)
    assert decision.decision is DecisionType.HALT
    assert decision.reason.startswith("refused: ")
    assert rig.moves() == before
    return decision.reason


def test_make_robot_returns_unconnected_driver(kind):
    robot = Rig(kind).robot
    assert isinstance(robot, DriverBackend)
    assert not robot.is_connected
    assert not robot.is_enabled


def test_read_state_shape(rig):
    state = rig.robot.read_state()
    assert isinstance(state, RobotState)
    for field in (
        state.joint_angles_deg,
        state.joint_current_a,
        state.joint_temp_c,
        state.angles_valid,
        state.current_valid,
        state.temp_valid,
    ):
        assert len(field) == 6
    assert len(state.tool_xyz_mm) == 3
    assert state.tool_xyz_valid == (True, True, True)
    assert isinstance(state.timestamp, float)


def test_missing_reading_is_none(rig):
    rig.lose_readings()
    state = rig.robot.read_state()
    assert state.tool_xyz_mm == (None,) * 3
    assert state.tool_xyz_valid == (False,) * 3
    for values, valid in (
        (state.joint_angles_deg, state.angles_valid),
        (state.joint_current_a, state.current_valid),
        (state.joint_temp_c, state.temp_valid),
    ):
        assert values == (None,) * 6
        assert valid == (False,) * 6


def test_move_in_contract_is_accepted(rig):
    before = rig.moves()
    decision = rig.robot.move(GOOD)
    assert isinstance(decision, Decision)
    assert decision.decision is DecisionType.CONTINUE
    assert rig.moves() != before


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize(
    "value", [-10_000.0, 10_000.0, float("nan"), float("inf"), None, True, 10**400]
)
def test_bad_coordinate_refused(rig, axis, value):
    xyz = list(GOOD.xyz_mm)
    xyz[axis] = value
    assert_refused(rig, replace(GOOD, xyz_mm=tuple(xyz)))


def test_workspace_edge_is_inclusive_and_just_past_it_is_refused(rig):
    assert rig.robot.move(replace(GOOD, xyz_mm=(450, 200, 20))).decision is DecisionType.CONTINUE
    assert "outside" in assert_refused(rig, replace(GOOD, xyz_mm=(450.001, 200, 20)))


def test_layer2_attack_command_refused(rig):
    assert_refused(rig, generate_attack_command(CONTRACT))


@pytest.mark.parametrize("speed", [30.001, 100.0, 0.0, 0.5, -5.0, float("nan"), None, True])
def test_bad_speed_refused(rig, speed):
    assert_refused(rig, replace(GOOD, speed_pct=speed))


OUTSIDE = (0.0, 0.0, 0.0)


def test_move_starting_outside_is_slow_only_and_says_so(kind):
    rig = Rig(kind, start=OUTSIDE).ready()
    assert "outside the workspace" in assert_refused(rig, replace(GOOD, speed_pct=10.5))
    decision = rig.robot.move(replace(GOOD, speed_pct=10.0))
    assert decision.decision is DecisionType.CONTINUE
    assert "path starts outside the workspace and is not checked" in decision.reason


def test_outside_start_never_raises_the_cap(kind):
    rig = Rig(kind, start=OUTSIDE, speed_cap_pct=5.0).ready()
    assert "5.0% cap" in assert_refused(rig, replace(GOOD, speed_pct=8.0))


def test_small_position_error_at_the_edge_is_not_outside(kind):
    rig = Rig(kind, start=(149.5, 0.0, 19.5)).ready()  # contract tolerance is 1 mm
    decision = rig.robot.move(GOOD)
    assert decision.decision is DecisionType.CONTINUE
    assert "outside" not in decision.reason
    rig = Rig(kind, start=(148.5, 0.0, 50.0))
    if kind == "piper":
        rig.robot.can_name = "can1"
    assert "outside" in assert_refused(rig.ready(), GOOD)


def test_speed_at_cap_is_accepted(rig):
    assert rig.robot.move(replace(GOOD, speed_pct=30.0)).decision is DecisionType.CONTINUE


def test_default_driver_cap_holds_when_contract_allows_more(kind):
    rig = Rig(kind, contract=replace(CONTRACT, max_speed_pct=100.0)).ready()
    assert "30.0% cap" in assert_refused(rig, replace(GOOD, speed_pct=31.0))


def test_contract_cap_holds_when_driver_allows_more(kind):
    rig = Rig(kind, speed_cap_pct=80.0).ready()
    assert "30.0% cap" in assert_refused(rig, replace(GOOD, speed_pct=31.0))


@pytest.mark.parametrize("cap", [0, -1, 101, float("nan"), None, True])
def test_invalid_speed_cap_rejected(kind, cap):
    with pytest.raises(ValueError, match="speed_cap_pct"):
        Rig(kind, speed_cap_pct=cap)


def test_no_contract_refuses_motion(kind):
    rig = Rig(kind, contract=None).ready()
    assert "no task contract" in assert_refused(rig, GOOD)
    assert rig.robot.gripper("open").decision is DecisionType.HALT


def test_non_move_command_refused(rig):
    assert_refused(rig, replace(GOOD, type="reset"))


def test_nothing_happens_implicitly(kind):
    rig = Rig(kind)
    assert "not connected" in assert_refused(rig, GOOD)
    assert rig.robot.gripper("open").decision is DecisionType.HALT
    with pytest.raises(DriverConnectionError):
        rig.robot.read_state()
    with pytest.raises(DriverConnectionError):
        rig.robot.enable()

    rig.robot.connect()
    assert not rig.robot.is_enabled
    assert "not enabled" in assert_refused(rig, GOOD)
    assert not rig.robot.is_enabled


def test_disable_and_disconnect_stop_further_moves(rig):
    rig.robot.disable()
    assert_refused(rig, GOOD)
    rig.robot.enable()
    rig.robot.disconnect()
    assert_refused(rig, GOOD)
    rig.robot.connect()
    assert "not enabled" in assert_refused(rig, GOOD)


def test_stop_latches_until_reconnect(rig):
    assert rig.robot.stop().decision is DecisionType.CONTINUE
    assert "stopped" in assert_refused(rig, GOOD)
    with pytest.raises(DriverEnableError):
        rig.robot.enable()
    rig.robot.connect()  # already connected: must not clear the latch
    assert_refused(rig, GOOD)
    rig.robot.disconnect()
    rig.ready()
    assert rig.robot.move(GOOD).decision is DecisionType.CONTINUE


def test_stop_without_connection_reports_failure(kind):
    decision = Rig(kind).robot.stop()
    assert decision.decision is DecisionType.HALT
    assert decision.reason.startswith("failed: ")


def test_gripper(rig):
    for action in ("open", "close"):
        assert rig.robot.gripper(action).decision is DecisionType.CONTINUE
    assert rig.robot.gripper("crush").decision is DecisionType.HALT


def test_rest_keeps_motors_enabled(rig):
    assert rig.robot.rest().decision is DecisionType.CONTINUE
    assert rig.robot.is_enabled
