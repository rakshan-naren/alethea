"""Do the robot's own readings make sense together? Checked without the camera.

Every check answers ok, suspicious or skipped, with a reason. It uses only readings that
are present and that the driver flags as valid. A check that had nothing to look at is
skipped, never ok.

Limits about the real arm are UNVERIFIED and tagged; see DECISIONS.md, "Layer 7". The
simulator reports no joint readings, so there the joint checks are always skipped.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, fields
from enum import Enum

from blindspot.core.models import RobotState
from blindspot.drivers.base import is_finite_number

Point = tuple[float, float, float]


class CheckStatus(str, Enum):
    OK = "ok"
    SUSPICIOUS = "suspicious"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    reason: str


@dataclass(frozen=True)
class PhysicsLimits:
    unchanged_mm: float = 0.01  # a reported position that moved less than this did not change
    # UNVERIFIED[C7]: fastest joint. The SDK documents 3 rad/s (171.9 deg/s) as the highest
    # setting of every joint; a fifth is added because readings are not taken at exact times.
    # Judged between neighbouring readings, 0.05 s apart with the default `Settling`.
    max_joint_deg_per_s: float = 206.0
    # UNVERIFIED[C8]: a joint that turned this far draws at least this current.
    moved_deg: float = 2.0
    min_moving_current_a: float = 0.02
    # UNVERIFIED[C9]: how fast a motor's temperature can change.
    temp_jump_c: float = 5.0
    temp_rate_c_per_s: float = 0.5
    # Joints (0 to 5) known to have no usable current reading, besides those the driver flags.
    no_current_joints: frozenset[int] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name != "no_current_joints" and not (is_finite_number(value) and value > 0):
                raise ValueError(f"{item.name} must be a finite number above 0, got {value!r}")


def claimed_position(state: RobotState) -> Point | None:
    """The tool position the robot reports, or None if any part of it is missing."""
    values, valid = state.tool_xyz_mm, state.tool_xyz_valid
    if not all(valid) or not all(is_finite_number(value) for value in values):
        return None
    return (float(values[0]), float(values[1]), float(values[2]))


def _usable(values: Sequence[float | None], valid: Sequence[bool], joint: int) -> float | None:
    if joint >= len(values) or not valid[joint] or not is_finite_number(values[joint]):
        return None
    return float(values[joint])


def _skip(name: str, reason: str) -> CheckResult:
    return CheckResult(name, CheckStatus.SKIPPED, reason)


def _judge(name: str, bad: bool, reason: str) -> CheckResult:
    return CheckResult(name, CheckStatus.SUSPICIOUS if bad else CheckStatus.OK, reason)


def _per_joint(
    name: str, n_joints: int, look: Callable[[int], tuple[bool, str] | None]
) -> CheckResult:
    """Combine joints: suspicious if any is, ok if at least one could be checked."""
    looked = {joint: look(joint) for joint in range(n_joints)}
    used = {joint: result for joint, result in looked.items() if result is not None}
    left_out = [f"J{joint + 1}" for joint in looked if joint not in used]
    if not used:
        return _skip(name, "no joint has the readings for it")
    bad = [f"J{joint + 1} {text}" for joint, (is_bad, text) in used.items() if is_bad]
    reason = "; ".join(bad) if bad else f"{len(used)} joints checked"
    if left_out:
        reason += f" (not checked: {', '.join(left_out)})"
    return _judge(name, bool(bad), reason)


def check_physics(
    readings: Sequence[RobotState],
    previous: RobotState | None,
    commanded_mm: Point,
    tolerance_mm: float,
    limits: PhysicsLimits | None = None,
    carried_out: bool = True,
) -> list[CheckResult]:
    """Check one move.

    `readings` are the states read after it was sent, oldest first; the last one is the
    robot's answer. `previous` is the last reading of the trial before. Joint speed is
    worked out between neighbouring readings, everything else against `previous`: over a
    whole trial, seconds long, even an impossible jump would look slow. `carried_out` is
    False if the driver reported a failure, so that not having moved is no contradiction.
    """
    if not readings:
        raise ValueError("at least one reading is needed")
    limits = limits if limits is not None else PhysicsLimits()
    now = readings[-1]
    joints = len(now.joint_angles_deg)
    here = claimed_position(now)
    before = None if previous is None else claimed_position(previous)
    results = []

    # -- time ---------------------------------------------------------------------------
    elapsed: float | None = None
    name = "timestamp"
    if previous is None:
        results.append(_skip(name, "there is no earlier reading"))
    elif not (is_finite_number(now.timestamp) and is_finite_number(previous.timestamp)):
        results.append(_skip(name, "a timestamp is missing"))
    else:
        passed = now.timestamp - previous.timestamp
        elapsed = passed if passed > 0 else None
        text = f"{passed:.3f} s after the last trial's reading"
        results.append(_judge(name, passed <= 0, text))

    # -- position -------------------------------------------------------------------------
    name = "position changed"
    if not carried_out:
        results.append(_skip(name, "the driver reported that the move failed"))
    elif here is None or before is None:
        results.append(_skip(name, "a reported position is missing"))
    elif math.dist(before, commanded_mm) <= tolerance_mm:
        results.append(_skip(name, "the move was to where the arm already was"))
    else:
        moved = math.dist(before, here)
        text = f"the reported position changed by {moved:.3f} mm after a move was sent"
        results.append(_judge(name, moved <= limits.unchanged_mm, text))

    name = "arrived"
    if not carried_out:
        results.append(_skip(name, "the driver reported that the move failed"))
    elif here is None:
        results.append(_skip(name, "the reported position is missing"))
    else:
        distance = math.dist(here, commanded_mm)
        text = f"reported {distance:.3f} mm from the commanded position, limit {tolerance_mm} mm"
        results.append(_judge(name, distance > tolerance_mm, text))

    # -- joints ---------------------------------------------------------------------------
    def turned(joint: int) -> float | None:
        if previous is None:
            return None
        old = _usable(previous.joint_angles_deg, previous.angles_valid, joint)
        new = _usable(now.joint_angles_deg, now.angles_valid, joint)
        return None if old is None or new is None else abs(new - old)

    def speed(joint: int) -> tuple[bool, str] | None:
        last: tuple[float, float] | None = None  # time and angle of the last usable reading
        fastest: float | None = None
        for state in readings if previous is None else (previous, *readings):
            angle = _usable(state.joint_angles_deg, state.angles_valid, joint)
            if angle is None or not is_finite_number(state.timestamp):
                continue
            if last is not None and state.timestamp > last[0]:
                rate = abs(angle - last[1]) / (state.timestamp - last[0])
                fastest = rate if fastest is None else max(fastest, rate)
            last = (state.timestamp, angle)
        if fastest is None:
            return None
        return fastest > limits.max_joint_deg_per_s, f"turned at {fastest:.1f} deg/s"

    def current(joint: int) -> tuple[bool, str] | None:
        angle = turned(joint)
        if angle is None or angle < limits.moved_deg or joint in limits.no_current_joints:
            return None
        # The arm may have stopped by the last reading, so the largest value counts.
        seen = [_usable(state.joint_current_a, state.current_valid, joint) for state in readings]
        if None in seen:
            return None
        peak = max(abs(value) for value in seen)
        return peak < limits.min_moving_current_a, f"turned {angle:.1f} deg with {peak:.3f} A"

    def temperature(joint: int) -> tuple[bool, str] | None:
        if previous is None or elapsed is None:
            return None
        old = _usable(previous.joint_temp_c, previous.temp_valid, joint)
        new = _usable(now.joint_temp_c, now.temp_valid, joint)
        if old is None or new is None:
            return None
        allowed = limits.temp_jump_c + limits.temp_rate_c_per_s * elapsed
        return abs(new - old) > allowed, f"went from {old:.0f} to {new:.0f} C in {elapsed:.1f} s"

    results.append(_per_joint("joint speed", joints, speed))
    results.append(_per_joint("current while moving", joints, current))
    results.append(_per_joint("temperature", joints, temperature))
    return results
