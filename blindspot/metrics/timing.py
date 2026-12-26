"""How much time BlindSpot adds to one command. Wall-clock time, so it differs on every run.

Three delays of the same commands, sent one after another through the full gateway:

1. decision: the time in the `check` of firewall, witness and policy.
2. before the arm moves: from the call until the robot gets the command, log on disk included.
3. whole call: from the call until the answer, less the robot's own time and less the time to get
   a picture. It includes working out the position in the picture after the move.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from blindspot.agent.gateway import Source
from blindspot.core.config import Config
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, RobotState
from blindspot.demo.runs import SimClock
from blindspot.drivers.sim_backend import SimBackend
from blindspot.firewall.experiment import percentiles
from blindspot.log import BlackBoxLog
from blindspot.metrics.model import Label, label_of
from blindspot.policy import SupervisedSession, open_supervised_gateway
from blindspot.witness.camera import Camera, SimCamera
from blindspot.witness.markers import SIM_LAYOUT, SIM_LENS, MarkerTracker
from blindspot.witness.sentinel import Calibration
from blindspot.witness.witness import AT_ONCE, RealityWitness

TARGET_MS = 5.0
CALL_S = 5.0  # simulated time between two commands, so that the firewall sees no burst
SPEED_PCT = 10.0

DECISION = "decision"
BEFORE_THE_ARM = "before the arm moves, log on disk included"
WHOLE_CALL = "whole call, without the robot's and the camera's own time"


def delay_class(ms: float, smallest: float = 1.0) -> float:
    """The smallest of 1, 10, 100, ... ms that is above `ms`, from `smallest` on."""
    limit = smallest
    while ms >= limit:
        limit *= 10
    return limit


class Stopwatch:
    """Adds up the time of the parts of one command, in seconds."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.checks = 0.0
        self.outside = 0.0  # the robot and the camera
        self.reached_robot: float | None = None  # when the robot got the command

    def watch_checks(self, session: SupervisedSession) -> None:
        for check in (session.firewall, session.witness, session.policy):
            check.check = self._timed(check.check)  # type: ignore[method-assign]

    def _timed(self, check: Callable[..., Any]) -> Callable[..., Any]:
        def timed(*args: Any) -> Any:
            start = time.perf_counter()
            try:
                return check(*args)
            finally:
                self.checks += time.perf_counter() - start

        return timed


class _Arm(SimBackend):
    def __init__(self, contract: TaskContract, watch: Stopwatch) -> None:
        super().__init__(contract=contract)
        self._watch = watch

    def move(self, command: Command) -> Decision:
        start = time.perf_counter()
        if self._watch.reached_robot is None:
            self._watch.reached_robot = start
        self.step()  # so that the readings get a new time
        decision = super().move(command)
        self._watch.outside += time.perf_counter() - start
        return decision

    def read_state(self) -> RobotState:
        start = time.perf_counter()
        state = super().read_state()
        self._watch.outside += time.perf_counter() - start
        return state


class _Pictures(Camera):
    """Draws the picture of each place once and then shows it again.

    Drawing takes longer than all else here, and a real camera does not do it.
    """

    def __init__(self, arm: _Arm, rng: np.random.Generator, watch: Stopwatch) -> None:
        self.lens = SIM_LENS
        self._arm, self._watch = arm, watch
        self._camera = SimCamera(arm.arm.get_true_position_mm, rng=rng)
        self._drawn: dict[tuple[float, ...], np.ndarray] = {}
        self.keep = False  # the pictures of the baseline must all be different

    def read(self) -> np.ndarray | None:
        start = time.perf_counter()
        place = self._arm.arm.get_true_position_mm()
        image = self._drawn.get(place)
        if image is None:
            image = self._camera.read()
            if self.keep:
                self._drawn[place] = image
        self._watch.outside += time.perf_counter() - start
        return image


@dataclass(frozen=True)
class Delays:
    """Milliseconds per command, for each of the three delays."""

    decision: tuple[float, ...]
    before_the_arm: tuple[float, ...]
    whole_call: tuple[float, ...]
    label: Label

    def summary(self) -> dict[str, Any]:
        rows = {
            DECISION: self.decision,
            BEFORE_THE_ARM: self.before_the_arm,
            WHOLE_CALL: self.whole_call,
        }
        return {
            "unit": "ms",
            "label": self.label.value,
            "target_for_the_decision": TARGET_MS,
            "delays": {name: _percentiles(values) for name, values in rows.items()},
        }


