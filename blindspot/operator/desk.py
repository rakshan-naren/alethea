"""`OperatorDesk`: what an operator may do in a session, and the record of it.

Every request leaves a log entry with source "human", also one that only looks or that is
refused. The entry is written before anything takes effect: what cannot be logged is not done.
Requests run between two tool calls, never in the middle of one.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from blindspot.agent.gateway import Gateway, Source, _show, _text
from blindspot.firewall import IntentFirewall
from blindspot.log import BlackBoxLog, LogError, to_payload

CLEAR_PHRASE = "CLEAR HALT"
ACTIONS = ("list", "approve", "deny", "status", "clear")


class _Refused(Exception):
    """The request was not carried out. The message is shown and logged."""


class OperatorDesk:
    """Thread-safe. `firewall` is the one in the gateway's pipeline, or None without one."""

    def __init__(
        self,
        gateway: Gateway,
        firewall: IntentFirewall | None,
        log: BlackBoxLog,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._gateway = gateway
        self._firewall = firewall
        self._log = log
        self._clock = clock

    def do(self, request: Mapping[str, Any], wait_s: float | None = None) -> dict[str, Any]:
        """Carry out one request. Returns `done`, a `message`, and what was asked for.

        With `wait_s`, a request whose turn comes later than that is not carried out: the
        operator has stopped waiting for it and may have decided otherwise.
        """
        until = None if wait_s is None else self._clock() + wait_s

        def in_turn() -> dict[str, Any]:
            try:
                return self._in_turn(request, until)
            except LogError as exc:
                return _answer(False, f"nothing was done: it could not be logged ({_text(exc)})")

        return self._gateway.between_calls(in_turn)

    def stranger(self) -> None:
        """Record that something without the right token tried to use the operator's channel."""

        def write() -> None:
            try:
                note = "a client without the right token was refused"
                self._log.append("note", {"operator_channel": note, "source": "unknown"})
            except LogError:
                pass  # nothing was done, and the next call reports the broken log

        self._gateway.between_calls(write)

    def _in_turn(self, request: Mapping[str, Any], until: float | None) -> dict[str, Any]:
        action = request.get("action")
        try:
            if action not in ACTIONS:
                raise _Refused(f"unknown action {_show(action)}")
            if until is not None and not self._clock() <= until:
                raise _Refused("it was this request's turn too late; ask again")
            return getattr(self, f"_{action}")(request)
        except _Refused as exc:
            self._write(request, done=False, result=str(exc))
            return _answer(False, f"nothing was done: {exc}")

    def _write(self, request: Mapping[str, Any], done: bool, result: str) -> None:
        entry: dict[str, Any] = {
            "operator": _text(request.get("action"), 100),
            "source": Source.HUMAN.value,
            "session": self._gateway.session,
            "done": done,
            "result": _text(result),
        }
        for key in ("call_id", "note"):
            if request.get(key) is not None:
                entry[key] = _text(request[key])
        self._log.append("note", entry)

    # -- looking ---------------------------------------------------------------------------

    def _list(self, request: Mapping[str, Any]) -> dict[str, Any]:
        held = [] if self._firewall is None else [asdict(h) for h in self._firewall.held()]
        self._write(request, done=True, result=f"{len(held)} held")
        return _answer(True, f"{len(held)} held", held=to_payload(held))

    def _status(self, request: Mapping[str, Any]) -> dict[str, Any]:
        halted, closed = self._gateway.halted, self._gateway.closed_reason
        message = "working" if halted is None else f"HALTED: {halted}"
        if closed is not None:
            message = f"CLOSED: {closed}. Start a new session. {message}"
        self._write(request, done=True, result=message)
        return _answer(True, message, halted=halted, closed=closed)

    # -- deciding --------------------------------------------------------------------------

    def _call(self, request: Mapping[str, Any]) -> tuple[IntentFirewall, str]:
        call_id = request.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            raise _Refused("say which call, by its id")
        if self._firewall is None:
            raise _Refused("there is no firewall, so nothing is held")
        if call_id not in [held.call_id for held in self._firewall.held()]:
            raise _Refused(f"no held call has the id {_show(call_id)}")
        return self._firewall, call_id

    def _approve(self, request: Mapping[str, Any]) -> dict[str, Any]:
        if self._gateway.closed_reason is not None:
            raise _Refused("the gateway is closed")
        if self._gateway.halted is not None:
            raise _Refused("the arm is halted; clear the halt first")
        firewall, call_id = self._call(request)
        message = (
            "approved: the agent may send this one command again, within a minute. It is held "
            "again if another rule applies to it by then"
        )
        self._write(request, done=True, result=message)
        if not firewall.confirm(call_id):  # only if the host program took it meanwhile
            raise _Refused("the call is no longer held")
        return _answer(True, message)

    def _deny(self, request: Mapping[str, Any]) -> dict[str, Any]:
        firewall, call_id = self._call(request)
        message = "denied: this call can no longer be approved"
        self._write(request, done=True, result=message)
        if not firewall.deny(call_id):
            raise _Refused("the call is no longer held")
        return _answer(True, message)

    def _clear(self, request: Mapping[str, Any]) -> dict[str, Any]:
        halted = self._gateway.halted
        note = request.get("note")
        if halted is None:
            raise _Refused("there is no halt")
        if request.get("phrase") != CLEAR_PHRASE:
            raise _Refused(f"the confirmation was not {CLEAR_PHRASE!r}")
        if request.get("was") != halted:
            raise _Refused("the halt is not the one you were shown; look at the status again")
        if not isinstance(note, str) or not note.strip():
            raise _Refused("say who checked the arm and what was done")
        try:
            # Writes the `halt_cleared` entry, before anything changes.
            cleared = self._gateway.clear_halt_between_calls(note)
        except RuntimeError as exc:
            raise _Refused(str(exc)) from None
        if not cleared:
            raise _Refused("there is no halt")
        return _answer(True, "the halt is cleared")


def _answer(done: bool, message: str, **data: Any) -> dict[str, Any]:
    return {"done": done, "message": message, **data}
