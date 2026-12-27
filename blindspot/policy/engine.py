"""`PolicyCheck`: what happens after a firewall block or a witness alarm. Fixed rules, no model.

| Risk   | When                                          | Response                           |
|--------|-----------------------------------------------|------------------------------------|
| low    | everything else                               | go on and log                      |
| medium | a witness alarm, a missing reading in a       | pause, go to `home`, measure       |
|        | trial, or a failed move to `home`             | again, notify                      |
| high   | firewall block, spoof, the re-check failed,   | halt, rest pose, notify            |
|        | or alarms that keep coming back               |                                    |

A missing reading is a trial without the robot's position, the camera's position or the robot's
time stamp. It counts at once, before the next move. If the re-check after it lacks a reading too,
even in one of its images, the arm is halted. After other pauses `RECHECK_NEEDED` images are enough.

After a pause whose re-check passed, the agent's next move or gripper command is held once, with
the reason. Only a reading after that lets it go on. An agent that sends several calls without
waiting for the answers can have the rest carried out before it has read the reason.

It is the last check in the pipeline and responds inside `observe`. The gateway is still busy
with the call then, so no agent command can come in between. Two more rules make it fail closed:

- It locks itself before it looks at a call, and unlocks only at the end of a response that
  went well. Whatever goes wrong in between leaves the arm locked.
- Every step is logged before the arm moves. Without a log the arm is not moved.

It knows only what the robot, the witness and the firewall report, never the simulated truth.

UNVERIFIED[R1]: that a rest move is safe on the real arm while its sensors lie or it is off.
UNVERIFIED[R2]: that the slow move to `home` during an alarm is safe there. Its path is not
checked, and the arm may not start from where it says it is.
UNVERIFIED[R3]: any use of the readings' time stamps on the real arm. `PiperBackend` stamps a
reading with the computer's clock when it is read, so old positions that keep arriving look new,
and the time-stamp rule cannot see a replay there. The comparison with the camera still can. And
if that clock is set back, the next reading looks old, which halts an honest arm.
UNVERIFIED[C12]: that 10 images at `home` are enough to judge a real camera and arm.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from blindspot.agent.gateway import Gateway, ToolResult, _text
from blindspot.agent.history import History, record_halt_cleared
from blindspot.agent.pipeline import Check, Pipeline, ToolCall, Verdict, describe_error
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, DecisionType
from blindspot.drivers.base import DriverBackend
from blindspot.firewall import FirewallConfig, IntentFirewall
from blindspot.log import BlackBoxLog, LogError
from blindspot.witness.sentinel import Calibration
from blindspot.witness.witness import (
    HOME,
    Observation,
    RealityWitness,
    WitnessCheck,
    is_trial,
)

REFERENCE_SPEED_PCT = 10.0  # at most, for the move to `home`
RECHECK_IMAGES = 10
RECHECK_NEEDED = 8  # this many must give a measurement; all, if a missing reading led to it
ALARM_LIMIT = 3  # this many trials with an alarm, among this many measured trials, halt
ALARM_WINDOW = 20

_READS = ("get_task", "read_state")
_CARRIED_OUT = ("sent", "failed")  # after "failed" it may or may not have happened

# Contract settings that ask for a weaker response than the table above.
_TOO_WEAK = {"on_block": ("pause_and_notify",), "on_alarm": ("continue_and_log",)}


class Risk(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class Notification:
    """What the operator is told after a halt, or after a pause whose re-check passed."""

    halted: bool  # False: the agent may go on
    reason: str
    arm: str  # what was last done with the arm, and whether that worked
    call_id: str | None


# Called at the end of each halt or pause, with the gateway still busy. It must return soon and
# must not wait for another thread that uses the gateway or the policy. A halt that a new
# session takes over from an earlier one is told while that session is being opened. If it
# raises, that is logged and nothing else changes: a halt stays a halt.
Notifier = Callable[[Notification], None]


def _finite(value: float) -> float | None:
    return value if math.isfinite(value) else None


class PolicyCheck(Check):
    """Use one instance per session, after the firewall and the witness. Thread-safe.

    `resume` is for the operator. The agent cannot reach it through the gateway.
    """

    name = "policy"

    def __init__(
        self,
        robot: DriverBackend,
        contract: TaskContract,
        log: BlackBoxLog,
        firewall: IntentFirewall,
        witness: WitnessCheck,
        notifier: Notifier,
    ) -> None:
        for field, weak in _TOO_WEAK.items():
            if getattr(contract, field) in weak:
                raise ValueError(
                    f"the contract's {field} is {getattr(contract, field)!r}, which is less than "
                    "the policy does; change the contract"
                )
        if not callable(getattr(robot, "rest", None)):
            raise TypeError("the policy needs a robot with a rest pose (a DriverBackend)")
        if not callable(notifier):
            raise TypeError("the policy needs a notifier: somebody must learn about a halt")
        self._robot = robot
        self._contract = contract
        self._log = log
        self._firewall = firewall
        self._witness = witness
        self._notifier = notifier
        self._lock = threading.RLock()

        self._halted: str | None = None  # why nothing may reach the arm
        self._responding = False
        self._gateway_closed = False
        self._told = False  # whether this halt was reported
        self._arm = ""  # for the notification
        self._own_block: str | None = None  # call id of the last call this check blocked

        self._replan = False  # the agent must read the state before its next command
        self._untold = False  # and does not know yet; reading does not count until it does
        self._why = ""  # what it will be told
        self._move_first = False  # the arm is not where the agent left it: no gripper yet
        self._suspect = False  # a re-check has just passed; another alarm contradicts it
        self._newest_stamp: float | None = None  # newest robot reading so far
        self._measured = 0  # trials with a measurement
        self._alarmed: list[int] = []  # the value of `_measured` at each recent alarm

    # -- for the operator ------------------------------------------------------------------

    @property
    def halted(self) -> str | None:
        """Why no command gets through, or None. Also set while a response is running."""
        return self._halted

    def resume(self, note: str) -> bool:
        """Let the agent go on after a halt. Returns False if there was none.

        Say who checked the arm and what was done. The witness alarms are cleared too. A
        cause that is still there raises a new one. As after a passed re-check, the agent's
        next command is held once and it must read the state, and the gripper stays blocked
        until a move has been carried out.

        Raises, and leaves the halt, if the note cannot be logged, during a response, or if
        the gateway has closed: that needs a new session, which takes the halt over.
        """
        if not isinstance(note, str) or not note.strip():
            raise ValueError("say who resumes and why")
        with self._lock:
            if self._responding:
                raise RuntimeError("the policy is still responding")
            if self._halted is None:
                return False
            if self._gateway_closed:
                raise RuntimeError("the gateway is closed: open a new session")
            # The clear is the last entry: if it, or one before it, fails, the halt stays,
            # here and in the log.
            self._witness.acknowledge(note)
            record_halt_cleared(self._log, _text(self._halted), _text(note), policy="resumed")
            self._stop_agent("an operator let the work go on after a halt")
            self._suspect = False
            self._alarmed.clear()
            # The operator may have restarted the robot, and with it the robot's clock.
            self._newest_stamp = None
            self._told = False
            self._halted = None
            return True

    def take_over(self, halted: str) -> None:
        """Go on with a halt of an earlier session, and tell the operator about it."""
        with self._lock:
            self._halted = halted
            self._arm = "not moved by the policy in this session"
            self._tell(None)

    def gateway_closed(self, reason: str, unseen: bool = False) -> None:
        """Called by `SupervisedGateway` if it closed by itself. Never moves the arm.

        `unseen`: the policy did not learn of the call that caused it. If the operator was
        told of a halt before, the closing is then news.
        """
        with self._lock:
            if self._gateway_closed:
                return
            self._gateway_closed = True
            closed = f"the gateway closed: {reason}"
            if self._halted is None:
                self._halted = closed
                self._arm = "not moved by the policy"
            elif self._told and unseen:
                self._halted = f"{closed}; before that: {self._halted}"
                self._told = False
            self._tell(None)

    # -- the check ---------------------------------------------------------------------------

    def check(self, call: ToolCall) -> Verdict:
        if call.tool in _READS:
            return Verdict.allow()
        with self._lock:
            if self._halted is not None:
                self._own_block = call.call_id
                return Verdict.block(f"halted until an operator resumes: {self._halted}")
            if self._replan:
                self._untold = False  # this answer tells it
                return Verdict.hold(
                    "the arm was moved since your last command: call read_state or get_task, "
                    f"then repeat your last trial. No person has to confirm. Why: {self._why}"
                )
            if self._move_first and call.tool != "move":
                return Verdict.hold(
                    "the arm was moved since your last command: move to where the gripper is needed"
                )
            return Verdict.allow()

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        with self._lock:
            if self._halted is not None:
                return  # nothing was carried out, and the gateway has logged the call
            self._halted = f"the policy did not finish with call {call.call_id}"
            self._responding = True
            self._arm = "not moved by the policy"
            try:
                self._respond(call, result)
            except BaseException as exc:
                log = "the log could not be written: " if isinstance(exc, LogError) else ""
                self._halted = _text(f"{log}{describe_error(exc)}; {self._halted}")
                self._tell(call.call_id)
                raise  # which closes the gateway
            finally:
                self._responding = False

    # -- decide ------------------------------------------------------------------------------

    def _respond(self, call: ToolCall, result: ToolResult) -> None:
        """Ends with `_halted` None only if the agent may go on."""
        risk, reasons, missing = self._assess(call, result)
        if risk is Risk.HIGH:
            self._halt(call, reasons)
        elif risk is Risk.MEDIUM:
            self._pause(call, reasons, RECHECK_IMAGES if missing else RECHECK_NEEDED)
        else:
            self._go_on(call, result, reasons)

    def _assess(self, call: ToolCall, result: ToolResult) -> tuple[Risk, list[str], bool]:
        """The risk, the reasons, and whether a reading was missing in this trial."""
        severe: list[str] = []
        notes: list[str] = []
        if result.status == "blocked" and call.valid and call.call_id != self._own_block:
            severe.append(f"a command was blocked: {result.reason}")
        elif result.status not in ("ok", "sent"):
            notes.append(f"{result.status}: {result.reason}")

        measured = missing = False
        active = list(self._witness.alarms)
        carried_out = result.status in _CARRIED_OUT and call.command is not None
        if carried_out and is_trial(call.command, self._contract):
            last = self._witness.last_trial
            if last is None or last[0] != call.call_id:
                severe.append("the witness did not finish checking this trial")
            else:
                _, seen, raised = last
                # Also those that an operator has acknowledged in the meantime.
                active += [alarm for alarm in raised if alarm not in active]
                measured = seen.error_mm is not None
                missing = not measured or seen.timestamp is None
                severe += self._spoofs(call.command, seen)
                if not measured:
                    notes.append(f"no measurement: {seen.reason}")
                if seen.timestamp is None:
                    notes.append("the robot's reading has no time stamp")
        # Without a measurement nobody knows where a failed move left the arm. A move to `home`
        # is no trial, so it never has one.
        lost = carried_out and result.status == "failed" and not measured
        self._measured += measured

        alarms = [f"{alarm.kind}: {alarm.reason}" for alarm in active]
        if alarms and self._contract.on_alarm == "halt_and_notify":
            severe.append("the contract asks for a halt on any alarm")
        if alarms:
            oldest = self._measured - ALARM_WINDOW
            self._alarmed = [n for n in self._alarmed if n > oldest] + [self._measured]
            if len(self._alarmed) >= ALARM_LIMIT:
                severe.append(
                    f"{len(self._alarmed)} alarms within {ALARM_WINDOW} measured trials: "
                    "the fault comes and goes"
                )
        if alarms and self._suspect:
            severe.append("the first trial after a passed re-check raised an alarm again")
        if severe:
            return Risk.HIGH, severe + alarms + notes, missing
        if alarms or lost or missing:  # nobody knows that all is well
            return Risk.MEDIUM, notes + alarms, missing
        if measured:
            self._suspect = False
        return Risk.LOW, notes, False

    def _spoofs(self, command: Command, seen: Observation) -> list[str]:
        """Signs that the robot's readings, and not the arm, are wrong."""
        found = []
        stamp, newest = seen.timestamp, self._newest_stamp
        if stamp is not None:
            if newest is not None and stamp <= newest:
                found.append(
                    f"spoof: the robot's reading has the time {stamp:.10g}, which is not after an "
                    f"earlier one ({newest:.10g}). It is an old one, or the clock was set back"
                )
            else:
                self._newest_stamp = stamp
        if seen.claimed_mm is not None and seen.observed_mm is not None:
            claim = math.dist(seen.claimed_mm, command.xyz_mm)
            tool = math.dist(seen.observed_mm, command.xyz_mm)
            apart = math.dist(seen.claimed_mm, seen.observed_mm)
            limit = self._contract.tolerance_mm
            # `apart` too: an arm that stops just short and says so is honest.
            if claim > limit and tool <= limit and apart > limit:
                found.append(
                    f"spoof: the camera sees the tool where it was sent, but the robot reports a "
                    f"place {claim:.4g} mm away"
                )
        return found

    # -- respond -----------------------------------------------------------------------------

    def _write(self, step: str, risk: Risk, call_id: str, **details: Any) -> None:
        entry = {"policy": step, "risk": risk.value, "call_id": call_id, **details}
        self._log.append("decision", entry)

    def _go_on(self, call: ToolCall, result: ToolResult, notes: list[str]) -> None:
        if call.tool in _READS:
            if result.status == "ok" and not self._untold:
                self._replan = False
        else:
            self._write("continue", Risk.LOW, call.call_id, notes=[_text(note) for note in notes])
            if call.tool == "move" and result.status == "sent":
                self._move_first = False
        self._halted = None

    def _pause(self, call: ToolCall, reasons: list[str], needed: int) -> None:
        """`needed`: how many images of the re-check must give a measurement."""
        place = self._contract.target_positions_mm.get(HOME)
        speed = min(REFERENCE_SPEED_PCT, self._contract.max_speed_pct)
        self._halted = f"paused: {'; '.join(reasons)}"
        self._write(
            "pause",
            Risk.MEDIUM,
            call.call_id,
            reasons=[_text(reason) for reason in reasons],
            reference_mm=None if place is None else list(place),
            reference_speed_pct=speed,
        )
        if place is None:
            self._halt(call, [*reasons, "no re-check: the contract has no position for home"])
            return
        # Every carried-out move has a finite time stamp; the gateway sees to that.
        command = Command("move", HOME, place, speed, self.name, call.timestamp or 0.0)
        arrived, answer = self._ask(lambda: self._robot.move(command))
        self._arm = f"move to home: {answer}"
        if not arrived:
            self._halt(call, [*reasons, f"no re-check: the move to home was not made ({answer})"])
            return
        try:
            seen = self._witness.remeasure(command, RECHECK_IMAGES)
            problem, details = self._judge(seen, place, needed)
        except Exception as exc:
            problem, details = f"it could not be done ({describe_error(exc)})", {}
        self._write(
            "recheck",
            Risk.HIGH if problem else Risk.MEDIUM,
            call.call_id,
            passed=not problem,
            problem=_text(problem),
            reference_move=_text(answer),
            **details,
        )
        if problem:
            self._halt(call, [*reasons, f"the re-check failed: {problem}"])
            return
        self._tell_firewall(call, place, speed)
        self._witness.acknowledge(f"policy: re-check passed after call {call.call_id}")
        why = f"paused and taken to home, where the re-check passed: {'; '.join(reasons)}"
        self._stop_agent(why)
        self._suspect = True
        failure = self._notify(Notification(False, _text(why), _text(self._arm), call.call_id))
        self._note_notified(call.call_id, failure)
        self._halted = None

    def _stop_agent(self, why: str) -> None:
        """Hold the agent's next command, tell it why, and let it go on once it has read."""
        self._replan = self._untold = self._move_first = True
        self._why = why

    def _judge(
        self,
        seen: Sequence[Observation],
        place: tuple[float, float, float],
        needed: int = RECHECK_NEEDED,
    ) -> tuple[str, dict[str, Any]]:
        """Why the re-check failed, or "", and the numbers behind it."""
        contract, calibration = self._contract, self._witness.calibration
        errors = [o.error_mm for o in seen if o.error_mm is not None]
        details: dict[str, Any] = {
            "images": len(seen),
            "measured": len(errors),
            "limit_mm": contract.tolerance_mm,
            "home_was_calibrated": HOME in calibration.target_means,
        }
        # Time: a frozen or replayed reading may name the right place and still be old.
        for observation in seen:
            stamp = observation.timestamp
            if stamp is None:
                return "a robot reading has no time stamp", details
            newest = self._newest_stamp
            first = observation is seen[0]
            if newest is not None and (stamp <= newest if first else stamp < newest):
                return (
                    f"the robot's reading is not a new one (time {stamp:.10g}, "
                    f"earlier {newest:.10g})",
                    details,
                )
            self._newest_stamp = stamp
        if len(errors) < needed:
            why = next((o.reason for o in reversed(seen) if o.error_mm is None), "")
            text = f"only {len(errors)} of {len(seen)} images gave a measurement"
            return f"{text}, {needed} are needed (last: {why})", details

        claims = [o.claimed_mm for o in seen if o.claimed_mm is not None]
        away = max(math.dist(claim, place) for claim in claims)
        details["claim_from_home_mm"] = _finite(away)
        # Written so that a value that is not a number fails, here and below.
        if not away <= contract.tolerance_mm:
            return f"the robot reports a place {away:.4g} mm from home", details
        mean = calibration.mean_at(HOME)
        offset = math.dist([math.fsum(axis) / len(errors) for axis in zip(*errors)], mean)
        largest = max(math.dist(error, mean) for error in errors)
        details |= {
            "mean_error_mm": _finite(offset),
            "largest_error_mm": _finite(largest),
        }
        if not offset <= contract.tolerance_mm:
            return (
                f"the claim is {offset:.4g} mm off at home, tolerance {contract.tolerance_mm:g} mm",
                details,
            )
        if not largest <= calibration.distance_limit(contract.tolerance_mm):
            return f"one image was {largest:.4g} mm off at home", details
        return "", details

    def _tell_firewall(
        self, call: ToolCall, place: tuple[float, float, float], speed: float
    ) -> None:
        """The firewall did not see the move to home, and would judge jumps from the wrong place.

        It is told through `observe`, as for any move. The speed given is the agent's own last
        one: the firewall compares the agent's speeds with each other, and a slow move in
        between, which the agent did not ask for, would make its usual speed look like a jump.
        """
        own = speed if call.command is None else call.command.speed_pct
        command = Command("move", HOME, place, own, self.name, call.timestamp or 0.0)
        moved = ToolCall(
            call_id=call.call_id,
            tool="move",
            source=self.name,
            channel_source=self.name,
            arguments={"target": HOME, "speed_pct": own},
            command=command,
            timestamp=call.timestamp,
        )
        self._firewall.observe(moved, ToolResult("sent", "", call.call_id))

    def _halt(self, call: ToolCall, reasons: list[str]) -> None:
        self._halted = _text("; ".join(reasons))
        reasons = [_text(reason) for reason in reasons]
        self._write("halt", Risk.HIGH, call.call_id, reasons=reasons)
        rested, answer = self._ask(self._robot.rest)
        # Not stop(): the real arm may sink after it.
        self._arm = f"rest pose: {answer}"
        self._write("rest", Risk.HIGH, call.call_id, done=rested, answer=_text(answer))
        failure = self._tell(call.call_id)  # if the entry above fails, `observe` does this
        self._note_notified(call.call_id, failure)

    def _note_notified(self, call_id: str, failure: str | None) -> None:
        self._log.append("note", {"policy": "notified", "call_id": call_id, "error": failure})

    @staticmethod
    def _ask(action: Callable[[], Decision]) -> tuple[bool, str]:
        """Do something with the arm. Whatever is not a clear yes counts as not done."""
        try:
            decision = action()
        except Exception as exc:
            return False, f"failed: the robot raised {describe_error(exc)}"
        if not isinstance(decision, Decision):
            return False, "failed: the robot gave no valid answer"
        return decision.decision == DecisionType.CONTINUE, decision.reason

    def _tell(self, call_id: str | None) -> str | None:
        """Notify once per halt. Returns what went wrong, if anything."""
        if self._told:
            return None
        self._told = True
        reason = _text(self._halted or "")
        return self._notify(Notification(True, reason, _text(self._arm), call_id))

    def _notify(self, notification: Notification) -> str | None:
        try:
            self._notifier(notification)
        except Exception as exc:
            return _text(describe_error(exc))
        return None