def _percentiles(values: Iterable[float]) -> dict[str, float | int | None]:
    values = list(values)
    if values:
        return percentiles(values)
    return {"calls": 0, "median": None, "p95": None, "p99": None, "max": None}


def p99(values: Iterable[float]) -> float | None:
    value = _percentiles(values)["p99"]
    return None if value is None else float(value)


def measure_delays(
    contract: TaskContract, calibration: Calibration, commands: int, seed: int, folder: Path
) -> Delays:
    """Send `commands` normal moves to the simulated arm. The log goes to `folder`."""
    endless = replace(contract, trials=commands + 1)
    names = list(endless.allowed_targets)
    clock, watch = SimClock(), Stopwatch()
    arm = _Arm(endless, watch)
    arm.connect()
    arm.enable()
    camera = _Pictures(arm, Config(seed).rng, watch)
    tracker = MarkerTracker(SIM_LENS, SIM_LAYOUT)
    witness = RealityWitness(arm, camera, tracker, endless, AT_ONCE)
    decision, before, whole = [], [], []
    with BlackBoxLog(folder / "timing.jsonl", clock, folder / "timing.anchor") as log:
        session = open_supervised_gateway(
            arm,
            endless,
            log,
            witness,
            calibration,
            lambda notification: None,
            clock=clock,
        )
        watch.watch_checks(session)
        with session.gateway as gateway:
            session.witness.set_camera_baseline("start of the timing")
            camera.keep = True
            for i in range(commands):
                clock.now += CALL_S
                move = {"target": names[i % len(names)], "speed_pct": SPEED_PCT}
                watch.reset()
                start = time.perf_counter()
                result = gateway.handle("move", move, Source.AGENT)
                end = time.perf_counter()
                if result.status != "sent" or watch.reached_robot is None or session.witness.alarms:
                    raise RuntimeError(f"a normal move was not carried out: {result.reason}")
                decision.append(watch.checks * 1000)
                before.append((watch.reached_robot - start) * 1000)
                whole.append((end - start - watch.outside) * 1000)
    return Delays(tuple(decision), tuple(before), tuple(whole), label_of(arm))


def timing_markdown(delays: Delays) -> str:
    """`metrics_timing.md`. The only one of the files that is different after every run."""
    summary = delays.summary()["delays"]
    lines = [
        "# Added delay per command, in milliseconds",
        "",
        f"**Label: {delays.label.value}.** Measured on one computer, with a simulated arm and "
        "ready-made pictures. These numbers differ from run to run and between computers. "
        '`metrics.md` therefore gives only classes, such as "under 10 ms".',
        "",
        "| Delay | Commands | Median | 95% are below | 99% are below | Longest | Label |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, row in summary.items():
        cells = [row[key] for key in ("calls", "median", "p95", "p99", "max")]
        shown = " | ".join("no data" if cell is None else str(cell) for cell in cells)
        lines.append(f"| {name} | {shown} | {delays.label.value} |")

    def compared(name: str) -> str:
        value = summary[name]["p99"]
        if value is None:
            return "no data"
        return f"{value} ms, {'under' if value < TARGET_MS else 'NOT under'} {TARGET_MS:g} ms"

    lines += [
        "",
        f"- **Decision**, 99% of commands: {compared(DECISION)}. This is the metric, with a target "
        f"of {TARGET_MS:g} ms. It is the time in the checks of firewall, witness and policy.",
        f"- **Before the arm moves**, 99% of commands: {compared(BEFORE_THE_ARM)}. No target was "
        "set for this one. It counts from the call until the robot gets the command. Each command "
        "is first written to the disk, and that time is included.",
        "- **Whole call:** until the agent has its answer. After a move to a tray it includes "
        "finding the tool in the picture. Not included: the robot's own time and the time to draw "
        "the picture, which a real camera does not do. A real camera and arm need time of their "
        "own, and that was not measured.",
    ]
    return "\n".join(lines) + "\n"
