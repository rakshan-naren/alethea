from pathlib import Path

import pytest

from blindspot.core.config import set_seed
from blindspot.core.contract import load_contract
from blindspot.core.models import Command, RobotState
from blindspot.drivers import SimBackend
from blindspot.sim.injectors import DriftInjector, SpoofInjector, WitnessNoiseInjector

CONTRACT = load_contract(Path(__file__).parent.parent / "contracts" / "place_samples.yaml")
GOOD = Command("move", "tray_A1", (300.0, 10.0, 100.0), 20.0, "agent", 0.0)


def ready(**kwargs):
    robot = SimBackend(CONTRACT, rest_position_mm=(200.0, 0.0, 50.0), **kwargs)
    robot.connect()
    robot.enable()
    robot.move(GOOD)
    return robot


def test_driver_state_hides_drift_but_witness_sees_it():
    robot = ready(drift=DriftInjector(rho_mm=1.0))
    for _ in range(5):
        robot.step()
    assert robot.read_state().tool_xyz_mm == GOOD.xyz_mm
    assert robot.arm.get_true_position_mm()[0] == pytest.approx(305.0)
    assert robot.arm.get_observed_position_mm()[0] == pytest.approx(305.0)


def test_read_state_draws_no_witness_noise():
    set_seed(1)
    robot = ready(witness_noise=WitnessNoiseInjector(sigma_mm=1.0))
    first = robot.arm.get_observed_position_mm()
    set_seed(1)
    robot = ready(witness_noise=WitnessNoiseInjector(sigma_mm=1.0))
    robot.read_state()
    assert robot.arm.get_observed_position_mm() == first


def test_switching_drift_off_keeps_accumulated_offset():
    robot = ready(drift=DriftInjector(rho_mm=1.0))
    robot.step()
    robot.set_injector_enabled("drift", False)
    robot.step()
    robot.move(GOOD)
    assert robot.arm.get_true_position_mm()[0] == pytest.approx(301.0)


def test_spoof_can_be_switched_at_runtime():
    robot = ready(spoof=SpoofInjector("missing", enabled=False))
    assert robot.read_state().tool_xyz_mm == GOOD.xyz_mm
    assert robot.consume_last_flag() is None
    robot.set_injector_enabled("spoof", True)
    assert robot.read_state().tool_xyz_mm == (None,) * 3
    assert robot.consume_last_flag() == "missing_reading"
    assert robot.consume_last_flag() is None


def test_stale_spoof_hides_a_move_and_keeps_its_old_timestamp():
    robot = ready(spoof=SpoofInjector("stale"))
    before = robot.read_state()
    robot.step()
    robot.move(Command("move", "tray_A2", (200.0, 0.0, 50.0), 20.0, "agent", 0.0))
    assert robot.read_state() == before


def test_switching_unconfigured_or_unknown_injector_raises():
    robot = SimBackend(CONTRACT)
    with pytest.raises(ValueError, match="no drift injector"):
        robot.set_injector_enabled("drift", True)
    with pytest.raises(ValueError, match="unknown injector"):
        robot.set_injector_enabled("gravity", True)


def test_timestamp_follows_simulated_clock():
    robot = ready()
    assert robot.read_state().timestamp == 0.0
    robot.step()
    assert robot.read_state().timestamp == 1.0


def test_robot_state_rejects_bad_tool_position():
    six = {
        "joint_angles_deg": (None,),
        "joint_current_a": (None,),
        "joint_temp_c": (None,),
        "angles_valid": (False,),
        "current_valid": (False,),
        "temp_valid": (False,),
        "timestamp": 0.0,
    }
    assert RobotState(**six).tool_xyz_mm == (None, None, None)
    with pytest.raises(ValueError, match="tool_xyz"):
        RobotState(**six, tool_xyz_mm=(1.0, 2.0))
    with pytest.raises(ValueError, match="tool_xyz"):
        RobotState(**six, tool_xyz_valid=(True, True, True))
