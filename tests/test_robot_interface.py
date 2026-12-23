from typing import Literal

import pytest

from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.core.robot import Robot


def test_robot_cannot_be_instantiated_directly():
    with pytest.raises(TypeError):
        Robot()  # type: ignore[abstract]


class _MinimalRobot(Robot):
    """Minimal concrete Robot used only to exercise the interface contract."""

    def read_state(self) -> RobotState:
        return RobotState(
            joint_angles_deg=(0.0,),
            joint_current_a=(0.0,),
            joint_temp_c=(0.0,),
            angles_valid=(True,),
            current_valid=(True,),
            temp_valid=(True,),
            timestamp=0.0,
        )

    def move(self, command: Command) -> Decision:
        return Decision(decision=DecisionType.CONTINUE, reason=f"moved to {command.target}")

    def gripper(self, action: Literal["open", "close"]) -> Decision:
        return Decision(decision=DecisionType.CONTINUE, reason=f"gripper {action}")


def test_minimal_concrete_robot_can_be_instantiated_and_called():
    robot = _MinimalRobot()

    state = robot.read_state()
    assert isinstance(state, RobotState)

    cmd = Command(
        type="move",
        target="home",
        xyz_mm=(0.0, 0.0, 0.0),
        speed_pct=10.0,
        source="agent",
        timestamp=0.0,
    )
    decision = robot.move(cmd)
    assert decision.decision is DecisionType.CONTINUE

    grip_decision = robot.gripper("open")
    assert grip_decision.decision is DecisionType.CONTINUE
    assert "open" in grip_decision.reason