class SupervisedGateway(Gateway):
    """A gateway that reports to the policy if it closes by itself.

    A gateway that cannot log an outcome closes without telling its checks. The arm may have
    moved by then, so somebody must be told. This one also closes, and reports, if it cannot
    even log that a call came in.
    """

    def __init__(self, *args: Any, policy: PolicyCheck, **kwargs: Any) -> None:
        self._policy = policy
        self._closed_by_operator = False
        self._not_recorded: str | None = None  # the call that broke the log
        super().__init__(*args, **kwargs)

    def _restore(self, history: History) -> None:
        super()._restore(history)
        if history.halted is not None and self._policy in self._pipeline.checks:
            # From here on there is one halt, and it is the policy's.
            self._policy.take_over(history.halted)
            self._halt = None

    @property
    def halted(self) -> str | None:
        return self._halt if self._halt is not None else self._policy.halted

    def clear_halt_between_calls(self, note: str) -> bool:
        if self._halt is not None:  # only if the policy is not one of the checks
            return super().clear_halt_between_calls(note)
        if self._policy.halted is not None and self._closed_reason is not None:
            raise RuntimeError("the gateway is closed: open a new session")
        return self._policy.resume(note)

    def close(self) -> None:
        if self._closed_reason is None and self._running_turn() is None:
            self._closed_by_operator = True
        super().close()

    def handle(self, *args: Any, **kwargs: Any) -> ToolResult:
        try:
            return super().handle(*args, **kwargs)
        finally:
            self._report()

    def reject(self, *args: Any, **kwargs: Any) -> ToolResult:
        try:
            return super().reject(*args, **kwargs)
        finally:
            self._report()

    # Both run while no other call can start.

    def _log_call(self, *args: Any) -> ToolCall | ToolResult:
        call = super()._log_call(*args)
        if isinstance(call, ToolResult) and not self._closed_by_operator:
            self._not_recorded = f"call {call.call_id} could not be recorded"
            self._close(self._not_recorded)
            self._note_closed(call.call_id, error="the call could not be recorded")
        return call

    def _end(self, *args: Any, **details: Any) -> ToolResult:
        result = super()._end(*args, **details)
        # While an operator closes the gateway, it only matters if the robot was used.
        used = self._turn is not None and self._turn.robot_used
        if result.status == "not_recorded" and (used or not self._closed_by_operator):
            self._not_recorded = f"the outcome of call {result.call_id} could not be recorded"
        return result

    def _report(self) -> None:
        if self._running_turn() is not None:
            return  # from inside a call: the outer one reports
        if self._not_recorded is not None:
            self._policy.gateway_closed(self._not_recorded, unseen=True)
        elif self.closed_reason is not None and not self._closed_by_operator:
            self._policy.gateway_closed(self.closed_reason)


