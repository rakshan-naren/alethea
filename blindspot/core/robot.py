"""Abstract robot driver interface.

This module defines the *contract* that any concrete robot driver must
satisfy -- it contains no implementation. Layer 3 will provide the real
driver implementation for the target hardware (AgileX PiPER X); a Layer 2
simulated arm will provide another concrete implementation for testing.
Neither is in scope here.
"""

from __future__ import annotations

import abc
from typing import Literal

from blindspot.core.models import Command, Decision, RobotState


class Robot(abc.ABC):
    """Abstract interface that every concrete robot driver must implement."""

    @abc.abstractmethod
    def read_state(self) -> RobotState:
        """Return the current robot state snapshot."""
        raise NotImplementedError

    @abc.abstractmethod
    def move(self, command: Command) -> Decision:
        """Execute (or reject) a move command, returning the decision taken."""
        raise NotImplementedError

    @abc.abstractmethod
    def gripper(self, action: Literal["open", "close"]) -> Decision:
        """Open or close the gripper, returning the decision taken."""
        raise NotImplementedError
