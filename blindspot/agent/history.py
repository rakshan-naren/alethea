"""What a new session must know about the ones before it: a halt, and the trials done.

Both are worked out from the black-box log, so reconnecting or restarting clears neither. A halt
ends only with a `halt_cleared` entry, which only `record_halt_cleared` writes, for an operator.
What an agent sends is stored inside the payload of a `command` entry and never decides the type
of an entry, so it cannot look like a clear.

When in doubt the arm counts as halted. After the last clear, each of these is a halt:

- the policy halted, or paused without a passed re-check after it;
- the program ended before the policy had finished with a command;
- the gateway closed because something in it failed, or, in a supervised session, because it could
  not log a call. If the log took no more entries until the end, this is not known afterwards;
- the log had entries that its anchor did not cover when it was opened: nobody knows who wrote
  them, so a clear among them does not count;
- a move or gripper command has no recorded outcome, or was interrupted at the robot.

The log is the memory: with another log file, or none, there is nothing to remember. The agent
cannot choose the file. Whoever starts the program can.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from blindspot.core.contract import TaskContract
from blindspot.drivers.base import is_finite_number
from blindspot.log import BlackBoxLog, to_payload

HOME = "home"

# Target label of a move given as coordinates. Not a name from the contract.
XYZ_TARGET = "(xyz)"

# Reason of the outcome of a call that was interrupted while the robot worked on it.
INTERRUPTED = "interrupted; the action may or may not have happened"

_COMMANDS = ("move", "gripper")
_CARRIED_OUT = ("sent", "failed")  # after "failed" it may or may not have happened
_MAX_REASON = 500


@dataclass(frozen=True)
class History:
    halted: str | None = None  # why nothing may reach the arm until an operator clears it
    trials: int = 0  # done under the same contract

    def __bool__(self) -> bool:
        return self.halted is not None or self.trials > 0


def record_halt_cleared(log: BlackBoxLog, was: str, note: str, **details: Any) -> None:
    """The only place that writes this event. Raises if it cannot be logged."""
    log.append("halt_cleared", {"source": "human", "was": was, "note": note, **details})


def counts_as_trial(target: Any, xyz: Any, contract: TaskContract) -> bool:
    """The rule of the intent firewall. In doubt it counts."""
    if target != XYZ_TARGET:
        return target != HOME
    if (
        not isinstance(xyz, Sequence)
        or len(xyz) != 3
        or not all(is_finite_number(value) for value in xyz)
    ):
        return True
    near = [
        name
        for name in contract.allowed_targets
        if (place := contract.target_positions_mm.get(name)) is not None
        and math.dist(xyz, place) <= contract.tolerance_mm
    ]
    return near != [HOME]


class _Reader:
    def __init__(self, contract: TaskContract) -> None:
        self._contract = contract
        self._mine = to_payload(contract)
        self._same_contract = False  # whether the current session worked to this contract
        self._policy = False  # whether it had a policy
        self._halted: str | None = None
        self._paused: str | None = None
        self._open: dict[str, Mapping[str, Any]] = {}  # commands without an outcome yet
        self._unjudged: str | None = None  # call the policy has not answered to yet
        self.trials = 0

    def read(self, entry: Mapping[str, Any]) -> None:
        event, payload = entry["event_type"], entry["payload"]
        if event == "halt_cleared":
            self._cleared()
        elif event == "note" and "entries_past_anchor" in payload:
            # Written after those entries, so it also undoes a clear among them.
            self._halt(
                f"{payload['entries_past_anchor']} log entries from entry "
                f"{payload.get('first_index_past_anchor')} on were not covered by the anchor: "
                "a crash left them, or somebody added them"
            )
        elif event == "note" and "gateway" in payload:
            self._gateway_note(payload)
        elif event == "command":
            call_id = payload.get("call_id")
            if isinstance(call_id, str) and payload.get("tool") in _COMMANDS:
                self._open[call_id] = payload
        elif event == "decision" and "policy" in payload:
            self._policy_step(payload)
        elif event in ("block", "hold", "decision") and "outcome" in payload:
            self._outcome(payload)

    def halted(self) -> str | None:
        """Why the arm is halted, at the end of the log or before a new session."""
        self._end_session()
        return self._halted

    def _halt(self, reason: str) -> None:
        if self._halted is None:  # the first reason is the one to look into
            self._halted = reason[:_MAX_REASON]

    def _cleared(self) -> None:
        self._count_open()
        self._halted = self._paused = self._unjudged = None

    def _count_open(self) -> None:
        """Calls without an outcome may have moved the arm."""
        for call in self._open.values():
            arguments = call.get("arguments")
            if call["tool"] == "move" and self._same_contract:
                known = isinstance(arguments, Mapping)
                named = known and "target" in arguments
                target = arguments["target"] if named else XYZ_TARGET
                xyz = arguments.get("xyz") if known else None
                self.trials += counts_as_trial(target, xyz, self._contract)
        self._open.clear()

    def _end_session(self) -> None:
        if self._paused is not None:
            self._halt(f"the program ended during a pause: {self._paused}")
        if self._unjudged is not None:
            self._halt(f"the program ended before the policy finished with call {self._unjudged}")
        if self._open:
            calls = ", ".join(list(self._open)[:5])
            self._halt(f"no outcome was recorded for call {calls}: the arm may have moved")
        self._paused = self._unjudged = None
        self._count_open()

    def _gateway_note(self, payload: Mapping[str, Any]) -> None:
        if payload["gateway"] == "session_start":
            self._end_session()
            self._same_contract = payload.get("contract") == self._mine
            self._policy = "policy" in payload.get("checks", ())
        elif payload["gateway"] == "closed":
            self._halt(
                f"the gateway closed after call {payload.get('call_id')}: "
                f"{payload.get('error', 'no reason given')}"
            )

    def _policy_step(self, payload: Mapping[str, Any]) -> None:
        if payload.get("call_id") == self._unjudged:
            self._unjudged = None
        step = payload["policy"]
        if step == "halt":
            self._paused = None
            self._halt("; ".join(str(reason) for reason in payload.get("reasons", ())) or "halted")
        elif step == "pause":
            self._paused = "; ".join(str(reason) for reason in payload.get("reasons", ()))
        elif step == "recheck" and payload.get("passed") is True:
            self._paused = None

    def _outcome(self, payload: Mapping[str, Any]) -> None:
        call_id, outcome = payload.get("call_id"), payload["outcome"]
        call = self._open.pop(call_id, None)
        if call is None:
            return
        status, checks = outcome.get("status"), payload.get("checks")
        command = payload.get("robot_command")
        if status in _CARRIED_OUT:
            if outcome.get("reason") == INTERRUPTED:
                self._halt(f"call {call_id} was interrupted while the robot worked on it")
            if call["tool"] == "move" and self._same_contract:
                known = isinstance(command, Mapping)
                target = command.get("target") if known else None
                xyz = command.get("xyz_mm") if known else None
                self.trials += counts_as_trial(target, xyz, self._contract)
        # The policy answers to every call that went through the checks, unless it was
        # halted already. Then the halt is known anyway.
        by_policy = bool(checks) and checks[-1]["name"] == "policy"
        if self._policy and checks and not (by_policy and status == "blocked"):
            self._unjudged = call_id


def read_history(log: BlackBoxLog, contract: TaskContract) -> History:
    """What the entries of `log` say. Raises `LogError` if it cannot be read back."""
    if log.head.count == 0:
        return History()
    reader = _Reader(contract)
    for entry in log.entries():
        reader.read(entry)
    halted = reader.halted()
    return History(halted, reader.trials)
