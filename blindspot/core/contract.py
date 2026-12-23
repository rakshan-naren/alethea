"""Task contract schema, YAML loader, and validator.

A "task contract" is the declarative description of what a task is allowed
to do: its workspace bounds, speed limit, allowed targets, trial count,
tolerance, and what to do when a block or an alarm fires. Later layers
(the intent firewall, the drift sentinel) consult a loaded ``TaskContract``
to decide whether a command is in-bounds.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# Closed set of allowed values for `on_block`. Chosen to cover the
# reasonable responses to a *blocked* command (one that was simply
# rejected, e.g. out of workspace / disallowed target): either stop
# everything, or stop and tell someone; "pause" is also allowed since a
# block may be transient (e.g. a malformed single command) and a human may
# want to just re-issue it after being notified.
ALLOWED_ON_BLOCK = frozenset({"halt_and_notify", "halt", "pause_and_notify"})

# Closed set of allowed values for `on_alarm`. Chosen to cover the
# reasonable responses to a *drift/reality-check alarm* (something looked
# wrong compared to claimed state): pause and recheck is the default safe
# behavior, halt_and_notify is the hard-stop escalation, and
# continue_and_log is for low-severity/diagnostic-only tasks that
# explicitly accept risk in exchange for not interrupting the run.
ALLOWED_ON_ALARM = frozenset({"pause_and_recheck", "halt_and_notify", "continue_and_log"})


class ContractValidationError(ValueError):
    """Raised when a task contract fails validation."""


@dataclass(frozen=True)
class WorkspaceBounds:
    """Axis-aligned workspace bounds, each a (min, max) pair in mm."""

    x: tuple[float, float]
    y: tuple[float, float]
    z: tuple[float, float]


@dataclass(frozen=True)
class TaskContract:
    """A validated task contract."""

    task: str
    workspace_mm: WorkspaceBounds
    max_speed_pct: float
    allowed_targets: list[str]
    trials: int
    tolerance_mm: float
    on_block: str
    on_alarm: str


_REQUIRED_FIELDS = (
    "task",
    "workspace_mm",
    "max_speed_pct",
    "allowed_targets",
    "trials",
    "tolerance_mm",
    "on_block",
    "on_alarm",
)


def _require(data: dict[str, Any], field_name: str) -> Any:
    if field_name not in data or data[field_name] is None:
        raise ContractValidationError(f"Task contract is missing required field: '{field_name}'")
    return data[field_name]


def _parse_axis(workspace: dict[str, Any], axis: str) -> tuple[float, float]:
    if axis not in workspace or workspace[axis] is None:
        raise ContractValidationError(
            f"Task contract is missing required field: 'workspace_mm.{axis}'"
        )
    raw = workspace[axis]
    try:
        lo, hi = raw
    except (TypeError, ValueError):
        raise ContractValidationError(
            f"Task contract field 'workspace_mm.{axis}' must be a [min, max] pair, got: {raw!r}"
        ) from None

    for label, val in (("min", lo), ("max", hi)):
        if isinstance(val, bool):
            raise ContractValidationError(
                f"Task contract field 'workspace_mm.{axis}' {label} must be numeric, "
                f"not a boolean, got: {val!r}"
            )

    try:
        lo = float(lo)
        hi = float(hi)
    except (TypeError, ValueError):
        raise ContractValidationError(
            f"Task contract field 'workspace_mm.{axis}' must be a [min, max] pair, got: {raw!r}"
        ) from None

    if not (math.isfinite(lo) and math.isfinite(hi)):
        raise ContractValidationError(
            f"Task contract field 'workspace_mm.{axis}' must be finite (not NaN or "
            f"infinite), got: min={lo}, max={hi}"
        )
    if lo >= hi:
        raise ContractValidationError(
            f"Task contract field 'workspace_mm.{axis}' must have min < max, got "
            f"min={lo}, max={hi}"
        )
    return (lo, hi)


def _validate(data: dict[str, Any]) -> TaskContract:
    for name in _REQUIRED_FIELDS:
        _require(data, name)

    task = data["task"]
    if not isinstance(task, str) or not task.strip():
        raise ContractValidationError("Task contract field 'task' must be a non-empty string")

    workspace_raw = data["workspace_mm"]
    if not isinstance(workspace_raw, dict):
        raise ContractValidationError(
            "Task contract field 'workspace_mm' must be a mapping with x/y/z keys"
        )
    workspace = WorkspaceBounds(
        x=_parse_axis(workspace_raw, "x"),
        y=_parse_axis(workspace_raw, "y"),
        z=_parse_axis(workspace_raw, "z"),
    )

    max_speed_pct = data["max_speed_pct"]
    if isinstance(max_speed_pct, bool):
        raise ContractValidationError(
            f"Task contract field 'max_speed_pct' must be numeric, not a boolean, "
            f"got: {max_speed_pct!r}"
        )
    try:
        max_speed_pct = float(max_speed_pct)
    except (TypeError, ValueError):
        raise ContractValidationError(
            f"Task contract field 'max_speed_pct' must be numeric, got: {max_speed_pct!r}"
        ) from None
    if not (0 < max_speed_pct <= 100):
        raise ContractValidationError(
            f"Task contract field 'max_speed_pct' must be in (0, 100], got: {max_speed_pct}"
        )

    allowed_targets = data["allowed_targets"]
    if not isinstance(allowed_targets, list) or len(allowed_targets) == 0:
        raise ContractValidationError(
            "Task contract field 'allowed_targets' must be a non-empty list"
        )
    if not all(isinstance(t, str) and t.strip() for t in allowed_targets):
        raise ContractValidationError(
            "Task contract field 'allowed_targets' must contain only non-empty strings"
        )
    if len(set(allowed_targets)) != len(allowed_targets):
        raise ContractValidationError(
            "Task contract field 'allowed_targets' must not contain duplicates"
        )

    trials = data["trials"]
    if not isinstance(trials, int) or isinstance(trials, bool) or trials <= 0:
        raise ContractValidationError(
            f"Task contract field 'trials' must be a positive integer, got: {trials!r}"
        )

    tolerance_mm = data["tolerance_mm"]
    if isinstance(tolerance_mm, bool):
        raise ContractValidationError(
            f"Task contract field 'tolerance_mm' must be numeric, not a boolean, "
            f"got: {tolerance_mm!r}"
        )
    try:
        tolerance_mm = float(tolerance_mm)
    except (TypeError, ValueError):
        raise ContractValidationError(
            f"Task contract field 'tolerance_mm' must be numeric, got: {tolerance_mm!r}"
        ) from None
    if not (tolerance_mm > 0 and math.isfinite(tolerance_mm)):
        raise ContractValidationError(
            f"Task contract field 'tolerance_mm' must be a finite number > 0, "
            f"got: {tolerance_mm}"
        )

    on_block = data["on_block"]
    if on_block not in ALLOWED_ON_BLOCK:
        raise ContractValidationError(
            f"Task contract field 'on_block' must be one of {sorted(ALLOWED_ON_BLOCK)}, "
            f"got: {on_block!r}"
        )

    on_alarm = data["on_alarm"]
    if on_alarm not in ALLOWED_ON_ALARM:
        raise ContractValidationError(
            f"Task contract field 'on_alarm' must be one of {sorted(ALLOWED_ON_ALARM)}, "
            f"got: {on_alarm!r}"
        )

    return TaskContract(
        task=task,
        workspace_mm=workspace,
        max_speed_pct=max_speed_pct,
        allowed_targets=list(allowed_targets),
        trials=trials,
        tolerance_mm=tolerance_mm,
        on_block=on_block,
        on_alarm=on_alarm,
    )


def load_contract(path: str | Path) -> TaskContract:
    """Load and validate a YAML task contract file.

    Raises:
        ContractValidationError: if the contract is missing a required
            field or fails any validation rule.
    """
    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    if not isinstance(raw, dict):
        raise ContractValidationError(
            f"Task contract file {path} did not parse to a mapping (got {type(raw).__name__})"
        )

    return _validate(raw)
