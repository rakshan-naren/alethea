"""Typed data models shared across all BlindSpot layers.

Design notes (see DECISIONS.md for the full rationale log):

- Plain ``@dataclass`` is used instead of pydantic: these are simple,
  internal value/record types and we want zero extra runtime dependency
  for something this small.
- ``Command``, ``RobotState``, and ``TrialRecord`` are frozen (immutable)
  because they represent point-in-time snapshots / records that should
  never be mutated after creation -- later layers (e.g. the hash-chained
  log) depend on these being stable once constructed. ``Decision`` is also
  frozen for the same reason: it is a single immutable outcome value.
- RobotState represents "number of joints" generically via tuple length;
  we document a default of 6 joints (a common arm DOF count, matching the
  target hardware class) but the dataclass itself does not hardcode a
  length -- callers choose how many entries to put in each tuple.
- Missing/unavailable sensor readings MUST be represented as ``None`` in
  the relevant tuple slot, with the corresponding ``*_valid`` flag set to
  ``False``. They must NEVER silently become ``0.0``. This is enforced by
  convention and tested explicitly in tests/test_models.py.
- Validity representation: we chose *parallel boolean tuples*
  (``angles_valid``, ``current_valid``, ``temp_valid``) rather than a
  single ``valid_fields: frozenset[str]``. Parallel tuples give per-joint
  (not just per-field) granularity -- e.g. joint 3's temperature sensor
  can be invalid while joint 3's angle is valid -- which a single
  frozenset of field names cannot express without inventing a
  "field:index" key scheme. This is simpler and matches the per-joint
  nature of the readings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


@dataclass(frozen=True)
class Command:
    """A single commanded action to be sent toward the robot driver."""

    type: str
    target: str
    xyz_mm: tuple[float, float, float]
    speed_pct: float
    source: str  # e.g. "agent" or "untrusted_content"
    timestamp: float


@dataclass(frozen=True)
class RobotState:
    """A snapshot of robot sensor state.

    Each of ``joint_angles_deg``, ``joint_current_a``, and
    ``joint_temp_c`` is a tuple with one entry per joint. A joint whose
    reading is unavailable MUST have ``None`` in that slot, and the
    matching ``*_valid`` tuple MUST have ``False`` at that index. A
    reading must never silently default to ``0.0``.

    ``tool_xyz_mm`` is the position the *driver reports* for the tool (Layer
    3). It is a claim, not ground truth. Drivers that cannot report it leave
    it at the default, which is "missing".

    A value may be present but flagged invalid: some joints have no current
    sensor and always report 0, so the raw 0.0 is kept with
    ``current_valid`` False. ``None`` means nothing was received at all.
    """

    joint_angles_deg: tuple[float | None, ...]
    joint_current_a: tuple[float | None, ...]
    joint_temp_c: tuple[float | None, ...]
    angles_valid: tuple[bool, ...]
    current_valid: tuple[bool, ...]
    temp_valid: tuple[bool, ...]
    timestamp: float
    tool_xyz_mm: tuple[float | None, ...] = (None, None, None)
    tool_xyz_valid: tuple[bool, ...] = (False, False, False)

    def __post_init__(self) -> None:
        if len(self.tool_xyz_mm) != 3 or len(self.tool_xyz_valid) != 3:
            raise ValueError(
                "RobotState: tool_xyz_mm and tool_xyz_valid must each have 3 entries, got "
                f"{len(self.tool_xyz_mm)} and {len(self.tool_xyz_valid)}"
            )
        lengths = {
            len(self.joint_angles_deg),
            len(self.joint_current_a),
            len(self.joint_temp_c),
            len(self.angles_valid),
            len(self.current_valid),
            len(self.temp_valid),
        }
        if len(lengths) != 1:
            raise ValueError(
                "RobotState: all joint tuples must have the same length, got "
                f"joint_angles_deg={len(self.joint_angles_deg)}, "
                f"joint_current_a={len(self.joint_current_a)}, "
                f"joint_temp_c={len(self.joint_temp_c)}, "
                f"angles_valid={len(self.angles_valid)}, "
                f"current_valid={len(self.current_valid)}, "
                f"temp_valid={len(self.temp_valid)}"
            )
        for value, valid, name in (
            (self.joint_angles_deg, self.angles_valid, "angles"),
            (self.joint_current_a, self.current_valid, "current"),
            (self.joint_temp_c, self.temp_valid, "temp"),
            (self.tool_xyz_mm, self.tool_xyz_valid, "tool_xyz"),
        ):
            for idx, (v, ok) in enumerate(zip(value, valid, strict=True)):
                if v is None and ok:
                    raise ValueError(
                        f"RobotState: {name}[{idx}] is None but "
                        f"{name}_valid[{idx}] is True -- a missing reading "
                        "must be marked invalid"
                    )


@dataclass(frozen=True)
class TrialRecord:
    """A record of one trial comparing claimed/true/observed positions."""

    trial_index: int
    claimed_position_mm: tuple[float, float, float]
    true_position_mm: tuple[float, float, float]
    observed_position_mm: tuple[float, float, float]
    error_mm: float
    flags: list[str] = field(default_factory=list)


class DecisionType(str, Enum):
    """Possible outcomes of a safety/reality check."""

    CONTINUE = "CONTINUE"
    PAUSE_RECHECK = "PAUSE_RECHECK"
    HALT = "HALT"


@dataclass(frozen=True)
class Decision:
    """A decision outcome with a human-readable reason."""

    decision: DecisionType
    reason: str
