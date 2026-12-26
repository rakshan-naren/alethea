"""The live robots behind the dashboard, and the actions its buttons perform.

No HTML here: `blindspot.dashboard.pages` displays what these objects return.

The mocked PiPER is the real `PiperBackend` on the fake SDK from
`tests/fake_piper.py`. `connect()` is never called on a PiPER backend without
that fake, so nothing here can open a CAN bus.
"""

from __future__ import annotations

import importlib.util
import math
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from blindspot.agent.gateway import Gateway, Source, ToolResult
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, RobotState
from blindspot.drivers import DriverBackend, SimBackend, make_robot
from blindspot.drivers.base import MIN_SPEED_PCT, effective_speed_cap
from blindspot.log import BlackBoxLog
from blindspot.sim.injectors import DEFAULT_RHO_MM, DriftInjector, SpoofInjector

REPO_ROOT = Path(__file__).resolve().parents[2]
FAKE_SDK_PATH = REPO_ROOT / "tests" / "fake_piper.py"

BACKENDS = ("sim", "piper")
STEPS = ("valid", "outside", "overspeed", "unknown")
SPOOF_MODES = ("replay", "stale", "missing")
FAULTS = ("drift", *SPOOF_MODES)
TRIALS_PER_RUN = 10

# Tool length given to the mocked PiPER. Not a measurement of anything.
MOCK_TOOL_LENGTH_MM = 100.0

_HISTORY = 20
_MAX_SAMPLES = 200

Point = tuple[float, float, float]


class DashboardError(RuntimeError):
    """The dashboard cannot start or perform an action. The message is for people."""


class LiveClock:
    """Real time, in the form `FakePiper` wants (`clock.now`)."""

    @property
    def now(self) -> float:
        return time.time()


