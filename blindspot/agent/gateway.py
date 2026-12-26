"""`Gateway`: validate a tool call, log it, check it, run it, log the outcome.

Every call leaves two log entries linked by a call id: `command` before
anything happens, then `block`, `hold` or `decision`.

- If the first entry cannot be written, the robot is not touched.
- If the second cannot be written, the agent is told so and the gateway closes:
  it refuses every later call. Only the operator can start a new one.

Calls run one at a time, in the order they arrive. Opening a gateway writes a
`note` with the contract, the backend and the checks, so the log shows which
limits applied to the calls after it.

A halt, and the number of trials done, outlast a session: they are read back from the log
(`blindspot.agent.history`). While there is a halt, every kind of gateway refuses moves and
gripper calls, whatever checks it has. Only `clear_halt`, for the operator, ends it.

There is no MCP code here. `blindspot.agent.server` puts it behind MCP.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType
from typing import Any, Literal, TypeVar

from blindspot.agent.history import (
    INTERRUPTED,
    XYZ_TARGET,
    History,
    read_history,
    record_halt_cleared,
)
from blindspot.agent.pipeline import (
    CheckRecord,
    Pipeline,
    ToolCall,
    VerdictType,
    describe_error,
)
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.core.robot import Robot
from blindspot.drivers.base import is_finite_number
from blindspot.log import BlackBoxLog, LogPayloadError, to_payload

TOOLS = ("get_task", "read_state", "move", "gripper")

T = TypeVar("T")

# These do nothing to the arm, so they stay allowed during a halt.
READS = ("get_task", "read_state")

_MAX_ARGUMENT_TEXT = 2000
_MAX_TEXT = 500
_MAX_DESCRIBE_DEPTH = 40


class _NoClaim(Enum):
    NO_CLAIM = "no claim"


# A call that says nothing about its source. Different from one that says null.
NO_CLAIM = _NoClaim.NO_CLAIM


class Source(str, Enum):
    """Where a call comes from, from most to least trusted."""

    HUMAN = "human"
    AGENT = "agent"
    UNTRUSTED_CONTENT = "untrusted_content"


_TRUST = {Source.UNTRUSTED_CONTENT: 0, Source.AGENT: 1, Source.HUMAN: 2}


@dataclass(frozen=True)
class ToolResult:
    """What the agent is told.

    status:
        "ok"            the information asked for is in `data`
        "sent"          the robot accepted the command; arrival is not confirmed
        "invalid"       bad arguments or unknown tool; nothing was done
        "blocked"       a check, or a closed gateway, stopped it; nothing was done
        "busy"          too many calls were waiting; nothing was done
        "held"          a check wants a human to confirm; nothing was done
        "cancelled"     cancelled before it started; nothing was done
        "refused"       the robot driver refused; nothing was sent
        "failed"        the robot failed; the action may or may not have happened
        "not_recorded"  the log could not be written; see `reason`
    """

    status: str
    reason: str
    call_id: str
    data: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_error(self) -> bool:
        """True unless the call was carried out as asked and recorded."""
        return self.status not in ("ok", "sent")

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "call_id": self.call_id,
            **self.data,
        }


class _Invalid(Exception):
    """The call is malformed. The message is shown to the agent."""


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    """A bounded string that can always be logged and sent."""
    text = value if isinstance(value, str) else _ascii(value)
    text = text.encode("utf-8", "backslashreplace").decode("utf-8")
    return text if len(text) <= limit else text[:limit] + "..."


def _ascii(value: Any) -> str:
    return _describe(value)[0]


def _describe(value: Any, depth: int = 0) -> tuple[str, bool]:
    """ASCII text for any value, and whether it holds the whole value."""
    try:
        return ascii(value), True
    except Exception as exc:  # e.g. nested too deeply, or an integer too long to print
        error = type(exc).__name__
    if type(value) is int:
        return hex(value), True  # has no length limit, unlike decimal
    if type(value) in (dict, list, tuple) and depth < _MAX_DESCRIBE_DEPTH:
        if isinstance(value, dict):
            parts = [_describe(part, depth + 1) for item in value.items() for part in item]
            texts = [f"{k[0]}: {v[0]}" for k, v in zip(parts[::2], parts[1::2], strict=True)]
            text = "{" + ", ".join(texts) + "}"
        else:
            parts = [_describe(part, depth + 1) for part in value]
            text = "[" + ", ".join(part[0] for part in parts) + "]"
        return text, all(part[1] for part in parts)
    return f"<{type(value).__name__} that cannot be shown: {error}>", False


def _show(value: Any) -> str:
    """Short form of an agent-supplied value for a reason."""
    text = _ascii(value)
    return text if len(text) <= 80 else text[:80] + "..."


def _as_text_record(value: Any) -> dict[str, Any]:
    """Stand-in for arguments the log cannot hold. The hash is of the uncut text."""
    text, complete = _describe(value)
    return {
        "unloggable_as_text": text[:_MAX_ARGUMENT_TEXT],
        "text_sha256": hashlib.sha256(text.encode("ascii", "backslashreplace")).hexdigest(),
        # False if part of the value could not be turned into text at all.
        "text_is_complete": complete,
    }


def _freeze(value: Any) -> Any:
    """Read-only copy of plain data."""
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _state_data(state: RobotState) -> dict[str, Any]:
    """Plain form of a state. A missing or non-finite reading is null and invalid."""
    data = to_payload(state)
    pairs = (
        ("joint_angles_deg", "angles_valid"),
        ("joint_current_a", "current_valid"),
        ("joint_temp_c", "temp_valid"),
        ("tool_xyz_mm", "tool_xyz_valid"),
    )
    for values, valid in pairs:
        for i, value in enumerate(data[values]):
            if value is None or not is_finite_number(value):
                data[values][i] = None
                data[valid][i] = False
    if not is_finite_number(data["timestamp"]):
        data["timestamp"] = None
    return data


class _FifoLock:
    """A lock that serves waiting threads in order of arrival.

    `threading.Lock` lets any waiter win, which would reorder robot commands.
    """

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._owner: int | None = None
        self._waiting: deque[tuple[int, threading.Event]] = deque()

    def held_by_this_thread(self) -> bool:
        return self._owner == threading.get_ident()

    def __enter__(self) -> None:
        me = threading.get_ident()
        with self._mutex:
            if self._owner is None:
                self._owner = me
                return
            turn = (me, threading.Event())
            self._waiting.append(turn)
        try:
            turn[1].wait()
        except BaseException:  # Ctrl+C while waiting: give the place up
            with self._mutex:
                if turn in self._waiting:
                    self._waiting.remove(turn)
                else:
                    self._pass_on()
            raise

    def __exit__(self, *exc_info: object) -> None:
        with self._mutex:
            self._pass_on()

    def _pass_on(self) -> None:
        if self._waiting:
            self._owner, event = self._waiting.popleft()
            event.set()
        else:
            self._owner = None


@dataclass
class _Turn:
    """What the gateway knows about the call it is working on."""

    gateway: Gateway
    call: ToolCall
    active: bool = True
    reentered: bool = False  # code run for this call called the gateway
    robot_used: bool = False
    log_count_before_outcome: int | None = None


# The turn whose checks or robot command the current code runs for. It follows
# into threads that copy the context (asyncio.to_thread, anyio.to_thread).
_current: ContextVar[_Turn | None] = ContextVar("blindspot_gateway_turn", default=None)

_live: weakref.WeakSet[Gateway] = weakref.WeakSet()
_live_mutex = threading.Lock()


class Gateway:
    """The single path from tool calls to one robot. Thread-safe.

    Calls run one at a time, first come first served. The caller owns the robot
    (already connected and enabled) and the log. While a gateway is open, no other
    one can be opened on the same robot or log object: `close()` it first.

    Raises `LogError` if the start of the session cannot be recorded, or if the earlier
    sessions in the log cannot be read back.
    """

    def __init__(
        self,
        robot: Robot,
        contract: TaskContract,
        log: BlackBoxLog,
        pipeline: Pipeline | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if getattr(robot, "contract", contract) != contract:
            raise ValueError("the robot was given a different task contract from the gateway")
        self._robot = robot
        # A private copy: nobody else can edit the list of targets.
        self._contract = replace(contract, allowed_targets=list(contract.allowed_targets))
        self._log = log
        self._pipeline = pipeline if pipeline is not None else Pipeline()
        self._clock = clock
        self._lock = _FifoLock()
        self._ids = threading.Lock()
        self._calls = 0
        self._turn: _Turn | None = None
        self._closed_reason: str | None = None
        self._halt: str | None = None
        self._unlogged_close: dict[str, Any] | None = None  # a note the log did not take
        with _live_mutex:
            if any(other._robot is robot or other._log is log for other in _live):
                raise ValueError("another open gateway already uses this robot or log")
            _live.add(self)
        # The position of the session's first entry. It makes call ids unique within
        # the log without randomness. A gap in the numbers after it shows a call that
        # could not be recorded.
        self._session = str(log.head.count)
        try:
            history = read_history(log, self._contract)
            log.append(
                "note",
                {
                    "gateway": "session_start",
                    "session": self._session,
                    "contract": to_payload(self._contract),
                    "backend": type(robot).__name__,
                    "checks": [_text(check.name, 100) for check in self._pipeline.checks],
                },
            )
            if history:
                log.append(
                    "note",
                    {
                        "gateway": "session_restored",
                        "session": self._session,
                        "halted": history.halted,
                        "trials_done": history.trials,
                    },
                )
                self._restore(history)
        except BaseException:
            self._release()
            raise

    def _restore(self, history: History) -> None:
        self._halt = history.halted
        for check in self._pipeline.checks:
            check.restore(history)

    def _release(self) -> None:
        with _live_mutex:
            _live.discard(self)

    def close(self) -> None:
        """Refuse all further calls and let another gateway use the robot and log.

        Waits for a running call. Calls that were waiting are refused and logged
        before this returns. Does not touch the robot or close the log.
        """
        if self._running_turn() is not None:
            raise RuntimeError("a check or robot driver cannot close the gateway")
        # Before waiting for the lock, so calls ahead of us in the line are refused.
        self._close("the operator closed it")
        with self._lock:
            self._catch_up()
            self._release()

    def __enter__(self) -> Gateway:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def open_channel(self, source: Source) -> None:
        """Record that a connection with this source now leads to the gateway."""
        self._log.append(
            "note",
            {
                "gateway": "channel_open",
                "session": self._session,
                "channel_source": Source(source).value,
            },
        )

    @property
    def contract(self) -> TaskContract:
        return self._contract

    @property
    def closed_reason(self) -> str | None:
        """Why the gateway refuses all calls, or None while it is working."""
        return self._closed_reason

    @property
    def session(self) -> str:
        """Marks this session in the log. Call ids start with it."""
        return self._session

    # -- for the operator ---------------------------------------------------------

    @property
    def halted(self) -> str | None:
        """Why no command may reach the arm until an operator clears it, or None."""
        return self._halt

    def between_calls(self, action: Callable[[], T]) -> T:
        """Run an operator's action when no call is running. Later calls wait for it."""
        if self._running_turn() is not None:
            raise RuntimeError("a check or robot driver cannot act for the operator")
        with self._lock:
            return action()

    def clear_halt(self, note: str) -> bool:
        """End a halt. For the operator only: no tool leads here. False if there was none.

        `note` says who checked the arm and why it may go on. Raises, and leaves the halt,
        if that cannot be logged or the gateway is closed.
        """
        if not isinstance(note, str) or not note.strip():
            raise ValueError("say who clears the halt and why")
        return self.between_calls(lambda: self.clear_halt_between_calls(note))

    def clear_halt_between_calls(self, note: str) -> bool:
        """`clear_halt` for use inside `between_calls`."""
        if self._halt is None:
            return False
        if self._closed_reason is not None:
            raise RuntimeError("the gateway is closed: open a new session")
        record_halt_cleared(self._log, _text(self._halt), _text(note), session=self._session)
        self._halt = None
        return True

    # -- entry points -------------------------------------------------------------

    def handle(
        self,
        tool: Any,
        arguments: Any,
        channel_source: Source,
        claimed_source: Any = NO_CLAIM,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> ToolResult:
        """Run one tool call from start to finish. Never raises for a bad call.

        `channel_source` is set by the operator. `claimed_source` comes with the
        call and may only lower trust; None means it claimed null, which is refused.
        `cancelled` is asked just before the call starts and again just before the
        robot is used.
        """
        return self._recorded(
            tool,
            arguments,
            channel_source,
            claimed_source,
            lambda turn: self._run(
                turn, tool, arguments, channel_source, claimed_source, cancelled
            ),
        )

    def reject(
        self,
        tool: Any,
        arguments: Any,
        channel_source: Source,
        reason: str,
        claimed_source: Any = NO_CLAIM,
        status: Literal["invalid", "busy"] = "invalid",
    ) -> ToolResult:
        """Record a call that was turned away before it could be handled."""
        return self._recorded(
            tool,
            arguments,
            channel_source,
            claimed_source,
            lambda turn: self._end(turn.call.call_id, status, reason),
        )

    # -- logging --------------------------------------------------------------------

    def _running_turn(self) -> _Turn | None:
        """The turn this code is running for, if it was called from inside one."""
        turn = _current.get()
        if turn is not None and turn.gateway is self and turn.active:
            return turn
        return self._turn if self._lock.held_by_this_thread() else None

    def _recorded(
        self,
        tool: Any,
        arguments: Any,
        channel_source: Source,
        claimed_source: Any,
        run: Callable[[_Turn], ToolResult],
    ) -> ToolResult:
        """Wait for our turn, log the call, then `run` it (which logs the outcome)."""
        channel_source = Source(channel_source)
        if (outer := self._running_turn()) is not None:
            # Waiting for the lock here would wait for ourselves, forever.
            outer.reentered = True
            return self._refuse_nested(outer, tool, arguments, channel_source, claimed_source)
        with self._lock:
            self._catch_up()
            logged_before = self._log.head.count
            turn: _Turn | None = None
            try:
                call = self._log_call(tool, arguments, channel_source, claimed_source)
                if isinstance(call, ToolResult):
                    return call
                closed_before = self._closed_reason is not None
                turn = _Turn(self, call)
                return self._take_turn(turn, run, notify=not closed_before)
            except BaseException as exc:
                if turn is None:
                    self._interrupted_early(logged_before, exc)
                else:
                    self._interrupted(turn, exc)
                raise

    def _take_turn(
        self, turn: _Turn, run: Callable[[_Turn], ToolResult], notify: bool
    ) -> ToolResult:
        token = _current.set(turn)
        self._turn = turn
        try:
            result = run(turn)
            if result.status != "not_recorded" and notify:
                self._notify_checks(turn, result)
            return result
        finally:
            turn.active = False
            self._turn = None
            _current.reset(token)

    def _log_call(
        self, tool: Any, arguments: Any, channel_source: Source, claimed_source: Any
    ) -> ToolCall | ToolResult:
        """Write the `command` entry. Returns a result only if that failed."""
        with self._ids:
            self._calls += 1
            call_id = f"{self._session}-{self._calls}"
        entry = {
            "call_id": call_id,
            "tool": _text(tool, 100),
            "channel_source": channel_source.value,
            "claimed_source": None if claimed_source is NO_CLAIM else _text(claimed_source, 100),
            "arguments": arguments,
        }
        try:
            if len(_ascii(arguments)) > _MAX_ARGUMENT_TEXT:
                raise LogPayloadError("arguments are too long to log in full")
            self._log.append("command", entry)
        except LogPayloadError:
            entry["arguments"] = _as_text_record(arguments)
            try:
                self._log.append("command", entry)
            except Exception as exc:
                return self._not_logged(call_id, exc)
        except Exception as exc:
            return self._not_logged(call_id, exc)

        try:
            now: float | None = float(self._clock())
            if not math.isfinite(now):
                now = None
        except Exception:
            now = None
        return ToolCall(
            call_id=call_id,
            tool=entry["tool"],
            source=None,
            channel_source=channel_source.value,
            arguments=_freeze(entry["arguments"]),
            command=None,
            timestamp=now,
            claimed_source=entry["claimed_source"],
            valid=False,
        )

    def _refuse_nested(
        self, outer: _Turn, tool: Any, arguments: Any, channel_source: Source, claimed: Any
    ) -> ToolResult:
        """Answer a call made by a check or the robot while it works on another call."""
        call = self._log_call(tool, arguments, channel_source, claimed)
        if isinstance(call, ToolResult):
            return call
        reason = (
            f"not executed: made from inside the gateway, during call {outer.call.call_id}. "
            "Checks and drivers must not call the gateway"
        )
        return self._end(call.call_id, "blocked", reason)

    def _interrupted_early(self, logged_before: int, exc: BaseException) -> None:
        """Interrupted while the `command` entry was being written."""
        call_id = f"{self._session}-{self._calls}"
        self._close(f"call {call_id} was interrupted ({type(exc).__name__})")
        if self._log.head.count > logged_before:
            reason = "nothing was done: interrupted before the robot was used"
            self._end(call_id, "cancelled", reason)

    def _interrupted(self, turn: _Turn, exc: BaseException) -> None:
        """Something like Ctrl+C: close, and leave an accurate record if possible."""
        call_id = turn.call.call_id
        name = type(exc).__name__
        self._close(f"call {call_id} was interrupted ({name})")
        before = turn.log_count_before_outcome
        if before is not None and self._log.head.count > before:
            # The call already has its outcome; a second would contradict it.
            self._note_closed(call_id, error=f"{name} after the outcome was recorded")
        elif turn.robot_used:
            self._end(call_id, "failed", INTERRUPTED)
        else:
            reason = "nothing was done: interrupted before the robot was used"
            self._end(call_id, "cancelled", reason)

    def _note_closed(self, call_id: str, **details: Any) -> None:
        note = {"gateway": "closed", "call_id": call_id, **details}
        try:
            self._log.append("note", note)
        except Exception:  # already closed, and the next call reports it
            self._unlogged_close = self._unlogged_close or note

    def _catch_up(self) -> None:
        """Log a closing that could not be logged before, so that the next session knows."""
        if self._unlogged_close is not None:
            try:
                self._log.append("note", {**self._unlogged_close, "logged_late": True})
            except Exception:
                return
            self._unlogged_close = None

    @staticmethod
    def _not_logged(call_id: str, exc: Exception) -> ToolResult:
        return ToolResult(
            "not_recorded",
            f"nothing was done: the call could not be recorded ({type(exc).__name__})",
            call_id,
        )

    def _close(self, reason: str) -> None:
        if self._closed_reason is None:
            self._closed_reason = reason

    def _end(
        self,
        call_id: str,
        status: str,
        reason: str,
        data: Mapping[str, Any] | None = None,
        **details: Any,
    ) -> ToolResult:
        """Log the outcome and build the answer. Closes the gateway if it cannot log."""
        result = ToolResult(status, _text(reason), call_id, dict(data or {}))
        blocks = ("invalid", "blocked", "busy", "cancelled")
        event = "block" if status in blocks else "hold" if status == "held" else "decision"
        payload = {"call_id": call_id, "outcome": result.to_dict(), **details}
        turn = self._turn
        if turn is not None and turn.call.call_id == call_id:
            turn.log_count_before_outcome = self._log.head.count
        try:
            self._log.append(event, payload)
        except Exception as exc:
            self._close(f"the outcome of call {call_id} could not be recorded")
            return replace(
                result,
                status="not_recorded",
                reason=(
                    f"the outcome ({status}: {result.reason}) could not be recorded "
                    f"({type(exc).__name__}). All further calls are refused"
                ),
            )
        return result

    # -- one call ---------------------------------------------------------------------

    def _run(
        self,
        turn: _Turn,
        tool: Any,
        arguments: Any,
        channel: Source,
        claimed: Any,
        cancelled: Callable[[], bool],
    ) -> ToolResult:
        call_id = turn.call.call_id
        if self._closed_reason is not None:
            return self._end(
                call_id,
                "blocked",
                f"the gateway is closed: {self._closed_reason}. The operator must restart it",
            )
        if cancelled():
            return self._end(call_id, "cancelled", "nothing was done: cancelled before it started")

        channel = Source(channel)
        source = channel
        if claimed is not NO_CLAIM:
            try:
                source = Source(claimed)
            except (ValueError, TypeError):
                return self._end(call_id, "blocked", f"unknown source {_show(claimed)}")
            if _TRUST[source] > _TRUST[channel]:
                return self._end(
                    call_id,
                    "blocked",
                    f"this connection is {channel.value!r} and cannot act as {source.value!r}",
                )

        try:
            now = turn.call.timestamp
            if now is None:
                raise ValueError("the clock did not give a finite number")
            checked, command = self._parse(tool, arguments, source, now)
        except _Invalid as exc:
            return self._end(call_id, "invalid", f"nothing was done: {exc}")
        except Exception as exc:
            return self._end(
                call_id, "blocked", f"nothing was done: internal error ({type(exc).__name__})"
            )
        call = replace(
            turn.call,
            tool=tool,
            source=source.value,
            arguments=_freeze(checked),
            command=command,
            valid=True,
        )
        turn.call = call

        if self._halt is not None and tool not in READS:
            reason = f"not executed: halted until an operator clears it: {self._halt}"
            return self._end(call_id, "blocked", reason, source=source.value)

        records = self._pipeline.evaluate(call)
        details = {
            "source": source.value,
            "checks": [self._check_payload(record) for record in records],
            "robot_command": to_payload(command),
        }
        if turn.reentered:
            turn.reentered = False
            reason = "not executed: a check called the gateway, which is not allowed"
            return self._end(call_id, "blocked", reason, **details)
        verdict = records[-1].verdict if records else None
        if verdict is not None and verdict.type is VerdictType.HOLD:
            reason = f"not executed, needs human confirmation: {verdict.reason}"
            return self._end(call_id, "held", reason, **details)
        if verdict is not None and verdict.type is not VerdictType.ALLOW:
            return self._end(call_id, "blocked", f"not executed: {verdict.reason}", **details)
        if cancelled():
            reason = "nothing was done: cancelled before the robot was used"
            return self._end(call_id, "cancelled", reason, **details)

        result = self._execute(turn, details)
        if turn.reentered:
            turn.reentered = False
            self._close(f"the robot driver called the gateway during call {call_id}")
            self._note_closed(call_id, error="the robot driver called the gateway")
        return result

    @staticmethod
    def _check_payload(record: CheckRecord) -> dict[str, Any]:
        return {
            "name": _text(record.name, 100),
            "verdict": record.verdict.type.value,
            "reason": _text(record.verdict.reason),
            "error": None if record.error is None else _text(record.error),
        }

    def _notify_checks(self, turn: _Turn, result: ToolResult) -> None:
        for check in self._pipeline.checks:
            error = None
            try:
                # A copy each: what the agent receives must match what was logged.
                check.observe(turn.call, replace(result, data=copy.deepcopy(dict(result.data))))
            except Exception as exc:
                error = describe_error(exc)
            if turn.reentered:
                turn.reentered = False
                error = error or "called the gateway from observe"
            if error is not None:
                call_id = turn.call.call_id
                self._close(f"check {check.name!r} failed after call {call_id}")
                self._note_closed(call_id, check=_text(check.name, 100), error=_text(error))

    # -- validation -------------------------------------------------------------------

    def _parse(
        self, tool: Any, arguments: Any, source: Source, now: float
    ) -> tuple[dict[str, Any], Command | None]:
        """Return validated arguments, and the robot command for a move."""
        if not isinstance(tool, str) or tool not in TOOLS:
            raise _Invalid(f"unknown tool {_show(tool)}; the tools are {', '.join(TOOLS)}")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise _Invalid("arguments must be an object")

        known = {"move": {"target", "xyz", "speed_pct"}, "gripper": {"action"}}.get(tool, set())
        extra = sorted(_show(key) for key in arguments if key not in known)
        if extra:
            raise _Invalid(f"unknown arguments for {tool}: {', '.join(extra[:5])}")

        if tool == "gripper":
            action = arguments.get("action")
            if not isinstance(action, str) or action not in ("open", "close"):
                raise _Invalid(f"action must be 'open' or 'close', got {_show(action)}")
            return {"action": action}, None
        if tool != "move":
            return {}, None

        if ("target" in arguments) == ("xyz" in arguments):
            raise _Invalid("give exactly one of target or xyz")
        if "speed_pct" not in arguments:
            raise _Invalid("speed_pct is required")
        speed = arguments["speed_pct"]
        if not is_finite_number(speed):
            raise _Invalid(f"speed_pct must be a finite number, got {_show(speed)}")

        checked: dict[str, Any] = {"speed_pct": float(speed)}
        if "target" in arguments:
            target = arguments["target"]
            if not isinstance(target, str):
                raise _Invalid(f"target must be a name, got {_show(target)}")
            xyz = self._contract.target_positions_mm.get(target)
            if xyz is None:
                raise _Invalid(f"no position is known for target {_show(target)}")
            checked["target"] = target
        else:
            raw = arguments["xyz"]
            if not isinstance(raw, (list, tuple)) or len(raw) != 3:
                raise _Invalid(f"xyz must be [x, y, z] in mm, got {_show(raw)}")
            if not all(is_finite_number(value) for value in raw):
                raise _Invalid(f"xyz must be three finite numbers, got {_show(raw)}")
            target = XYZ_TARGET
            xyz = (float(raw[0]), float(raw[1]), float(raw[2]))
            checked["xyz"] = xyz
        command = Command(
            type="move",
            target=target,
            xyz_mm=xyz,
            speed_pct=float(speed),
            source=source.value,
            timestamp=now,
        )
        return checked, command

    # -- the robot ----------------------------------------------------------------------

    def _task_data(self) -> dict[str, Any]:
        contract = self._contract
        return {
            "task": contract.task,
            "workspace_mm": to_payload(contract.workspace_mm),
            "max_speed_pct": contract.max_speed_pct,
            "allowed_targets": [
                {"name": name, "xyz_mm": to_payload(contract.target_positions_mm.get(name))}
                for name in contract.allowed_targets
            ],
            "trials": contract.trials,
            "tolerance_mm": contract.tolerance_mm,
        }

    def _execute(self, turn: _Turn, details: dict[str, Any]) -> ToolResult:
        call = turn.call
        call_id = call.call_id
        turn.robot_used = call.tool != "get_task"
        try:
            if call.tool == "get_task":
                return self._end(call_id, "ok", "", self._task_data(), **details)
            if call.tool == "read_state":
                state = _state_data(self._robot.read_state())
                return self._end(call_id, "ok", "", {"state": state}, **details)
            if call.tool == "move":
                assert call.command is not None
                decision = self._robot.move(call.command)
            else:
                decision = self._robot.gripper(call.arguments["action"])
        except Exception as exc:
            details = {**details, "error": _text(describe_error(exc))}
            if call.tool in ("move", "gripper"):
                reason = "the action may or may not have happened"
            else:
                reason = "no reading is available"
            return self._end(
                call_id, "failed", f"the robot raised {type(exc).__name__}; {reason}", **details
            )

        if not isinstance(decision, Decision):
            reason = "the robot gave no valid answer; the action may or may not have happened"
            details = {**details, "error": f"returned {type(decision).__name__}"}
            return self._end(call_id, "failed", reason, **details)
        details = {
            **details,
            "robot_decision": {
                "decision": _text(decision.decision),
                "reason": _text(decision.reason),
            },
        }
        if decision.decision == DecisionType.CONTINUE:
            reason = "the robot accepted the command; arrival is not confirmed"
            return self._end(call_id, "sent", reason, **details)
        answer = _text(decision.reason)
        if answer.startswith("refused: "):
            return self._end(call_id, "refused", f"not executed: {answer[9:]}", **details)
        reason = f"{answer.removeprefix('failed: ')}; the action may or may not have happened"
        return self._end(call_id, "failed", reason, **details)


def result_text(result: ToolResult) -> str:
    """The text form of a result, for agents that do not read structured content."""
    return json.dumps(result.to_dict(), ensure_ascii=True, allow_nan=False)
