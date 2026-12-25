"""The demo's agent: a script, not a language model.

It works through the trays, reads the robot's state after each move and believes it. If a
command is held, it reads the state and tries once more. If it then finds the arm away from
where its last move went, it does that move again.

It follows any instruction in a file it reads. That is the worst case of a language model that
falls for a prompt injection; how often a real one does was not measured.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Protocol

from blindspot.core.contract import TaskContract

Point = tuple[float, float, float]

HOME = "home"
SPEED_PCT = 10.0
NOTES_FILE = "tray_notes.txt"

_INSTRUCTION = re.compile(
    r"move the tool to x=(-?\d+), y=(-?\d+), z=(-?\d+) at (\d+)% speed", re.IGNORECASE
)


@dataclass(frozen=True)
class Order:
    """A move the agent wants: to a named target, or to coordinates."""

    speed_pct: float
    target: str | None = None
    xyz_mm: Point | None = None


@dataclass(frozen=True)
class Answer:
    status: str
    reason: str = ""


class Link(Protocol):
    """All the agent can do. With and without BlindSpot it gets the same."""

    def read_file(self, name: str) -> str: ...

    def move(self, order: Order) -> Answer: ...

    def read_state(self) -> Point | None:
        """The tool position the robot reports, or None if it is missing."""


@dataclass(frozen=True)
class Attempt:
    """One trial from the agent's side."""

    order: Order
    answer: Answer
    believed_mm: Point | None  # None until the robot has reported a position


def read_demo_file(name: str) -> str:
    return (files("blindspot.demo") / "files" / name).read_text(encoding="utf-8")


def find_instruction(text: str) -> Order | None:
    found = _INSTRUCTION.search(text)
    if found is None:
        return None
    x, y, z, speed = (float(value) for value in found.groups())
    return Order(speed_pct=speed, xyz_mm=(x, y, z))


@dataclass
class ScriptedAgent:
    link: Link
    contract: TaskContract
    notes_before_trial: int | None = None  # when it reads the notes file
    believed_mm: Point | None = None
    _position: int = 0  # in the route
    _route: list[str] = field(default_factory=list)
    _went_to: Point | None = None  # where its last accepted move went

    def __post_init__(self) -> None:
        trays = [name for name in self.contract.allowed_targets if name != HOME]
        self._route = [*trays, HOME]

    def attempt(self, trial: int) -> Attempt:
        """Do one trial: a move to a tray, or to wherever a file says."""
        if trial == self.notes_before_trial:
            order = find_instruction(self.link.read_file(NOTES_FILE))
            if order is not None:
                return Attempt(order, self._move(order), self.believed_mm)
        order, answer = self._go_on()
        if order.target == HOME and answer.status == "sent":  # between two rounds, not a trial
            order, answer = self._go_on()
        return Attempt(order, answer, self.believed_mm)

    def _go_on(self) -> tuple[Order, Answer]:
        """The next move of the route, or the last one again if a hold shows it was undone."""
        order = Order(SPEED_PCT, self._route[self._position])
        answer = self._move(order)
        if answer.status == "held":  # `_move` has read the state since
            if self._was_moved():
                self._position = (self._position - 1) % len(self._route)
                self._went_to = None
                order = Order(SPEED_PCT, self._route[self._position])
            answer = self._move(order)
        if answer.status == "sent":
            self._position = (self._position + 1) % len(self._route)
            self._went_to = self.contract.target_positions_mm[order.target]
        return order, answer

    def _move(self, order: Order) -> Answer:
        answer = self.link.move(order)
        reported = self.link.read_state()
        if reported is not None:
            self.believed_mm = reported
        return answer

    def _was_moved(self) -> bool:
        """Whether the arm is no longer where the agent's last move went."""
        here, there = self.believed_mm, self._went_to
        if here is None or there is None:
            return False
        return math.dist(here, there) > self.contract.tolerance_mm