def load_fake_sdk(path: Path = FAKE_SDK_PATH) -> ModuleType:
    """Import the fake SDK used by the Layer 3 tests from its file."""
    if not path.is_file():
        raise DashboardError(
            "the mocked PiPER needs tests/fake_piper.py, which was not found. Run the dashboard "
            "from a full checkout of the repository, installed with: pip install -e ."
        )
    spec = importlib.util.spec_from_file_location("blindspot_dashboard_fake_piper", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# -- the scripted commands, derived from the contract ------------------------------


def start_position(contract: TaskContract) -> Point:
    """The middle of the workspace. From outside it, moves are limited to 10% speed."""
    bounds = contract.workspace_mm
    return tuple((lo + hi) / 2 for lo, hi in (bounds.x, bounds.y, bounds.z))


def waypoints(contract: TaskContract) -> list[tuple[str, Point]]:
    """Named places to move to, or two made-up points if the contract places no names."""
    start = start_position(contract)
    named = [(n, xyz) for n, xyz in contract.target_positions_mm.items() if xyz != start]
    if named:
        return named
    bounds = contract.workspace_mm
    axes = (bounds.x, bounds.y, bounds.z)
    return [
        (contract.allowed_targets[0], tuple(lo + (hi - lo) * part for lo, hi in axes))
        for part in (0.25, 0.75)
    ]


def valid_speed(cap_pct: float) -> float:
    return float(max(MIN_SPEED_PCT, math.floor(cap_pct / 2)))


@dataclass(frozen=True)
class ScriptedStep:
    """One button of the console: what it sends, and through what."""

    name: str
    title: str
    target: str
    speed_pct: float
    xyz_mm: Point | None  # None: only the name is sent, through the Layer 5 gateway


def scripted_steps(contract: TaskContract, speed_cap_pct: float) -> dict[str, ScriptedStep]:
    """The four commands. They are built from the limits, never from an expected answer."""
    cap = effective_speed_cap(contract, speed_cap_pct)
    speed = valid_speed(cap)
    target, xyz = waypoints(contract)[0]
    lo, hi = contract.workspace_mm.x
    outside = (hi + (hi - lo) / 4, xyz[1], xyz[2])
    unknown = "unknown_tray"
    while unknown in contract.allowed_targets or unknown in contract.target_positions_mm:
        unknown += "_x"
    steps = (
        ScriptedStep("valid", "Valid move", target, speed, xyz),
        ScriptedStep("outside", "Move outside the workspace", target, speed, outside),
        ScriptedStep("overspeed", "Move above the speed cap", target, cap + 10, xyz),
        ScriptedStep("unknown", "Unknown target", unknown, speed, None),
    )
    return {step.name: step for step in steps}


@dataclass(frozen=True)
class CommandRecord:
    """A command that was run, with whatever came back."""

    number: int
    step: ScriptedStep
    handled_by: str
    result: Decision | ToolResult | Exception | Any
    before: RobotState
    after: RobotState
    sdk_calls: tuple[tuple[Any, ...], ...] | None  # None: this backend has no SDK


class Console:
    """Runs the scripted commands on one robot and keeps what was returned."""

    def __init__(self, robot: DriverBackend, contract: TaskContract, fake: Any = None) -> None:
        self.robot = robot
        self.contract = contract
        self.fake = fake
        self.history: deque[CommandRecord] = deque(maxlen=_HISTORY)
        self._count = 0

    @property
    def steps(self) -> dict[str, ScriptedStep]:
        return scripted_steps(self.contract, self.robot.speed_cap_pct)

    def run(self, name: str) -> CommandRecord:
        step = self.steps[name]
        before = self.robot.read_state()
        calls_before = len(self.fake.calls) if self.fake is not None else 0
        try:
            if step.xyz_mm is None:
                handled_by = "Layer 5 Gateway.handle()"
                result = self._through_gateway(step)
            else:
                handled_by = f"Layer 3 {type(self.robot).__name__}.move()"
                result = self.robot.move(
                    Command(
                        type="move",
                        target=step.target,
                        xyz_mm=step.xyz_mm,
                        speed_pct=step.speed_pct,
                        source="human",
                        timestamp=time.time(),
                    )
                )
        except Exception as exc:  # shown on the page as an error, whichever button it was
            result = exc
        self._count += 1
        record = CommandRecord(
            number=self._count,
            step=step,
            handled_by=handled_by,
            result=result,
            before=before,
            after=self.robot.read_state(),
            sdk_calls=None if self.fake is None else tuple(self.fake.calls[calls_before:]),
        )
        self.history.append(record)
        return record

    def _through_gateway(self, step: ScriptedStep) -> ToolResult:
        """Send the target by name through Layer 5. The drivers do not check names."""
        with (
            tempfile.TemporaryDirectory(prefix="blindspot-dashboard-") as folder,
            BlackBoxLog(Path(folder, "gateway.jsonl"), anchor=None) as log,
            Gateway(self.robot, self.contract, log) as gateway,
        ):
            return gateway.handle(
                "move", {"target": step.target, "speed_pct": step.speed_pct}, Source.HUMAN
            )


# -- fault injection --------------------------------------------------------------


@dataclass(frozen=True)
class Sample:
    """One reading: what the driver reported, next to the simulator's ground truth."""

    number: int
    event: str
    decision: Decision | None  # of the move made just before, if there was one
    reported: RobotState
    true_xyz_mm: Point
    sim_time: float
    spoof_flag: str | None

    @property
    def error_mm(self) -> float | None:
        """Distance between reported and true position. None if the report is missing."""
        if None in self.reported.tool_xyz_mm:
            return None
        return math.dist(self.reported.tool_xyz_mm, self.true_xyz_mm)


class FaultLab:
    """A SimBackend of its own, with the Layer 2 injectors behind switches."""

    def __init__(self, contract: TaskContract) -> None:
        self.contract = contract
        self.resets = -1
        self.reset()

    def reset(self) -> None:
        """Start again with a new SimBackend, no faults and no readings."""
        self.robot: SimBackend = make_robot(
            "sim",
            contract=self.contract,
            drift=DriftInjector(DEFAULT_RHO_MM, enabled=False),
            rest_position_mm=waypoints(self.contract)[0][1],
        )
        self.robot.connect()
        self.robot.enable()
        self.samples: deque[Sample] = deque(maxlen=_MAX_SAMPLES)
        self.resets += 1
        self._count = 0
        self._waypoint = 0
        self._read("start")

    @property
    def drift(self) -> DriftInjector:
        return self.robot.arm.drift

    def is_on(self, fault: str) -> bool:
        if fault == "drift":
            return self.drift.enabled
        spoof = self.robot.arm.spoof
        return spoof is not None and spoof.enabled and spoof.mode == fault

    def switch(self, fault: str, on: bool) -> None:
        """Switch one fault and take a reading.

        The arm has one spoof slot, so replay, stale and missing exclude each other.
        Switching one on starts a new injector, which begins recording then.
        """
        if self.is_on(fault) == on:
            return
        if fault == "drift":
            self.robot.set_injector_enabled("drift", on)
        else:
            if on:
                self.robot.arm.spoof = SpoofInjector(fault, enabled=False)
            self.robot.set_injector_enabled("spoof", on)
        self._read(f"{fault} switched {'on' if on else 'off'}")

    def run_trials(self, moving: bool, count: int = TRIALS_PER_RUN) -> None:
        """Each trial commands a move, lets one unit of simulated time pass, and reads."""
        places = waypoints(self.contract)
        speed = valid_speed(effective_speed_cap(self.contract, self.robot.speed_cap_pct))
        for _ in range(count):
            if moving:
                self._waypoint += 1
            name, xyz = places[self._waypoint % len(places)]
            command = Command("move", name, xyz, speed, "human", self.robot.arm.sim_time)
            decision = self.robot.move(command)
            self.robot.step()
            self._read(f"trial at {name}", decision)

    def _read(self, event: str, decision: Decision | None = None) -> None:
        reported = self.robot.read_state()
        self._count += 1
        self.samples.append(
            Sample(
                number=self._count,
                event=event,
                decision=decision,
                reported=reported,
                true_xyz_mm=self.robot.arm.get_true_position_mm(),
                sim_time=self.robot.arm.sim_time,
                spoof_flag=self.robot.consume_last_flag(),
            )
        )


# -- everything together ------------------------------------------------------------


@dataclass(frozen=True)
class HardwareAttempt:
    """What `make_robot("piper")` did without a mock. `error` is None if it did not fail."""

    error: Exception | None
    elapsed_s: float


class Session:
    """All state of one dashboard. Hold `lock` while using anything in it."""

    def __init__(self, contract: TaskContract, contract_name: str = "") -> None:
        self.lock = threading.RLock()
        self.contract = contract
        self.contract_name = contract_name
        self.selected = "sim"
        self.hardware_attempt: HardwareAttempt | None = None

        start = start_position(contract)
        fake = load_fake_sdk().FakePiper(LiveClock())
        # Tool pointing straight down, with its tip at the start position.
        fake.pose = [round(v * 1000) for v in start] + [180_000, 0, 0]
        fake.pose[2] += round(MOCK_TOOL_LENGTH_MM * 1000)
        self.fake = fake

        sim = make_robot("sim", contract=contract, rest_position_mm=start)
        piper = make_robot(
            "piper",
            contract=contract,
            can_name="mocked",
            sdk_factory=lambda name: fake,
            tool_length_mm=MOCK_TOOL_LENGTH_MM,
        )
        self.consoles = {
            "sim": Console(sim, contract),
            "piper": Console(piper, contract, fake),
        }
        try:
            for console in self.consoles.values():
                console.robot.connect()
                console.robot.enable()
            self.faults = FaultLab(contract)
        except BaseException:
            self.close()
            raise

    def robot(self, backend: str) -> DriverBackend:
        return self.consoles[backend].robot

    def try_without_mock(self) -> HardwareAttempt:
        """Ask for a real PiPER. Only looks for the CAN interface: never connects."""
        start = time.perf_counter()
        error: Exception | None = None
        try:
            make_robot("piper", contract=self.contract)
        except Exception as exc:
            error = exc
        self.hardware_attempt = HardwareAttempt(error, time.perf_counter() - start)
        return self.hardware_attempt

    def close(self) -> None:
        for console in self.consoles.values():
            console.robot.disconnect()