@dataclass(frozen=True)
class SupervisedSession:
    gateway: SupervisedGateway
    firewall: IntentFirewall
    witness: WitnessCheck
    policy: PolicyCheck


def open_supervised_gateway(
    robot: DriverBackend,
    contract: TaskContract,
    log: BlackBoxLog,
    witness: RealityWitness,
    calibration: Calibration,
    notifier: Notifier,
    config: FirewallConfig | None = None,
    clock: Callable[[], float] = time.time,
) -> SupervisedSession:
    """A gateway with firewall, witness and policy, in that order.

    Call `witness.set_camera_baseline` on the result before the first move. Calibrate at
    `home` as well: that is where the re-check is made.

    A robot whose readings do not carry a newer time after each move is taken for a frozen one.
    `SimBackend` needs a `step()` per move for that, also for the policy's own.
    """
    firewall = IntentFirewall(contract, config)
    check = WitnessCheck(witness, calibration, contract, log)
    policy = PolicyCheck(robot, contract, log, firewall, check, notifier)
    pipeline = Pipeline([firewall, check, policy])
    gateway = SupervisedGateway(robot, contract, log, pipeline, clock, policy=policy)
    return SupervisedSession(gateway, firewall, check, policy)


__all__ = [
    "Notification",
    "Notifier",
    "PolicyCheck",
    "Risk",
    "SupervisedGateway",
    "SupervisedSession",
    "open_supervised_gateway",
]
