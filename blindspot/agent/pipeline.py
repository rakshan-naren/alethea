"""The ordered list of checks every tool call passes before it reaches the robot.

It is empty in Layer 5. The intent firewall (Layer 6) and the reality witness
(Layer 7) are added as `Check` objects.

It fails closed: a check that raises, or returns anything but a `Verdict`,
blocks the call.
"""

from __future__ import annotations

import abc
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

from blindspot.core.models import Command

if TYPE_CHECKING:
    from blindspot.agent.gateway import ToolResult
    from blindspot.agent.history import History


class VerdictType(str, Enum):
    ALLOW = "allow"
    BLOCK = "block"
    HOLD = "hold"


@dataclass(frozen=True)
class Verdict:
    """What a check decided. A block or hold must say why."""

    type: VerdictType
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.type, VerdictType):
            raise ValueError(f"verdict type must be a VerdictType, got {self.type!r}")
        if not isinstance(self.reason, str):
            raise ValueError("verdict reason must be a string")
        if self.type is not VerdictType.ALLOW and not self.reason.strip():
            raise ValueError(f"a {self.type.value} verdict needs a reason")

    @classmethod
    def allow(cls, reason: str = "") -> Verdict:
        return cls(VerdictType.ALLOW, reason)

    @classmethod
    def block(cls, reason: str) -> Verdict:
        return cls(VerdictType.BLOCK, reason)

    @classmethod
    def hold(cls, reason: str) -> Verdict:
        return cls(VerdictType.HOLD, reason)


@dataclass(frozen=True)
class ToolCall:
    """A tool call. Immutable, so no check can change what is executed.

    `check` only gets valid calls. `observe` also gets the ones that were turned
    away: those have ``valid=False``, `source` None, and `tool`, `claimed_source`
    and `arguments` as they were logged (possibly cut, and not always a mapping).
    """

    call_id: str
    tool: str
    source: str | None  # effective source: the channel's, or lower if the call says so
    channel_source: str
    arguments: Mapping[str, Any]  # read-only
    command: Command | None  # exactly what the robot will be given, for `move`
    timestamp: float | None  # None only if the gateway's clock failed
    claimed_source: str | None = None  # what the call said about itself, if anything
    valid: bool = True


class Check(abc.ABC):
    """One step of the pipeline. `name` appears in the log and must be unique.

    A check must not call the gateway, not even to read the robot's state: the
    gateway is busy with the call being checked. Doing so is refused, and blocks
    that call (from `check`) or closes the gateway (from `observe`). Give the
    check its own reference to the robot and the log instead. Waiting for another
    thread that calls the gateway cannot always be detected and may then hang.
    """

    name: str

    @abc.abstractmethod
    def check(self, call: ToolCall) -> Verdict:
        """Decide whether `call` may go ahead. Must not touch the robot."""

    def observe(self, call: ToolCall, result: ToolResult) -> None:  # noqa: B027
        """See how a call ended. Optional.

        Runs after the outcome is logged, for every call: carried out, malformed,
        claiming a source it may not have, or stopped by any check. Look at
        ``call.valid`` and ``result.status`` first. `result` is a private copy.
        Not run for calls that could not be recorded, that a closed gateway
        refused, or that were made from inside the gateway.

        If it raises, the gateway refuses all further calls, because this check
        can no longer be trusted.
        """

    def restore(self, history: History) -> None:  # noqa: B027
        """Take over what earlier sessions in the log did. Optional.

        Runs once, before the first call, and only if there is something to take over. The
        gateway itself enforces a halt.
        """


@dataclass(frozen=True)
class CheckRecord:
    """One check's verdict on one call, and any internal error for the log."""

    name: str
    verdict: Verdict
    error: str | None = None


def describe_error(exc: BaseException) -> str:
    """Type and message of an exception, even if its message cannot be made."""
    try:
        return f"{type(exc).__name__}: {exc}"
    except Exception:
        return f"{type(exc).__name__} (its message could not be read)"


class Pipeline:
    """Runs checks in order and stops at the first that does not allow the call."""

    def __init__(self, checks: Iterable[Check] = ()) -> None:
        self.checks: tuple[Check, ...] = tuple(checks)
        names = [getattr(check, "name", None) for check in self.checks]
        if not all(isinstance(name, str) and name for name in names):
            raise ValueError("every check needs a non-empty name")
        if len(set(names)) != len(names):
            raise ValueError(f"check names must be unique, got {names}")

    def evaluate(self, call: ToolCall) -> list[CheckRecord]:
        """Return the verdicts given. The call is allowed only if all of them allow."""
        records: list[CheckRecord] = []
        for check in self.checks:
            error = None
            try:
                verdict = check.check(call)
                if not isinstance(verdict, Verdict):
                    error = f"returned {type(verdict).__name__}, not a Verdict"
            except Exception as exc:
                error = describe_error(exc)
            if error is not None:
                verdict = Verdict.block(f"check {check.name!r} failed, so the call is blocked")
            records.append(CheckRecord(check.name, verdict, error))
            if verdict.type is not VerdictType.ALLOW:
                break
        return records
