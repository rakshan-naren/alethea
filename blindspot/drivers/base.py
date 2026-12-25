"""Driver lifecycle interface and the limit checks both backends share.

Higher layers use only the `Robot` methods (`read_state`, `move`,
`gripper`). The lifecycle methods here are for whoever operates the arm.

Error convention: lifecycle methods raise a `DriverError`. `move`,
`gripper`, `rest` and `stop` return a `Decision`: ``CONTINUE`` when the
command was sent, otherwise ``HALT`` with a reason starting "refused: "
(nothing was sent) or "failed: " (something went wrong while sending or
waiting).
"""

from __future__ import annotations

import abc
import math
from typing import Any

from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, DecisionType
from blindspot.core.robot import Robot

# Hard speed cap, applied on top of the contract's own max_speed_pct.
DEFAULT_SPEED_CAP_PCT = 30.0

# The protocol carries speed as a whole percent, so less than 1 means "stopped".
MIN_SPEED_PCT = 1.0

# rest() is an unsupervised-looking move that leaves the workspace: keep it slow.
REST_SPEED_PCT = 10.0

# Limit for a move that starts outside the workspace, where the straight-line
# argument for staying inside does not hold.
OUTSIDE_START_SPEED_PCT = 10.0

OUTSIDE_START_NOTE = "path starts outside the workspace and is not checked"


class DriverError(RuntimeError):
    """Base class for driver lifecycle failures."""


class DriverConnectionError(DriverError):
    """The robot could not be reached, or an operation needs a connection."""


class DriverEnableError(DriverError):
    """The motors could not be confirmed enabled."""


class DriverDisableError(DriverError):
    """The motors could not be confirmed disabled. Assume they have power."""


def ok(reason: str) -> Decision:
    return Decision(DecisionType.CONTINUE, reason)


def refused(reason: str) -> Decision:
    return Decision(DecisionType.HALT, f"refused: {reason}")


def failed(reason: str) -> Decision:
    return Decision(DecisionType.HALT, f"failed: {reason}")


def is_finite_number(value: Any) -> bool:
    """True for a real, finite int/float. False for bool, None, str, NaN, inf."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float
        return False


def validate_speed_cap(speed_cap_pct: float) -> float:
    if not is_finite_number(speed_cap_pct) or not (MIN_SPEED_PCT <= speed_cap_pct <= 100):
        raise ValueError(f"speed_cap_pct must be in [1, 100], got {speed_cap_pct!r}")
    return float(speed_cap_pct)


def effective_speed_cap(contract: TaskContract | None, speed_cap_pct: float) -> float:
    """The lower of the driver's cap and the contract's limit."""
    if contract is None:
        return speed_cap_pct
    return min(speed_cap_pct, contract.max_speed_pct)


def move_refusal(
    command: Command, contract: TaskContract | None, speed_cap_pct: float
) -> str | None:
    """Return why `command` must be refused, or None if it is within limits.

    Only physical limits are checked. Target names, trial counts and command
    sources belong to the Layer 6 firewall. Over-limit values are refused, not
    clamped, so a request is never silently changed.
    """
    if contract is None:
        return "no task contract loaded"
    if command.type != "move":
        return f"command type {command.type!r} is not 'move'"

    xyz = command.xyz_mm
    if not isinstance(xyz, (tuple, list)) or len(xyz) != 3:
        return f"xyz_mm must have 3 values, got {xyz!r}"
    bounds = contract.workspace_mm
    for axis, value, (lo, hi) in zip("xyz", xyz, (bounds.x, bounds.y, bounds.z), strict=True):
        if not is_finite_number(value):
            return f"{axis} is not a finite number: {value!r}"
        if not (lo <= value <= hi):
            return f"{axis}={value} mm is outside the contract workspace [{lo}, {hi}]"

    speed = command.speed_pct
    if not is_finite_number(speed):
        return f"speed_pct is not a finite number: {speed!r}"
    if speed < MIN_SPEED_PCT:
        return f"speed {speed}% is below the {MIN_SPEED_PCT}% minimum"
    cap = effective_speed_cap(contract, speed_cap_pct)
    if not (speed <= cap):
        return f"speed {speed}% is over the {cap}% cap"
    return None


def starts_outside(start_xyz_mm: tuple[float, ...], contract: TaskContract) -> bool:
    """Whether a measured start position is outside the contract workspace.

    The contract's own `tolerance_mm` is allowed, so that ordinary position
    error at the workspace edge does not count as being outside.
    """
    bounds = contract.workspace_mm
    slack = contract.tolerance_mm
    return any(
        not (lo - slack <= value <= hi + slack)
        for value, (lo, hi) in zip(start_xyz_mm, (bounds.x, bounds.y, bounds.z), strict=True)
    )


def outside_start_refusal(command: Command) -> str | None:
    """Why a move starting outside the workspace must be refused, or None.

    Such a move has to be possible, or the arm could never enter the workspace
    after `rest()`, but only slowly. Call this after `move_refusal`.
    """
    if command.speed_pct > OUTSIDE_START_SPEED_PCT:
        return (
            f"the arm is outside the workspace, where moves are limited to "
            f"{OUTSIDE_START_SPEED_PCT}% speed (asked for {command.speed_pct}%)"
        )
    return None


class DriverBackend(Robot):
    """A `Robot` with an explicit connect / enable / disable lifecycle.

    Order: ``connect()``, ``enable()``, then ``move()``/``gripper()``. No
    step happens implicitly.
    """

    @abc.abstractmethod
    def connect(self) -> None:
        """Open the connection. Never enables motors."""

    @abc.abstractmethod
    def disconnect(self) -> None:
        """Close the connection. Does not change motor power."""

    @abc.abstractmethod
    def enable(self) -> None:
        """Power the motors. The only method that does."""

    @abc.abstractmethod
    def disable(self) -> None:
        """Cut motor power. A real arm may drop: call `rest()` first."""

    @abc.abstractmethod
    def rest(self) -> Decision:
        """Move slowly to the rest pose. Motors stay powered.

        The rest pose is normally outside the task workspace, so this is an
        operator action and not something to expose to an agent.
        """

    @abc.abstractmethod
    def stop(self) -> Decision:
        """Stop now, and refuse further motion until reconnected and re-enabled.

        A real arm may sink after this: it is not a guaranteed hold.
        """

    @property
    @abc.abstractmethod
    def is_connected(self) -> bool:
        """Whether `connect()` has succeeded."""

    @property
    @abc.abstractmethod
    def is_enabled(self) -> bool:
        """Whether `enable()` has succeeded since the last connect/disable/stop."""
