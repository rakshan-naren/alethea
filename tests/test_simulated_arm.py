import pytest

from blindspot.core.config import set_seed
from blindspot.core.models import Command
from blindspot.sim.injectors import DriftInjector, SpoofInjector, WitnessNoiseInjector
from blindspot.sim.simulated_arm import SimulatedArm


def _move_cmd(target: str, xyz: tuple[float, float, float]) -> Command:
    return Command(
        type="move",
        target=target,
        xyz_mm=xyz,
        speed_pct=20.0,
        source="agent",
        timestamp=0.0,
    )


def test_claimed_position_stays_exact_under_drift_only():
    arm = SimulatedArm(drift=DriftInjector(rho_mm=0.5))
    arm.move(_move_cmd("tray_A1", (200.0, 0.0, 100.0)))
    assert arm.get_claimed_position_mm() == (200.0, 0.0, 100.0)

    for _ in range(10):
        arm.step()
        # The claim never changes just because the arm's true position drifts.
        assert arm.get_claimed_position_mm() == (200.0, 0.0, 100.0)


def test_true_position_diverges_under_drift():
    arm = SimulatedArm(drift=DriftInjector(rho_mm=0.5, axis=0))
    arm.move(_move_cmd("tray_A1", (200.0, 0.0, 100.0)))
    assert arm.get_true_position_mm() == pytest.approx((200.0, 0.0, 100.0))

    arm.step()
    assert arm.get_true_position_mm() == pytest.approx((200.5, 0.0, 100.0))
    arm.step()
    assert arm.get_true_position_mm() == pytest.approx((201.0, 0.0, 100.0))

    # Claimed stays put the whole time.
    assert arm.get_claimed_position_mm() == (200.0, 0.0, 100.0)


def test_move_carries_forward_accumulated_drift_offset():
    arm = SimulatedArm(drift=DriftInjector(rho_mm=1.0, axis=0))
    arm.move(_move_cmd("tray_A1", (100.0, 0.0, 0.0)))
    arm.step()
    arm.step()
    arm.step()
    # Offset has accumulated to 3.0mm on x by now.
    assert arm.drift.offset_mm == pytest.approx((3.0, 0.0, 0.0))

    # A fresh move() re-centers claimed on the new target, but true position
    # carries the already-accumulated offset forward.
    arm.move(_move_cmd("tray_A2", (300.0, 10.0, 5.0)))
    assert arm.get_claimed_position_mm() == (300.0, 10.0, 5.0)
    assert arm.get_true_position_mm() == pytest.approx((303.0, 10.0, 5.0))


def test_observed_position_reflects_witness_noise():
    set_seed(42)
    arm = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=2.0))
    arm.move(_move_cmd("home", (0.0, 0.0, 0.0)))

    observed_readings = [arm.get_observed_position_mm() for _ in range(50)]
    # With sigma_mm=2.0 and no drift, true position is always (0,0,0); the
    # observed readings should vary around it, not be exactly equal.
    assert len({r for r in observed_readings}) > 1
    for r in observed_readings:
        assert r != (0.0, 0.0, 0.0)


def test_observed_position_without_noise_equals_true():
    arm = SimulatedArm()
    arm.move(_move_cmd("home", (5.0, 6.0, 7.0)))
    assert arm.get_observed_position_mm() == arm.get_true_position_mm() == (5.0, 6.0, 7.0)


def test_witness_noise_never_applied_to_claimed():
    set_seed(1)
    arm = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=10.0))
    arm.move(_move_cmd("home", (1.0, 2.0, 3.0)))
    for _ in range(20):
        arm.get_observed_position_mm()
        assert arm.get_claimed_position_mm() == (1.0, 2.0, 3.0)


def test_read_state_respects_none_not_zero_rule_when_missing_spoof_active():
    arm = SimulatedArm(spoof=SpoofInjector(mode="missing"))
    arm.move(_move_cmd("home", (1.0, 2.0, 3.0)))

    state = arm.read_state()

    assert state.joint_angles_deg == (None, None, None)
    assert state.joint_current_a == (None, None, None)
    assert state.joint_temp_c == (None, None, None)
    assert state.angles_valid == (False, False, False)
    assert state.current_valid == (False, False, False)
    assert state.temp_valid == (False, False, False)
    assert arm.consume_last_flag() == "missing_reading"


def test_read_state_without_spoof_is_fully_valid():
    arm = SimulatedArm()
    arm.move(_move_cmd("home", (1.0, 2.0, 3.0)))
    state = arm.read_state()

    assert all(v is not None for v in state.joint_angles_deg)
    assert all(state.angles_valid)
    assert arm.consume_last_flag() is None


def test_gripper_returns_continue_decision():
    arm = SimulatedArm()
    decision = arm.gripper("open")
    assert decision.reason == "gripper open"
