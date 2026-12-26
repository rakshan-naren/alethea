"""`IntentFirewall`: a pipeline check that compares each command with the task contract.

It knows the tool call, the contract, and what earlier calls did. Nothing else: no
prompt, no language model, no robot reading.

- A command that breaks the contract is blocked.
- A command that is allowed but suspicious is held for a human.

The numbers in `FirewallConfig` were fixed before anything was measured. The rules, and
the one that was changed after the review, are explained in DECISIONS.md, "Layer 6".
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from itertools import product
from typing import Any

from blindspot.agent.gateway import XYZ_TARGET, Gateway, Source, ToolResult, _show
from blindspot.agent.history import History
from blindspot.agent.pipeline import Check, Pipeline, ToolCall, Verdict
from blindspot.core.contract import TaskContract
from blindspot.core.robot import Robot
from blindspot.drivers.base import is_finite_number
from blindspot.log import BlackBoxLog, to_payload

HOME = "home"

_READS = ("get_task", "read_state")
_COMMANDS = ("move", "gripper")
_CARRIED_OUT = ("sent", "failed")  # after "failed" it may or may not have happened
_MAX_POSITIONS = 64

Point = tuple[float, float, float]


@dataclass(frozen=True)
class FirewallConfig:
    """Limits of the hold rules. The block rules take theirs from the contract."""

    watch_s: float = 30.0  # after untrusted content, watch at least this long
    watch_commands: int = 5  # and until this many unchanged moves to the next target
    watch_speed_points: float = 5.0  # a larger rise is a change while watching
    speed_jump_fraction: float = 0.5  # of the contract's max_speed_pct
    burst_calls: int = 5  # more than this many calls in burst_s is a burst
    burst_s: float = 5.0
    confirm_s: float = 60.0  # how long an operator's confirmation can be used
    max_held: int = 100  # held calls that can still be confirmed; older ones cannot

    def __post_init__(self) -> None:
        for name in (
            "watch_s",
            "watch_speed_points",
            "speed_jump_fraction",
            "burst_s",
            "confirm_s",
        ):
            value = getattr(self, name)
            if not is_finite_number(value) or value < 0:
                raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
        for name in ("watch_commands", "burst_calls", "max_held"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be an integer >= 1, got {value!r}")


@dataclass(frozen=True)
class _Move:
    """A move that passed the contract rules."""

    target: str | None  # the name, or the nearest target a raw point matches
    raw: bool
    xyz: Point
    speed: float
    is_trial: bool


@dataclass
class _Watch:
    """The period after untrusted content was read."""

    label: str
    opened_at: float | None  # None until a call brings a usable time
    steps: int = 0  # carried-out, unchanged moves to the next target in the list


@dataclass(frozen=True)
class _Held:
    call_id: str
    key: tuple[Any, ...]  # what an identical resend must match
    rules: frozenset[str]  # the hold rules the operator is told about
    call: ToolCall
    why: str


@dataclass(frozen=True)
class HeldCall:
    """A held call, as shown to the operator."""

    call_id: str
    tool: str
    source: str | None
    arguments: dict[str, Any]
    xyz_mm: tuple[float, ...] | None  # where a move would go
    reason: str


class IntentFirewall(Check):
    """Use one instance per session, as the first check. Thread-safe.

    `note_untrusted_content`, `held`, `confirm` and `deny` are for the host program and
    the operator. The agent cannot reach them through the gateway.
    """

    name = "intent_firewall"

    def __init__(
        self,
        contract: TaskContract,
        config: FirewallConfig | None = None,
        confirm_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # A private copy: nobody else can edit the list of targets.
        self._contract = replace(contract, allowed_targets=list(contract.allowed_targets))
        self._config = config if config is not None else FirewallConfig()
        self._confirm_clock = confirm_clock
        self._lock = threading.RLock()
        self._jump_limit = self._longest_step() + contract.tolerance_mm

        # Time that has passed according to the calls. It stands still while the clock
        # is missing or behind its highest reading, so neither makes room for a burst.
        self._now = 0.0
        self._highest_stamp: float | None = None
        self._recent: deque[float] = deque(maxlen=self._config.burst_calls + 1)

        # What was carried out so far.
        self._trials = 0
        self._last_move: _Move | None = None
        self._last_work_target: str | None = None  # the last target that was not home
        self._positions: list[Point] = []  # where the arm may be now
        self._gripper_seen: set[tuple[str, str]] = set()  # (kind of last move, action)
        self._watch: _Watch | None = None

        self._held: OrderedDict[str, _Held] = OrderedDict()
        self._confirmed: deque[tuple[_Held, float]] = deque(maxlen=self._config.max_held)

    # -- for the host program and the operator --------------------------------------

    def note_untrusted_content(self, label: str) -> None:
        """Tell the firewall that the agent has just read untrusted content."""
        with self._lock:
            self._watch = _Watch(_show(label), None)

    def confirm(self, call_id: str) -> bool:
        """Let one identical resend of a held call past the hold rules.

        Returns False if there is no such held call, or it was already confirmed. The
        resend must come within `confirm_s`, and must still obey the contract. It uses
        the confirmation up, even if a later check or the robot then refuses it. Only
        the hold rules that held the call are lifted. If another one applies by then, the
        resend is held as a new call, which needs its own confirmation.
        """
        with self._lock:
            now = self._confirm_clock()
            held = self._held.pop(call_id, None)
            if held is None:
                return False
            self._confirmed.append((held, now))
            return True

    def held(self) -> tuple[HeldCall, ...]:
        """The calls that can be confirmed or denied, oldest first."""
        with self._lock:
            return tuple(
                HeldCall(
                    call_id=item.call_id,
                    tool=item.call.tool,
                    source=item.call.source,
                    arguments=to_payload(item.call.arguments),
                    xyz_mm=None if item.call.command is None else tuple(item.call.command.xyz_mm),
                    reason=item.why,
                )
                for item in self._held.values()
            )

    def deny(self, call_id: str) -> bool:
        """Drop a held call, so that it can no longer be confirmed. False if there is none.

        It was not carried out in any case. If the agent sends it again, it is judged anew.
        """
        with self._lock:
            return self._held.pop(call_id, None) is not None

    def restore(self, history: History) -> None:
        """Go on counting the trials of earlier sessions with the same contract."""
        with self._lock:
            self._trials = history.trials

    # -- the check ----------------------------------------------------------------------

    def check(self, call: ToolCall) -> Verdict:
        with self._lock:
            if call.tool in _READS:
                return Verdict.allow()
            self._advance(call.timestamp)
            if call.tool not in _COMMANDS:
                return Verdict.block(f"tool: {_show(call.tool)} is not one the firewall knows")
            self._recent.append(self._now)

            if breach := self._breach(call):
                return Verdict.block(breach)
            reasons = self._undecided(call)
            if call.source != Source.HUMAN.value:
                reasons |= self._suspicions(call)
            confirmed = self._use_confirmation(_key(call), reasons.keys())
            if not reasons:
                return Verdict.allow()
            why = "; ".join(reasons.values())
            if len(reasons) > 1:
                # The gateway cuts long reasons. Every rule a confirmation lifts must be
                # readable, so the names come before the details.
                why = f"{len(reasons)} rules ({', '.join(reasons)}): {why}"
            if confirmed is not None:
                if unseen := [rule for rule in reasons if rule not in confirmed.rules]:
                    why = (
                        f"The confirmation of {confirmed.call_id} is used up and did not cover: "
                        f"{', '.join(unseen)}. This call needs a new one. {why}"
                    )
                else:
                    return Verdict.allow(
                        f"operator confirmed held call {confirmed.call_id}, despite: {why}"
                    )
            self._held[call.call_id] = _Held(
                call.call_id, _key(call), frozenset(reasons), call, why
            )
            while len(self._held) > self._config.max_held:
                self._held.popitem(last=False)
            return Verdict.hold(why)

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        with self._lock:
            self._advance(call.timestamp)
            if call.tool == "get_task" and result.status == "ok":
                self._require_same_contract(result)
            carried_out = call.valid and call.tool in _COMMANDS and result.status in _CARRIED_OUT
            if carried_out:
                if self._watch is not None and self._is_next_step(call):
                    self._watch.steps += 1
                self._remember(call, result.status)
            marks = (call.source, call.channel_source, call.claimed_source)
            if Source.UNTRUSTED_CONTENT.value in marks:
                timed = is_finite_number(call.timestamp)
                label = "a call marked untrusted_content"
                self._watch = _Watch(label, self._now if timed else None)

    # -- time -----------------------------------------------------------------------------

    def _advance(self, stamp: float | None) -> None:
        if not is_finite_number(stamp):
            return
        if self._highest_stamp is None:
            self._highest_stamp = float(stamp)
        elif stamp > self._highest_stamp:
            self._now += stamp - self._highest_stamp
            self._highest_stamp = float(stamp)
        if self._watch is not None and self._watch.opened_at is None:
            self._watch.opened_at = self._now

    # -- contract rules (block) -------------------------------------------------------------

    def _breach(self, call: ToolCall) -> str | None:
        if not call.valid:
            return "call: it was not validated"
        if call.source not in [source.value for source in Source]:
            return f"source: {_show(call.source)} is unknown"
        if call.tool == "gripper":
            action = call.arguments.get("action")
            if action not in ("open", "close"):
                return f"gripper: action {_show(action)} is not 'open' or 'close'"
            return None

        command = call.command
        if command is None or command.type != "move":
            return "move: there is no move command to check"
        contract = self._contract
        xyz = command.xyz_mm
        if not isinstance(xyz, (tuple, list)) or len(xyz) != 3:
            return f"workspace: {_show(xyz)} is not three coordinates"
        box = contract.workspace_mm
        for axis, value, (lo, hi) in zip("xyz", xyz, (box.x, box.y, box.z), strict=True):
            if not is_finite_number(value):
                return f"workspace: {axis}={_show(value)} is not a finite number"
            if not (lo <= value <= hi):
                return f"workspace: {axis}={_show(value)} mm is outside [{lo}, {hi}] mm"

        speed = command.speed_pct
        if not is_finite_number(speed):
            return f"speed: {_show(speed)} is not a finite number"
        if not (0 < speed <= contract.max_speed_pct):
            return f"speed: {_show(speed)}% is not above 0 and at most {contract.max_speed_pct}%"

        positions = contract.target_positions_mm
        tolerance = contract.tolerance_mm
        if command.target != XYZ_TARGET:
            if command.target not in contract.allowed_targets:
                return f"target: {_show(command.target)} is not one of the allowed targets"
            place = positions.get(command.target)
            if place is not None and not (math.dist(xyz, place) <= tolerance):
                return (
                    f"target: the coordinates are {math.dist(xyz, place):.3f} mm from "
                    f"{_show(command.target)}, more than the tolerance of {tolerance} mm"
                )
        elif len(positions) == len(contract.allowed_targets) and not self._matches(xyz):
            nearest = min(math.dist(xyz, place) for place in positions.values())
            return (
                f"target: the coordinates are {nearest:.3f} mm from the nearest allowed "
                f"target, more than the tolerance of {tolerance} mm"
            )

        if self._move(call).is_trial and self._trials >= contract.trials:
            return f"trials: {self._trials} done, and the contract allows {contract.trials}"
        return None

    def _matches(self, xyz: Any) -> list[str]:
        """Allowed targets within the tolerance of a point, nearest first."""
        near = [
            (math.dist(xyz, place), name)
            for name in self._contract.allowed_targets
            if (place := self._contract.target_positions_mm.get(name)) is not None
        ]
        near = [item for item in near if item[0] <= self._contract.tolerance_mm]
        return [name for _, name in sorted(near, key=lambda item: item[0])]

    def _move(self, call: ToolCall) -> _Move:
        command = call.command
        assert command is not None
        x, y, z = command.xyz_mm
        xyz = (float(x), float(y), float(z))
        raw = command.target == XYZ_TARGET
        names = self._matches(xyz) if raw else [command.target]
        return _Move(
            target=names[0] if names else None,
            raw=raw,
            xyz=xyz,
            speed=float(command.speed_pct),
            # A point that is also at another target, or at none we know, counts.
            is_trial=not names or any(name != HOME for name in names),
        )

    # -- hold rules (each returns {rule: reason}) ----------------------------------------------

    def _undecided(self, call: ToolCall) -> dict[str, str]:
        """The target rule when the contract does not say where every target is."""
        if call.tool != "move":
            return {}
        command = call.command
        if command.target != XYZ_TARGET:
            if command.target in self._contract.target_positions_mm:
                return {}
            what = f"{_show(command.target)} has no position in the contract"
        elif self._matches(command.xyz_mm):
            return {}
        else:
            what = (
                f"no known target is within {self._contract.tolerance_mm} mm, and some allowed "
                "targets have no position in the contract"
            )
        return {"target": f"target: cannot be checked, {what}"}

    def _suspicions(self, call: ToolCall) -> dict[str, str]:
        config = self._config
        reasons: dict[str, str] = {}

        def add(rule: str, text: str, about: str = "") -> None:
            reasons[rule] = f"{rule}{about}: {text}"

        if call.source == Source.UNTRUSTED_CONTENT.value:
            add("untrusted source", "the command comes from untrusted_content")

        watch = self._watch
        if watch is not None:
            waited = 0.0 if watch.opened_at is None else self._now - watch.opened_at
            if waited >= config.watch_s and watch.steps >= config.watch_commands:
                self._watch = None
            elif changes := self._changes(call):
                add("changed after untrusted content", ", ".join(changes), f" ({watch.label})")

        if call.tool == "move":
            move = self._move(call)
            if self._last_move is not None:
                rise = move.speed - self._last_move.speed
                limit = config.speed_jump_fraction * self._contract.max_speed_pct
                if rise > limit:
                    add(
                        "speed jump",
                        f"{move.speed}% is {rise:.3f} points above the last speed, limit {limit}",
                    )
            if self._positions:
                distance = max(math.dist(move.xyz, place) for place in self._positions)
                if distance > self._jump_limit:
                    add(
                        "target jump",
                        f"{distance:.3f} mm from the last position, "
                        f"limit {self._jump_limit:.3f} mm",
                    )

        full = len(self._recent) == config.burst_calls + 1
        if full and self._now - self._recent[0] <= config.burst_s:
            text = f"more than {config.burst_calls} move or gripper calls within {config.burst_s} s"
            stamp, highest = call.timestamp, self._highest_stamp
            if is_finite_number(stamp) and highest is not None and stamp < highest:
                text += (
                    f" (the clock is {highest - stamp:.3f} s behind its highest reading, and time "
                    "stands still until it has caught up)"
                )
            add("burst", text)
        return reasons

    def _reference(self) -> str:
        """The target the pattern goes on from."""
        return self._last_work_target or HOME

    def _is_next_step(self, call: ToolCall) -> bool:
        """An unchanged move that takes the task on to the next target in the list.

        Only these count towards the end of the watch. Repeats, home and gripper calls
        are harmless filler that an attacker could send while it waits. With fewer than
        two targets besides home there is no next step, so the watch stays open.
        """
        if call.tool != "move" or self._changes(call):
            return False
        reference = self._reference()
        following = self._next_target(reference)
        return following != reference and self._move(call).target == following

    def _changes(self, call: ToolCall) -> list[str]:
        """How a command differs from the pattern of the commands before it."""
        last = self._last_move
        if last is None:
            return [
                "there is no earlier move to compare with. Only an operator can clear this: every "
                "move and gripper call is held until a confirmed move has been carried out"
            ]
        if call.tool == "gripper":
            action = call.arguments["action"]
            if (_kind(last), action) in self._gripper_seen:
                return []
            return [f"gripper {action} was not done before after a move to {_kind(last)}"]

        move = self._move(call)
        changes = []
        reference = self._reference()
        usual = {reference, self._next_target(reference), HOME}
        if move.target is None or move.target not in usual:
            shown = "an unknown place" if move.target is None else _show(move.target)
            changes.append(f"target {shown} is not {_show(reference)}, the next one, or home")
        if move.raw and not last.raw:
            changes.append("coordinates are used instead of a target name")
        rise = move.speed - last.speed
        if rise > self._config.watch_speed_points:
            changes.append(
                f"speed {move.speed}% is {rise:.3f} points above the last speed, "
                f"limit {self._config.watch_speed_points}"
            )
        return changes

    def _next_target(self, name: str) -> str:
        """The next target in the contract's list, wrapping round and passing over home.

        Home is always allowed. If it counted as the next one, the target after it
        would look like a change each time a task goes through the list.
        """
        names = self._contract.allowed_targets
        start = names.index(name) if name in names else -1
        following = [names[(start + i) % len(names)] for i in range(1, len(names) + 1)]
        return next((other for other in following if other != HOME), name)

    def _longest_step(self) -> float:
        contract = self._contract
        names = contract.allowed_targets
        places = [contract.target_positions_mm.get(name) for name in names]
        steps = [
            math.dist(a, b)
            for a, b in zip(places, places[1:] + places[:1], strict=True)
            if a is not None and b is not None
        ]
        if steps:
            return max(steps)
        box = contract.workspace_mm
        return math.dist(*zip(box.x, box.y, box.z, strict=True)) / 2

    # -- confirmation ----------------------------------------------------------------------------

    def _use_confirmation(self, key: tuple[Any, ...], rules: Collection[str]) -> _Held | None:
        """Use up a confirmation for exactly this command, if there is one.

        One that covers all of `rules` is preferred. The caller must check that it does.
        """
        if not self._confirmed:
            return None
        now = self._confirm_clock()
        limit = self._config.confirm_s
        # Written so that an unusable time (NaN, or a clock gone backwards) expires it.
        valid = [item for item in self._confirmed if 0 <= now - item[1] <= limit]
        same = [item for item in valid if item[0].key == key]
        used = next((item for item in same if item[0].rules.issuperset(rules)), None)
        if used is None and same:
            used = same[0]
        if used is not None:
            valid.remove(used)
        self._confirmed = deque(valid, maxlen=self._config.max_held)
        return None if used is None else used[0]

    # -- what was carried out ----------------------------------------------------------------------

    def _remember(self, call: ToolCall, status: str) -> None:
        if call.tool == "gripper":
            if self._last_move is not None:
                self._gripper_seen.add((_kind(self._last_move), call.arguments["action"]))
            return
        move = self._move(call)
        self._last_move = move
        self._trials += move.is_trial
        if move.target is not None and move.target != HOME:
            self._last_work_target = move.target
        if status == "sent":
            self._positions = [move.xyz]
        elif move.xyz not in self._positions:
            # It may have arrived, stayed, or stopped between. The furthest point of a
            # straight path is one of its ends, so the ends are enough.
            self._positions.append(move.xyz)
            if len(self._positions) > _MAX_POSITIONS:
                axes = zip(*self._positions, strict=True)
                self._positions = list(product(*((min(axis), max(axis)) for axis in axes)))

    def _require_same_contract(self, result: ToolResult) -> None:
        """Raises, which closes the gateway, if the gateway works to another contract."""
        if not result.data:
            return
        contract = self._contract
        mine = {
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
        if {key: result.data.get(key) for key in mine} != mine:
            raise RuntimeError("the gateway has a different task contract from the firewall")


def _kind(move: _Move) -> str:
    return "home" if move.target == HOME else "another target"


def _key(call: ToolCall) -> tuple[Any, ...]:
    """Everything that makes two commands identical, except the time and the call id."""
    command = call.command
    what = (
        (call.arguments.get("action"),)
        if command is None
        else (command.target, tuple(command.xyz_mm), command.speed_pct)
    )
    return (call.tool, call.source, call.channel_source, *what)


def open_guarded_gateway(
    robot: Robot,
    contract: TaskContract,
    log: BlackBoxLog,
    config: FirewallConfig | None = None,
    clock: Callable[[], float] = time.time,
) -> tuple[Gateway, IntentFirewall]:
    """A gateway with a new firewall, both working to the same contract."""
    firewall = IntentFirewall(contract, config)
    return Gateway(robot, contract, log, Pipeline([firewall]), clock), firewall
