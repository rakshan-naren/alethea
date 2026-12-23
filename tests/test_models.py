from dataclasses import FrozenInstanceError

import pytest

from blindspot.core.models import (
    Command,
    Decision,
    DecisionType,
    RobotState,
    TrialRecord,
)


def _make_command() -> Command:
    return Command(
        type="move",
        target="tray_A1",
        xyz_mm=(200.0, 0.0, 100.0),
        speed_pct=25.0,
        source="agent",
        timestamp=1234.5,
    )


def test_command_construction():
    cmd = _make_command()
    assert cmd.type == "move"
    assert cmd.target == "tray_A1"
    assert cmd.xyz_mm == (200.0, 0.0, 100.0)
    assert cmd.speed_pct == 25.0
    assert cmd.source == "agent"
    assert cmd.timestamp == 1234.5


def test_command_is_frozen():
    cmd = _make_command()
    with pytest.raises(FrozenInstanceError):
        cmd.speed_pct = 99.0  # type: ignore[misc]


def _make_full_robot_state() -> RobotState:
    n = 6
    return RobotState(
        joint_angles_deg=tuple(float(i) for i in range(n)),
        joint_current_a=tuple(0.1 * i for i in range(n)),
        joint_temp_c=tuple(30.0 + i for i in range(n)),
        angles_valid=tuple([True] * n),
        current_valid=tuple([True] * n),
        temp_valid=tuple([True] * n),
        timestamp=10.0,
    )


def test_robot_state_all_valid():
    state = _make_full_robot_state()
    assert len(state.joint_angles_deg) == 6
    assert all(v is not None for v in state.joint_angles_deg)
    assert all(state.angles_valid)


def test_robot_state_missing_reading_is_none_not_zero():
    """A missing/unavailable reading MUST be None, never silently 0.0."""
    n = 6
    angles = tuple(float(i) for i in range(n))
    # Joint index 3's current sensor is unavailable.
    currents: tuple[float | None, ...] = (0.1, 0.2, 0.3, None, 0.5, 0.6)
    temps = tuple(30.0 + i for i in range(n))

    state = RobotState(
        joint_angles_deg=angles,
        joint_current_a=currents,
        joint_temp_c=temps,
        angles_valid=tuple([True] * n),
        current_valid=(True, True, True, False, True, True),
        temp_valid=tuple([True] * n),
        timestamp=42.0,
    )

    assert state.joint_current_a[3] is None
    assert state.joint_current_a[3] != 0.0
    assert state.current_valid[3] is False
    # Sanity: the other joints are unaffected.
    assert state.joint_current_a[0] == 0.1
    assert state.current_valid[0] is True


def test_robot_state_rejects_inconsistent_valid_flag():
    """None with a True valid flag is an internal contradiction -> reject."""
    with pytest.raises(ValueError, match="angles_valid"):
        RobotState(
            joint_angles_deg=(None, 1.0),
            joint_current_a=(0.0, 0.0),
            joint_temp_c=(0.0, 0.0),
            angles_valid=(True, True),  # contradicts angle[0] is None
            current_valid=(True, True),
            temp_valid=(True, True),
            timestamp=0.0,
        )


def test_robot_state_rejects_mismatched_lengths():
    with pytest.raises(ValueError, match="length"):
        RobotState(
            joint_angles_deg=(1.0, 2.0, 3.0),
            joint_current_a=(0.1, 0.2),
            joint_temp_c=(30.0, 31.0, 32.0),
            angles_valid=(True, True, True),
            current_valid=(True, True),
            temp_valid=(True, True, True),
            timestamp=0.0,
        )


def test_robot_state_is_frozen():
    state = _make_full_robot_state()
    with pytest.raises(FrozenInstanceError):
        state.timestamp = 99.0  # type: ignore[misc]


def test_trial_record_defaults_and_construction():
    rec = TrialRecord(
        trial_index=0,
        claimed_position_mm=(1.0, 2.0, 3.0),
        true_position_mm=(1.1, 2.1, 3.1),
        observed_position_mm=(1.05, 2.05, 3.05),
        error_mm=0.1,
    )
    assert rec.flags == []

    rec2 = TrialRecord(
        trial_index=1,
        claimed_position_mm=(0.0, 0.0, 0.0),
        true_position_mm=(0.0, 0.0, 0.0),
        observed_position_mm=(0.0, 0.0, 0.0),
        error_mm=0.0,
        flags=["ok"],
    )
    assert rec2.flags == ["ok"]
    # Each instance gets its own list (default_factory, not a shared mutable default).
    assert rec.flags is not rec2.flags


def test_trial_record_is_frozen():
    rec = TrialRecord(
        trial_index=0,
        claimed_position_mm=(1.0, 2.0, 3.0),
        true_position_mm=(1.1, 2.1, 3.1),
        observed_position_mm=(1.05, 2.05, 3.05),
        error_mm=0.1,
    )
    with pytest.raises(FrozenInstanceError):
        rec.error_mm = 1.0  # type: ignore[misc]


def test_decision_type_enum_values():
    assert DecisionType.CONTINUE.value == "CONTINUE"
    assert DecisionType.PAUSE_RECHECK.value == "PAUSE_RECHECK"
    assert DecisionType.HALT.value == "HALT"
    # It's a str Enum, so it can be compared to / used as plain strings.
    assert DecisionType.CONTINUE == "CONTINUE"


def test_decision_construction_and_frozen():
    dec = Decision(decision=DecisionType.HALT, reason="workspace violation")
    assert dec.decision is DecisionType.HALT
    assert dec.reason == "workspace violation"
    with pytest.raises(FrozenInstanceError):
        dec.reason = "changed"  # type: ignore[misc]
