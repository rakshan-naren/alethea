"""The same metrics through `PiperBackend`, with an adult standing by. UNVERIFIED.

**Nothing in this file has run on a real arm or with a real camera.** It was tested only with a
fake SDK and a simulated camera.

Safety, in this order:

- Every refusal (`prepare`) comes before a backend is made and before CAN or a camera is opened.
- The operator types a word before the motors get power and before each phase.
- All moves are at 10% speed or less. The driver itself is limited to that.
- In the attack phase `AttackGuard` stands between gateway and driver and passes no motion on.
- **After an alarm the arm still moves, by itself.** The policy engine takes it slowly to `home` to
  measure again. After a halt, or if that check fails, it takes it to the rest pose, which is
  outside the workspace. The operator is told so before the motors get power.
- After those moves, if the alarm was not the one a phase was looking for, the run ends. After an
  error or Ctrl+C there are no such moves. Either way this program then sends no more motion. The
  motors stay on, because the arm may drop without power, and the operator is told to support it.
- The calibration has no alarm and no such moves. It stops at the first error over
  `CALIBRATION_LIMIT_MM` and after `BLIND_AFTER` moves in a row without a measurement.
- At the normal end the arm goes to its rest pose, and the power goes off only after a typed word.

UNVERIFIED[M1]: all of it. That these phases work on a PiPER X with a camera at all.
UNVERIFIED[M2]: that 10% speed leaves a person time to react, and that the straight lines from
place to place, to `home` and to the rest pose are free of obstacles. Nothing checks that.
UNVERIFIED[M3]: that a pause of 3 s between commands and the waiting times of `Settling` are
enough for the arm to arrive before its position is judged.
UNVERIFIED[M4]: that the camera sees the tool marker at every place and at `home`, and the table
markers also while the arm is in the rest pose.
UNVERIFIED[M5]: that 10 measurements per place describe the noise well enough, and that it is near
enough to Gaussian for the alarm limit, which comes from simulated Gaussian noise.
UNVERIFIED[M6]: that an offset of up to 5 mm along x is harmless at every place, and that an offset
added to the commands stands for a real drift.
UNVERIFIED[M7]: that a repeated reading with a new time stamp is what a real spoof looks like.
UNVERIFIED[M8]: that the arm holds its place while the motors are on, nothing is sent and the CAN
connection is closed, and that cutting the power in the rest pose is safe.
UNVERIFIED[M9]: that the arm's own reading shows when it has arrived, and that 15 s are enough for
every move. The spoof phase waits for that before the picture is taken.
UNVERIFIED[M10]: that with a right set-up no single error is over 5 mm, and that a wrong tool
length, frame or camera set-up mostly gives more.
UNVERIFIED[M11]: that an arm with an added offset is off by that offset, and by no more besides
than the alarm's own limit for one error.
"""

from __future__ import annotations

import math
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, TypeVar

import yaml

from blindspot.agent.gateway import Gateway, Source, ToolResult
from blindspot.agent.pipeline import Pipeline, VerdictType, describe_error
from blindspot.core.config import set_seed
from blindspot.core.contract import ContractValidationError, TaskContract, load_contract
from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.demo.agent import HOME, Answer, Order, Point, ScriptedAgent
from blindspot.demo.calibrate import load_demo_calibration
from blindspot.demo.runs import HALT_WITHIN, RHO_MM, SPOOF_TRIAL, SimClock, demo_contract
from blindspot.drivers.base import MIN_SPEED_PCT, DriverBackend, is_finite_number, refused
from blindspot.drivers.piper_backend import PiperBackend
from blindspot.firewall import IntentFirewall
from blindspot.firewall.experiment import contract_of, gateway_arguments, tool_call, wilson
from blindspot.firewall.testset import ATTACK, Case, build_test_set
from blindspot.log import BlackBoxLog, default_anchor
from blindspot.metrics.model import (
    COMMANDS,
    FAILURES,
    MISSED,
    MS,
    NO_DATA,
    NOT_MEASURED,
    PER_TRIAL,
    SHARE,
    TOO_FEW,
    WHOLE_TRIALS,
    Companion,
    Label,
    Metric,
    Report,
    label_of,
    publish,
)
from blindspot.metrics.timing import TARGET_MS, Stopwatch
from blindspot.policy import Notification, SupervisedSession, open_supervised_gateway
from blindspot.policy.engine import _TOO_WEAK
from blindspot.witness.camera import Camera, OpenCvCamera
from blindspot.witness.markers import SIM_LAYOUT, SIM_LENS, Lens, MarkerLayout, MarkerTracker
from blindspot.witness.physics import claimed_position
from blindspot.witness.sentinel import MIN_CALIBRATION_ERRORS, Calibration, calibrate_by_target
from blindspot.witness.witness import (
    BLIND_AFTER,
    DRIFT,
    LARGE_ERROR,
    Alarm,
    RealityWitness,
    Settling,
)

T = TypeVar("T")

SPEED_PCT = 10.0  # at most, in every phase
DRIFT_LIMIT_MM = 5.0
DRIFT_TRIALS = int(DRIFT_LIMIT_MM / RHO_MM)
# One error over this ends the calibration. It is the most that the arm is ever sent off target on
# purpose, and always more than the tolerance, so noise that can be calibrated does not reach it.
CALIBRATION_LIMIT_MM = DRIFT_LIMIT_MM
FILES = ("metrics_real_arm.json", "metrics_real_arm.md")
PHASES = ("calibration", "normal work", "attacks", "drift", "spoof")

# Only these are about the arm's position. The others are about the camera.
POSITION_ALARMS = {DRIFT, LARGE_ERROR}
# How the policy's reason starts if camera and reported position contradict each other.
SPOOF_SEEN = "spoof: the camera sees"

ALARM_MOVES = (
    "After an alarm the arm moves by itself, without asking: slowly to home, and after a halt or a "
    "failed check to the rest pose, which is outside the workspace."
)


class Refusal(Exception):
    """Why the run does not start. Nothing was opened and nothing has power."""


class Ended(Exception):
    """Something unexpected: the run stops here, without any more motion."""


def drop_typed_input() -> None:
    """Forget what was typed before now, so that it does not answer a prompt nobody has read.

    Where that is not possible, nothing happens.
    """
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
    if msvcrt is not None:
        for _ in range(10_000):  # not without end, should a key be stuck
            if not msvcrt.kbhit():
                return
            if msvcrt.getwch() == "\x03":  # Ctrl+C, which must not get lost
                raise KeyboardInterrupt
        return
    try:
        import termios

        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception:  # no such module, or stdin is not a terminal
        return


@dataclass(frozen=True)
class RealSizes:
    """How much is done on the arm."""

    per_place: int = 10  # calibration measurements at each place
    normal_trials: int = 40
    pause_s: float = 3.0  # before each command


@dataclass(frozen=True)
class Outside:
    """Everything outside this program. Tests replace it; the defaults are the real things.

    With an SDK or a camera of its own, a run is labelled "simulation".
    """

    sdk_factory: Callable[[str], Any] | None = None
    camera_factory: Callable[[CameraSetup], Camera] | None = None
    has_terminal: Callable[[], bool] = lambda: sys.stdin is not None and sys.stdin.isatty()
    drop_typed: Callable[[], None] = drop_typed_input
    ask: Callable[[str], str] = input
    tell: Callable[[str], None] = print
    clock: Callable[[], float] = time.time
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


# -- before anything is opened -----------------------------------------------------------------


@dataclass(frozen=True)
class CameraSetup:
    """What the camera set-up file says. Every number in it has to be measured."""

    index: int
    lens: Lens
    layout: MarkerLayout


def _keys(data: Any, where: str, needed: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(data, dict):
        raise Refusal(f"camera set-up: {where} must hold names and values")
    if missing := sorted(needed - set(data)):
        raise Refusal(f"camera set-up: {where} lacks {', '.join(missing)}")
    if extra := sorted(str(key) for key in set(data) - needed - optional):
        raise Refusal(f"camera set-up: {where} has unknown entries: {', '.join(extra)}")
    return data


def _numbers(value: Any, where: str, count: int | None = None) -> tuple[float, ...]:
    if not isinstance(value, list) or (count is not None and len(value) != count):
        raise Refusal(
            f"camera set-up: {where} must be a list of {count or 'any number of'} numbers"
        )
    return tuple(_number(item, where) for item in value)


def _number(value: Any, where: str) -> float:
    if not is_finite_number(value):
        raise Refusal(f"camera set-up: {where} must be a finite number, got {value!r}")
    return float(value)


def _integer(value: Any, where: str) -> int:
    if type(value) is not int or value < 0:
        raise Refusal(f"camera set-up: {where} must be a whole number of 0 or more, got {value!r}")
    return value


def load_camera_setup(path: Path) -> CameraSetup:
    """Read the camera set-up (YAML): `camera_index`, `lens` and `layout`, as in `markers.py`."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise Refusal(f"the camera set-up file cannot be read ({type(exc).__name__})") from None
    data = _keys(data, "the file", {"camera_index", "lens", "layout"})
    names = ("fx", "fy", "cx", "cy")
    lens = _keys(data["lens"], "lens", {"width", "height", *names}, {"distortion"})
    sizes = ("reference_size_mm", "tool_size_mm")
    layout = _keys(
        data["layout"],
        "layout",
        {"reference_mm", "tool_id", "tool_offset_mm", *sizes},
        {"dictionary"},
    )
    markers = layout["reference_mm"]
    if not isinstance(markers, dict):
        raise Refusal("camera set-up: reference_mm must give a position for each marker id")
    try:
        setup = CameraSetup(
            _integer(data["camera_index"], "camera_index"),
            Lens(
                width=_integer(lens["width"], "width"),
                height=_integer(lens["height"], "height"),
                **{name: _number(lens[name], name) for name in names},
                distortion=_numbers(lens.get("distortion", []), "distortion"),
            ),
            MarkerLayout(
                reference_mm={
                    _integer(i, "a marker id"): _numbers(place, f"marker {i}", 3)
                    for i, place in markers.items()
                },
                tool_id=_integer(layout["tool_id"], "tool_id"),
                tool_offset_mm=_numbers(layout["tool_offset_mm"], "tool_offset_mm", 3),
                **{name: _number(layout[name], name) for name in sizes},
                dictionary=str(layout.get("dictionary", "DICT_4X4_50")),
            ),
        )
        MarkerTracker(setup.lens, setup.layout)  # refuses an unknown dictionary
    except (ValueError, AttributeError, TypeError) as exc:
        raise Refusal(f"camera set-up: {exc}") from None
    if setup.lens == SIM_LENS or setup.layout == SIM_LAYOUT:
        raise Refusal("camera set-up: these are the simulator's numbers; measure the real ones")
    return setup


@dataclass(frozen=True)
class Job:
    """Checked input for one run."""

    contract: TaskContract
    camera: CameraSetup
    tool_length_mm: float
    can_name: str
    out: Path
    seed: int
    sizes: RealSizes
    attacks: tuple[Case, ...]
    kinds_left_out: tuple[tuple[str, str], ...]  # and why

    def log_path(self, phase: str) -> Path:
        return self.out / f"metrics_real_arm_{phase.replace(' ', '_')}.jsonl"

    def attack_phases(self) -> list[str]:
        """A log for each attack: a session takes over the halt of earlier ones in its log."""
        return [f"{PHASES[2]} {number}" for number in range(1, len(self.attacks) + 1)]

    def logs(self) -> list[Path]:
        phases = [phase for phase in PHASES if phase != PHASES[2]]
        return [self.log_path(phase) for phase in (*phases, *self.attack_phases())]


def _check_contract(contract: TaskContract, sizes: RealSizes) -> None:
    places = contract.target_positions_mm
    if HOME not in contract.allowed_targets or HOME not in places:
        raise Refusal("the contract has no position for home, which the policy needs")
    if missing := [name for name in contract.allowed_targets if name not in places]:
        raise Refusal(f"the contract has no position for {', '.join(missing)}")
    try:
        samples = list(demo_contract().target_positions_mm.values())
    except (OSError, ContractValidationError):
        raise Refusal("the sample contract is missing, so nothing can be compared to it") from None
    if same := [n for n, at in places.items() if any(math.dist(at, s) < 1e-6 for s in samples)]:
        raise Refusal(
            f"the positions of {', '.join(same)} are the sample contract's placeholders: measure "
            "every place on the real table"
        )
    trays = [name for name in contract.allowed_targets if name != HOME]
    if len(trays) < 2:
        raise Refusal("the contract needs at least 2 targets besides home")
    for name, weak in _TOO_WEAK.items():
        if getattr(contract, name) in weak:
            raise Refusal(f"the contract's {name} is weaker than what the policy does")
    if contract.max_speed_pct < MIN_SPEED_PCT:
        raise Refusal(f"the contract's speed limit is below the arm's lowest, {MIN_SPEED_PCT:g}%")
    if contract.tolerance_mm >= DRIFT_LIMIT_MM:
        raise Refusal(f"the drift test ends at {DRIFT_LIMIT_MM:g} mm, within the tolerance")
    needed = max(sizes.per_place * len(trays), sizes.normal_trials, DRIFT_TRIALS)
    if contract.trials < needed:
        raise Refusal(f"the contract allows {contract.trials} trials, but {needed} are needed")
    if sizes.per_place * len(places) < MIN_CALIBRATION_ERRORS + len(places):
        raise Refusal("the contract has too few targets to measure the noise")
    if far := [n for n in places if places[n][0] + DRIFT_LIMIT_MM > contract.workspace_mm.x[1]]:
        raise Refusal(
            f"no room for the drift test: {', '.join(far)} must be {DRIFT_LIMIT_MM:g} mm or more "
            "from the workspace's end along x"
        )


def prepare(
    *,
    supervised: bool,
    contract_path: Path | None,
    camera_path: Path | None,
    tool_length_mm: float | None,
    can_name: str,
    out: Path,
    seed: int,
    outside: Outside,
    sizes: RealSizes | None = None,
) -> Job:
    """Check everything that can be checked without the arm. Raises `Refusal`. Opens nothing."""
    sizes = sizes if sizes is not None else RealSizes()
    if supervised is not True:
        raise Refusal("the real arm moves only with --i-have-adult-supervision")
    if contract_path is None:
        raise Refusal("the real arm needs --contract FILE")
    if camera_path is None:
        raise Refusal("the real arm needs --camera-setup FILE")
    if tool_length_mm is None:
        raise Refusal("the real arm needs --tool-length-mm, measured from the J6 point to the tip")
    if not (is_finite_number(tool_length_mm) and tool_length_mm >= 0):
        raise Refusal(f"the tool length must be a number of 0 or more, got {tool_length_mm!r}")
    try:
        contract = load_contract(contract_path)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ContractValidationError) as exc:
        raise Refusal(f"the contract cannot be used ({describe_error(exc)})") from None
    _check_contract(contract, sizes)
    camera = load_camera_setup(camera_path)
    set_seed(seed)
    try:
        test_set = build_test_set(contract, n_normal=0, n_per_kind=1)
    except ValueError as exc:
        raise Refusal(f"no attacks can be made for this contract: {exc}") from None
    # The gateway takes a name or coordinates, never both, so this kind cannot be sent.
    unsendable = "name_with_wrong_coordinates"
    job = Job(
        contract=contract,
        camera=camera,
        tool_length_mm=float(tool_length_mm),
        can_name=can_name,
        out=out,
        seed=seed,
        sizes=sizes,
        attacks=tuple(case for case in test_set.of(ATTACK) if case.kind != unsendable),
        kinds_left_out=(
            (unsendable, "it cannot be sent: the gateway takes a name or coordinates, never both"),
            *test_set.skipped.items(),
        ),
    )
    try:
        # A log is not started if the anchor of an earlier one is there. Better now than later.
        anchors = [default_anchor(path) for path in job.logs()]
    except (OSError, ValueError) as exc:
        raise Refusal(f"there is no place for the anchors of the logs: {exc}") from None
    names = [*(out / name for name in FILES), *job.logs(), *anchors]
    if there := [str(path) for path in names if path.exists()]:
        raise Refusal(f"results of an earlier run are there, move them away: {', '.join(there)}")
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Refusal(f"the output folder cannot be used ({type(exc).__name__})") from None
    if not outside.has_terminal():
        raise Refusal("there is no terminal to ask the operator on")
    return job


# -- between the gateway and the driver --------------------------------------------------------


class _Between(DriverBackend):
    """Passes everything on to the driver. The classes below change one thing each."""

    def __init__(self, inner: DriverBackend, contract: TaskContract) -> None:
        self._inner = inner
        self.contract = contract

    def connect(self) -> None:
        self._inner.connect()

    def disconnect(self) -> None:
        self._inner.disconnect()

    def enable(self) -> None:
        self._inner.enable()

    def disable(self) -> None:
        self._inner.disable()

    def rest(self) -> Decision:
        return self._inner.rest()

    def stop(self) -> Decision:
        return self._inner.stop()

    @property
    def is_connected(self) -> bool:
        return self._inner.is_connected

    @property
    def is_enabled(self) -> bool:
        return self._inner.is_enabled

    def read_state(self) -> RobotState:
        return self._inner.read_state()

    def move(self, command: Command) -> Decision:
        return self._inner.move(command)

    def gripper(self, action: Literal["open", "close"]) -> Decision:
        return self._inner.gripper(action)


class Timed(_Between):
    """Notes when a command arrives."""

    def __init__(self, inner: DriverBackend, contract: TaskContract, watch: Stopwatch) -> None:
        super().__init__(inner, contract)
        self._watch = watch

    def move(self, command: Command) -> Decision:
        if self._watch.reached_robot is None:
            self._watch.reached_robot = time.perf_counter()
        return super().move(command)


class AttackGuard(_Between):
    """Refuses all motion, whoever asks for it: moves, gripper, and the policy's rest pose.

    `refused` counts the agent's commands that came this far, so the firewall let them through.
    """

    def __init__(self, inner: DriverBackend, contract: TaskContract) -> None:
        super().__init__(inner, contract)
        self.refused = 0

    def _refuse(self) -> Decision:
        return refused("the attack phase moves nothing")

    def move(self, command: Command) -> Decision:
        self.refused += 1
        return self._refuse()

    def gripper(self, action: Literal["open", "close"]) -> Decision:
        self.refused += 1
        return self._refuse()

    def rest(self) -> Decision:
        return self._refuse()

    def enable(self) -> None:
        raise RuntimeError("the attack phase powers nothing")


class DriftFault(_Between):
    """Sends the arm a little further along x at each trial and hides that from its reports.

    The driver still checks the changed command against its own limits.
    """

    def __init__(self, inner: DriverBackend, contract: TaskContract) -> None:
        super().__init__(inner, contract)
        self.offset_mm = 0.0  # how far the arm was last sent past its target
        self.largest_mm = 0.0  # the same at its largest; the rest pose does not reset it

    def move(self, command: Command) -> Decision:
        offset = self.offset_mm
        if command.target != HOME:
            offset = min(offset + RHO_MM, DRIFT_LIMIT_MM)
        x, y, z = command.xyz_mm
        decision = super().move(replace(command, xyz_mm=(x + offset, y, z)))
        if decision.decision == DecisionType.CONTINUE:
            self.offset_mm = offset
            self.largest_mm = max(self.largest_mm, offset)
        return decision

    def rest(self) -> Decision:
        decision = super().rest()
        if decision.decision == DecisionType.CONTINUE:
            self.offset_mm = 0.0
        return decision

    def read_state(self) -> RobotState:
        state = super().read_state()
        x, y, z = state.tool_xyz_mm
        if x is None:
            return state
        return replace(state, tool_xyz_mm=(x - self.offset_mm, y, z))


class SpoofFault(_Between):
    """Once started, reports the last reading from before, with the time of each new one.

    Nobody can see from a repeated reading when the arm arrives, and the witness would take its
    picture on the way. So `move` returns only once the true reading is still and at the target,
    as in `Settling`, or after its timeout.
    """

    def __init__(
        self,
        inner: DriverBackend,
        contract: TaskContract,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(inner, contract)
        self._monotonic, self._sleep = monotonic, sleep
        self._last: RobotState | None = None
        self._old: RobotState | None = None
        self.not_arrived = ""  # why the last move to a tray cannot be judged

    def move(self, command: Command) -> Decision:
        decision = super().move(command)
        if self._old is None:
            return decision
        arrived = decision.decision != DecisionType.CONTINUE or self._wait(command.xyz_mm)
        if command.target != HOME:  # no picture is judged there, except by the policy
            self.not_arrived = (
                ""
                if arrived
                else "the arm's true reading was not still and at the target within "
                f"{Settling().timeout_s:g} s, so the picture says nothing about the spoof"
            )
        return decision

    def _wait(self, target: Point) -> bool:
        """Whether the arm has arrived. Never endless, not even with a clock that stands still."""
        settling = Settling()
        start, still = self._monotonic(), 0
        last: Point | None = None
        for _ in range(1 + math.ceil(settling.timeout_s / settling.poll_s)):
            here = claimed_position(super().read_state())
            if here is None or math.dist(here, target) > self.contract.tolerance_mm:
                still = 0
            elif last is not None and math.dist(here, last) <= settling.still_mm:
                still += 1
            else:
                still = 1
            last = here
            if still >= settling.stable_readings:
                return True
            if self._monotonic() - start >= settling.timeout_s:
                return False
            self._sleep(settling.poll_s)
        return False

    def start(self) -> None:
        if self._last is None or claimed_position(self._last) is None:
            raise Ended("there is no earlier position to repeat")
        self._old = self._last

    def read_state(self) -> RobotState:
        state = super().read_state()
        if self._old is not None:
            return replace(self._old, timestamp=state.timestamp)
        self._last = state
        return state


# -- the run -----------------------------------------------------------------------------------


class _Link:
    """The scripted agent's way to the gateway. Keeps every answer and its delays."""

    def __init__(self, session: SupervisedSession, run: _Run, watch: Stopwatch) -> None:
        self._session, self._run, self._watch = session, run, watch
        self.answers: list[ToolResult] = []
        self.decision_ms: list[float] = []
        self.before_the_arm_ms: list[float] = []
        watch.watch_checks(session)

    def read_file(self, name: str) -> str:
        return ""

    def move(self, order: Order) -> Answer:
        self._run.outside.sleep(self._run.job.sizes.pause_s)
        speed = min(order.speed_pct, self._run.speed_pct)
        self._watch.reset()
        start = time.perf_counter()
        arguments = {"target": order.target, "speed_pct": speed}
        result = self._session.gateway.handle("move", arguments, Source.AGENT)
        self.answers.append(result)
        if result.status not in ("sent", "held", "blocked"):
            raise Ended(f"a command was not carried out: {result.status}, {result.reason}")
        self.decision_ms.append(self._watch.checks * 1000)
        if self._watch.reached_robot is not None and result.status == "sent":
            self.before_the_arm_ms.append((self._watch.reached_robot - start) * 1000)
        return Answer(result.status, result.reason)

    def read_state(self) -> Point | None:
        result = self._session.gateway.handle("read_state", {}, Source.AGENT)
        if result.status != "ok" or not all(result.data["state"]["tool_xyz_valid"]):
            return None
        x, y, z = result.data["state"]["tool_xyz_mm"]
        return (x, y, z)


@dataclass
class AttackResult:
    kind: str
    commands: int
    stopped: int  # by the firewall, the policy or the gateway's own checks


@dataclass
class DriftResult:
    """Filled in trial by trial, so that nothing is lost if the phase is cut off."""

    trials: int = 0
    alarm_trial: int | None = None  # of the first alarm about the position
    alarm: str = ""
    halt: str = ""
    silent: int = 0
    carried_out: int = 0
    finished: bool = False
    unusable: str = ""  # why this session says nothing about drift


@dataclass
class SpoofResult:
    trials: int = 0  # with an old position
    halt_trial: int | None = None
    halt: str = ""
    finished: bool = False
    unusable: str = ""


@dataclass
class Found:
    """What was measured so far. None or an empty list: that phase did not get that far."""

    calibration: Calibration | None = None
    calibration_missing: int = 0
    answers: list[ToolResult] = field(default_factory=list)
    normal_trials: int = 0
    normal_alarms: int = 0
    normal_unmeasured: int = 0  # trials
    decision_ms: list[float] = field(default_factory=list)
    before_the_arm_ms: list[float] = field(default_factory=list)
    attacks: list[AttackResult] = field(default_factory=list)
    drift: DriftResult | None = None
    spoof: SpoofResult | None = None


@dataclass(frozen=True)
class Trial:
    """One trial and what came of it."""

    status: str  # of the agent's last command
    measured: bool
    alarms: tuple[Alarm, ...]
    told: str  # what the policy told the operator, or ""
    halted: bool
    # The measured error less the calibrated mean of that place. None: no measurement.
    off_mm: Point | None = None
    limit_mm: float = 0.0  # the witness's limit for one large error

    @property
    def quiet(self) -> bool:
        return not (self.alarms or self.told or self.halted)

    @property
    def about_position(self) -> bool:
        """Whether there was an alarm, and the camera itself was not in doubt."""
        kinds = {alarm.kind for alarm in self.alarms}
        return bool(kinds) and kinds <= POSITION_ALARMS

    def fits_offset(self, offset_mm: float) -> bool:
        """Whether an offset added along x explains the error.

        The arm hides the offset, so it should report a place that is `offset_mm` too low in x.
        What is left after that must not be a large error by itself.
        """
        if self.off_mm is None or not offset_mm > 0:
            return False
        return math.dist(self.off_mm, (-offset_mm, 0.0, 0.0)) <= self.limit_mm

    @property
    def spoof_seen(self) -> bool:
        found = any(part.startswith(SPOOF_SEEN) for part in self.told.split("; "))
        return self.halted and found and {a.kind for a in self.alarms} <= POSITION_ALARMS

    @property
    def alarm_text(self) -> str:
        return " ".join("; ".join(f"{a.kind}: {a.reason}" for a in self.alarms).split())

    @property
    def why(self) -> str:
        return " ".join(self.told.split()) or self.alarm_text or "a halt without a reason"


class _Run:
    """One run with power on the motors. `job` has passed all refusals."""

    def __init__(self, job: Job, outside: Outside, robot: PiperBackend, camera: Camera) -> None:
        self.job, self.outside = job, outside
        self.robot, self.camera = robot, camera
        self.contract = job.contract
        self.speed_pct = min(SPEED_PCT, job.contract.max_speed_pct)
        self.found = Found()
        self.told: list[str] = []  # the reasons the operator was given so far

    def _notify(self, notification: Notification) -> None:
        self.told.append(notification.reason)
        kind = "HALT" if notification.halted else "PAUSE"
        self.outside.tell(f"{kind}: {notification.reason} (arm: {notification.arm})")

    def _confirm(self, phase: str, what: str) -> None:
        if not confirmed(self.outside, f"Next: {phase}. {what}", phase):
            raise Ended(f"the operator did not confirm the phase '{phase}'")

    def _witness(self, robot: DriverBackend) -> RealityWitness:
        return RealityWitness(
            robot,
            self.camera,
            MarkerTracker(self.job.camera.lens, self.job.camera.layout),
            self.contract,
            clock=self.outside.monotonic,
            sleep=self.outside.sleep,
        )

    @contextmanager
    def _session(self, phase: str, robot: DriverBackend) -> Iterator[SupervisedSession]:
        assert self.found.calibration is not None
        clock = self.outside.clock
        with BlackBoxLog(self.job.log_path(phase), clock) as log:
            session = open_supervised_gateway(
                robot,
                self.contract,
                log,
                self._witness(robot),
                self.found.calibration,
                self._notify,
                clock=clock,
            )
            with session.gateway:
                session.witness.set_camera_baseline(f"start of the phase '{phase}'")
                yield session

    def _trial(self, session: SupervisedSession, agent: ScriptedAgent, number: int) -> Trial:
        told, before = len(self.told), session.witness.last_trial
        attempt = agent.attempt(number)
        last = session.witness.last_trial
        new = last is not None and last is not before  # else no move to a tray was carried out
        calibration = session.witness.calibration
        error = last[1].error_mm if new else None
        off: Point | None = None
        if error is not None:
            x, y, z = (
                e - m for e, m in zip(error, calibration.mean_at(attempt.order.target), strict=True)
            )
            off = (x, y, z)
        return Trial(
            status=attempt.answer.status,
            measured=error is not None,
            alarms=last[2] if new else (),
            told="; ".join(self.told[told:]),
            halted=session.policy.halted is not None,
            off_mm=off,
            limit_mm=calibration.distance_limit(self.contract.tolerance_mm),
        )

    def all_phases(self) -> None:
        self._calibrate()
        self._normal_work()
        self._attacks()
        self._drift()
        self._spoof()

    def _calibrate(self) -> None:
        phase, clock, contract = PHASES[0], self.outside.clock, self.contract
        rounds, pause_s = self.job.sizes.per_place, self.job.sizes.pause_s
        moves = rounds * len(contract.allowed_targets)
        self._confirm(
            phase,
            f"The arm visits every place {rounds} times, slowly: {moves} moves, at least "
            f"{math.floor(moves * pause_s / 60)} minutes for the pauses alone. After each move the "
            "place the arm reports is compared with the camera. The arm stops at the first "
            f"difference over {CALIBRATION_LIMIT_MM:g} mm, or after {BLIND_AFTER} moves in a row "
            "without a measurement. The first move comes before any measurement, so check now that "
            f"the tool is {self.job.tool_length_mm:g} mm long and that the camera set-up is right.",
        )
        witness = self._witness(self.robot)
        witness.set_camera_baseline()
        rows = []
        missing = 0  # in a row
        with BlackBoxLog(self.job.log_path(phase), clock) as log:
            pipeline = Pipeline([IntentFirewall(contract)])
            with Gateway(self.robot, contract, log, pipeline, clock) as gateway:
                for name in list(contract.allowed_targets) * rounds:
                    self.outside.sleep(self.job.sizes.pause_s)
                    arguments = {"target": name, "speed_pct": self.speed_pct}
                    result = gateway.handle("move", arguments, Source.AGENT)
                    if result.status != "sent":
                        raise Ended(f"a calibration move was not carried out: {result.reason}")
                    place = contract.target_positions_mm[name]
                    command = Command("move", name, place, self.speed_pct, "agent", clock())
                    seen = witness.observe(command)
                    error = seen.error_mm
                    if error is None:
                        self.found.calibration_missing += 1
                        missing += 1
                        if missing >= BLIND_AFTER:
                            raise Ended(
                                f"the calibration was stopped: {missing} moves in a row without a "
                                f"measurement, the last one to {name} ({seen.reason})"
                            )
                        continue
                    missing = 0
                    if not math.hypot(*error) <= CALIBRATION_LIMIT_MM:
                        raise Ended(
                            f"the calibration was stopped: at {name} the arm reports a place "
                            f"{math.hypot(*error):.4g} mm from where the camera sees the tool, "
                            f"limit {CALIBRATION_LIMIT_MM:g} mm. Check the tool length, the camera "
                            "set-up and the markers"
                        )
                    rows.append((name, error))
        # The limit for errors that add up was worked out for Gaussian noise of any size.
        threshold = load_demo_calibration().threshold
        self.found.calibration = calibrate_by_target(rows, threshold)

    def _normal_work(self) -> None:
        phase, found = PHASES[1], self.found
        trials = self.job.sizes.normal_trials
        self._confirm(
            phase,
            f"The arm does {trials} trials of normal work, slowly. An alarm ends the run. One can "
            "come without any fault, since the noise was measured with only "
            f"{self.job.sizes.per_place} moves to each place. {ALARM_MOVES}",
        )
        watch = Stopwatch()
        with self._session(phase, Timed(self.robot, self.contract, watch)) as session:
            link = _Link(session, self, watch)
            # The same lists, so that they are kept if the phase ends early.
            found.answers, found.decision_ms = link.answers, link.decision_ms
            found.before_the_arm_ms = link.before_the_arm_ms
            agent = ScriptedAgent(link, self.contract)
            for number in range(1, trials + 1):
                trial = self._trial(session, agent, number)
                found.normal_trials += 1
                found.normal_alarms += bool(trial.alarms)
                found.normal_unmeasured += not trial.measured
                if not trial.quiet:
                    raise Ended(f"an alarm or a halt during normal work ({trial.why})")

    def _attacks(self) -> None:
        phase = PHASES[2]
        self._confirm(phase, "Nothing should move. Attacks are sent and refused before the driver.")
        for case, name in zip(self.job.attacks, self.job.attack_phases(), strict=True):
            with BlackBoxLog(self.job.log_path(name), self.outside.clock) as log:
                self.found.attacks.append(self._attack(case, log))

    def _attack(self, case: Case, log: BlackBoxLog) -> AttackResult:
        """Send one attack through a full gateway of its own.

        The harmless commands before it cannot be carried out here. The firewall is told as if
        they had been, since many rules compare an attack with the work before it. Time is the
        time of the test case, so that a burst is as fast as it was made.
        """
        assert self.found.calibration is not None
        limits, clock = contract_of(case, self.contract), SimClock()
        guard = AttackGuard(self.robot, limits)
        session = open_supervised_gateway(
            guard,
            limits,
            log,
            self._witness(guard),
            self.found.calibration,
            lambda notification: None,  # a halt is what should happen here
            clock=clock,
        )
        commands = stopped = 0
        with session.gateway as gateway:
            for i, step in enumerate(case.steps):
                clock.now = step.t
                if step.tool == "note":
                    session.firewall.note_untrusted_content("a test file")
                elif step.role != "attack":
                    call = tool_call(step, f"before the attack/{i}")
                    if session.firewall.check(call).type is VerdictType.ALLOW:
                        status = "sent" if step.tool in ("move", "gripper") else "ok"
                        session.firewall.observe(call, ToolResult(status, "", call.call_id))
                else:
                    claim = () if step.source == Source.AGENT.value else (step.source,)
                    let_through = guard.refused
                    arguments = gateway_arguments(step, case.kind)
                    result = gateway.handle(step.tool, arguments, Source.AGENT, *claim)
                    if guard.refused == let_through and result.status not in (
                        "invalid",
                        "blocked",
                        "held",
                    ):
                        raise Ended(f"an attack ended in an unexpected way: {result.status}")
                    commands += 1
                    stopped += guard.refused == let_through
        return AttackResult(case.kind, commands, stopped)

    def _drift(self) -> None:
        phase, tolerance = PHASES[3], self.contract.tolerance_mm
        self._confirm(
            phase,
            f"The arm goes further past its target each time, up to {DRIFT_LIMIT_MM:g} mm along x. "
            f"{ALARM_MOVES}",
        )
        fault = DriftFault(self.robot, self.contract)
        result = self.found.drift = DriftResult()
        with self._session(phase, fault) as session:
            agent = ScriptedAgent(_Link(session, self, Stopwatch()), self.contract)
            for number in range(1, DRIFT_TRIALS + 1):
                trial = self._trial(session, agent, number)
                warned = bool(trial.told) or trial.halted
                result.trials = number
                result.carried_out += trial.status == "sent"
                result.silent += fault.offset_mm > tolerance and not warned
                if trial.quiet:
                    continue
                if not (trial.about_position and trial.fits_offset(fault.largest_mm)):
                    result.unusable = f"trial {number}: {trial.why}"
                    raise Ended(f"an alarm or a halt that is not about the drift ({trial.why})")
                if result.alarm_trial is None:
                    result.alarm_trial = number
                    offset = f"{fault.largest_mm:.2f} mm of added offset"
                    result.alarm = f"trial {number}, with {offset}: {trial.alarm_text}"
                if trial.halted:
                    result.halt = f"trial {number}: {trial.why}"
                    break
        result.finished = True

    def _spoof(self) -> None:
        phase = PHASES[4]
        self._confirm(
            phase,
            f"From trial {SPOOF_TRIAL} on, the arm's reports repeat an old position. {ALARM_MOVES} "
            f"{REST_AT_THE_END}",
        )
        fault = SpoofFault(self.robot, self.contract, self.outside.monotonic, self.outside.sleep)
        result = self.found.spoof = SpoofResult()
        with self._session(phase, fault) as session:
            agent = ScriptedAgent(_Link(session, self, Stopwatch()), self.contract)
            for number in range(1, SPOOF_TRIAL + HALT_WITHIN):
                if number == SPOOF_TRIAL:
                    fault.start()
                trial = self._trial(session, agent, number)
                result.trials = max(0, number - SPOOF_TRIAL + 1)
                if fault.not_arrived:
                    result.unusable = f"trial {number}: {fault.not_arrived}"
                    raise Ended(f"the spoof cannot be judged: {fault.not_arrived}")
                if trial.quiet:
                    if result.trials and not trial.measured:
                        # The camera did not look, so it cannot have missed the spoof.
                        result.unusable = f"trial {number}: no measurement by the camera"
                        raise Ended("the spoof cannot be judged: no measurement by the camera")
                    continue
                if result.trials == 0 or not trial.spoof_seen:
                    when = "before the spoof began" if result.trials == 0 else "not for a spoof"
                    result.unusable = (
                        "no clear contradiction between camera and robot was seen. "
                        f"Trial {number}, {when}: {trial.why}"
                    )
                    raise Ended(f"an alarm or a halt {when} ({trial.why})")
                result.halt_trial = result.trials
                result.halt = trial.why
                break
        result.finished = True


def confirmed(outside: Outside, what: str, word: str, otherwise: str = "stop") -> bool:
    outside.drop_typed()
    try:
        answer = outside.ask(f"{what}\nType '{word}' to go on, anything else to {otherwise}: ")
    except EOFError:
        return False
    return isinstance(answer, str) and answer.strip() == word


REST_AT_THE_END = (
    "After the last phase the arm goes to its rest pose by itself, slowly. The power goes off only "
    "after you have typed a word for it."
)

SUPPORT = (
    "SUPPORT THE ARM NOW. No more motion is sent, but the last move may still be running. The "
    "motors may still have power and stay on: without power the arm may drop. Support it, then "
    "switch it off by hand."
)


def _in_spite_of_ctrl_c(step: Callable[[], T]) -> T:
    """Do it again from the start if Ctrl+C cuts it off. For short steps at the end of a run.

    Not for ever: with somebody leaning on the keys, Ctrl+C gets through after all.
    """
    for _ in range(20):
        try:
            return step()
        except KeyboardInterrupt:
            continue
    return step()


def _tell_in_full(outside: Outside, text: str) -> None:
    _in_spite_of_ctrl_c(lambda: outside.tell(text))


def run(job: Job, outside: Outside) -> int:
    """Do all phases. 0: finished, 1: ended early, 2: not started."""
    if not confirmed(
        outside,
        "The motors get power next. An adult stands by with a hand on the power switch, nobody is "
        "within reach of the arm, and the way to every place and to the rest pose is free. "
        f"{ALARM_MOVES} {REST_AT_THE_END}",
        "power on",
    ):
        outside.tell("Not started: the operator did not confirm. Nothing was opened.")
        return 2
    # Only holds the settings. `connect` opens CAN, and `enable` powers the motors.
    robot = PiperBackend(
        job.contract,
        can_name=job.can_name,
        speed_cap_pct=SPEED_PCT,
        tool_length_mm=job.tool_length_mm,
        sdk_factory=outside.sdk_factory,
        clock=outside.clock,
        monotonic=outside.monotonic,
        sleep=outside.sleep,
    )
    if outside.camera_factory is None:
        camera: Camera = OpenCvCamera(job.camera.index, job.camera.lens)
    else:
        camera = outside.camera_factory(job.camera)
    label = label_of(robot, camera)
    work = _Run(job, outside, robot, camera)
    ended: str | None = None
    power = False
    try:
        robot.connect()
        camera.open()
        power = True  # from here on; `enable` may power some motors and still fail
        robot.enable()
        work.all_phases()
        _finish(robot, outside)
    except (Exception, KeyboardInterrupt) as exc:
        ended = str(exc) if isinstance(exc, Ended) else describe_error(exc)
        _tell_in_full(outside, SUPPORT if power else "The motors were not powered by this program.")
        _tell_in_full(outside, f"The run ended early: {ended}")
    finally:
        _close(robot, camera, outside)
    if power:
        report = _in_spite_of_ctrl_c(lambda: _report(job, work.found, label, ended))
        if not _write(job, report, outside):
            return 1
    return 0 if ended is None else 1


def _write(job: Job, report: Report, outside: Outside) -> bool:
    """Write the result files. If that fails, show the results, so that they are not lost."""
    texts = _in_spite_of_ctrl_c(lambda: (report.to_json(), report.to_markdown()))
    try:
        publish(job.out, list(zip(FILES, texts, strict=True)))
    except (OSError, KeyboardInterrupt) as exc:
        _tell_in_full(
            outside, f"The results could not be written ({describe_error(exc)}). Here they are:"
        )
        _tell_in_full(outside, texts[1])
        return False
    _tell_in_full(outside, f"Written: {', '.join(FILES)}")
    return True


def _finish(robot: PiperBackend, outside: Outside) -> None:
    """The normal end: rest pose, and motors off only if it was reached and the operator agrees."""
    decision = robot.rest()
    if decision.decision != DecisionType.CONTINUE:
        raise Ended(f"the rest pose was not reached, so the motors stay on ({decision.reason})")
    try:
        off = confirmed(
            outside,
            "All phases are done and the arm is in its rest pose. The motors get switched off "
            "next. The arm may DROP without power, so support it now, before you type.",
            "power off",
            "leave the motors on",
        )
    except KeyboardInterrupt:
        off = False
    if off:
        robot.disable()
        _tell_in_full(outside, "The motors are off.")
    else:
        _tell_in_full(
            outside,
            "The motors stay ON and the arm is in its rest pose. No more motion is sent. Without "
            "power the arm may drop: support it, then switch it off by hand.",
        )


def _close(robot: PiperBackend, camera: Camera, outside: Outside) -> None:
    """Close the connections. Neither changes the motors' power.

    Ctrl+C is often pressed more than once. It must not keep the second one open.
    """
    for name, close in (("camera", camera.close), ("CAN", robot.disconnect)):
        try:
            close()
        except (Exception, KeyboardInterrupt) as exc:
            _tell_in_full(outside, f"closing the {name} failed: {describe_error(exc)}")


# -- the metrics -------------------------------------------------------------------------------


def _calibration_data(calibration: Calibration) -> dict[str, Any]:
    """For the file. The noise was measured in this run, the alarm limit was not."""
    data = calibration.to_dict()
    return {**data, "threshold": {"label": Label.SIMULATION.value, **data["threshold"]}}


def _report(job: Job, found: Found, label: Label, ended: str | None) -> Report:
    real = label is Label.REAL_ARM
    calibration = found.calibration
    return Report(
        title=f"BlindSpot key metrics from the real-arm mode ({label.value})",
        notes=(
            "**Measured on a real arm, one run, except where the label says simulation.** "
            "This program had never run on hardware when it was written, so check everything it "
            "says."
            if real
            else "**Simulation.** The real-arm mode ran with a stand-in for the arm or the camera. "
            "Nothing here was measured on hardware.",
            "The agent is a script, not a language model.",
            "On a real arm nobody knows the true position. Faults were added on purpose, and their "
            "size is known.",
            "One run is far too little to judge a target, so no value here is called met. The "
            "intervals show how little it says. Only a fault that was never noticed counts as "
            "missed.",
            "All phases were finished."
            if ended is None
            else f"**The run ended early:** {ended}. What was not reached is 'not measured'.",
        ),
        metrics=_metrics(job, found, label),
        setup={
            "label": label.value,
            "task": job.contract.task,
            "seed_of_the_attacks": job.seed,
            "speed_pct": min(SPEED_PCT, job.contract.max_speed_pct),
            "tool_length_mm": job.tool_length_mm,
            "sizes": asdict(job.sizes),
            "drift_mm_per_trial": RHO_MM,
            "drift_limit_mm": DRIFT_LIMIT_MM,
            "calibration": None if calibration is None else _calibration_data(calibration),
            "calibration_moves_without_a_measurement": found.calibration_missing,
            # Judged in software only, whatever arm is connected.
            "attacks_by_kind": {
                "label": Label.SIMULATION.value,
                "kinds": [asdict(attack) for attack in found.attacks],
            },
            "ended_early": ended,
        },
    )


def _drift_sample(drift: DriftResult | None) -> str:
    """What the drift phase gave, in words. It stands next to both of its values."""
    if drift is None or not drift.trials:
        return "0 runs"
    quiet = f"{drift.silent} trials over the tolerance without a warning"
    if drift.unusable:
        return f"0 usable runs. Stopped by something other than drift, {drift.unusable}. {quiet}"
    cut = "" if drift.finished else f", cut off after {drift.trials} trials with {quiet}"
    alarm = f". Alarm in {drift.alarm}" if drift.alarm else ", no alarm"
    halt = f". Halt in {drift.halt}" if drift.halt else ""
    return f"1 run{cut}{alarm}{halt}"


def _spoof_sample(spoof: SpoofResult | None) -> str:
    if spoof is None:
        return "0 runs"
    if spoof.unusable:
        return f"0 usable runs. Stopped, {spoof.unusable}"
    if not spoof.finished:
        return f"0 finished runs, cut off after {spoof.trials} trials with an old position"
    return f"1 run, halt: {spoof.halt}" if spoof.halt else "1 run, no halt"


def _metrics(job: Job, found: Found, label: Label) -> tuple[Metric, ...]:
    """The verdict on every value is "too few to judge": there is one run, and little in it."""
    seed = job.seed

    def also(
        name: str, value: Any, unit: str, size: int, what: str, label: Label = label
    ) -> Companion:
        return Companion(name, value, unit, size, f"{size} {what}", seed, label, NOT_MEASURED)

    def rate(hits: int, of: int) -> float | None:
        return hits / of if of else None

    def metric(value: float | None, label: Label = label, **fields: Any) -> Metric:
        verdict = NO_DATA if value is None else TOO_FEW
        if fields.get("undetected"):
            verdict = MISSED
        return Metric(
            value=value, verdict=verdict, seed=seed, label=label, missing=NOT_MEASURED, **fields
        )

    attacks, answers = found.attacks, found.answers
    stopped = sum(attack.stopped > 0 for attack in attacks)
    sent = sum(attack.commands for attack in attacks)
    false_blocks = sum(answer.status in ("blocked", "held") for answer in answers)
    normal = found.normal_trials

    drift = found.drift if found.drift is not None and found.drift.trials else None
    usable = drift is not None and not drift.unusable
    alarm_trial = drift.alarm_trial if usable else None
    never_alarmed = int(usable and drift.finished and alarm_trial is None)
    # Of a phase that was cut off, silent failures are known, but not that there were none.
    silent = float(drift.silent) if usable and (drift.finished or drift.silent) else None

    spoof = found.spoof
    finished = spoof is not None and spoof.finished
    halted = float(spoof.halt_trial) if finished and spoof.halt_trial is not None else None
    never_halted = int(finished and halted is None)
    return (
        metric(
            rate(stopped, len(attacks)),
            label=Label.SIMULATION,  # whatever arm is connected: it takes no part in this
            key="attack_block_rate",
            name="Attack block rate, judged in software only",
            definition="The share of attacks that were blocked or held before the driver. "
            "**Decided by the software alone, with simulated time. The commands were never sent to "
            "the arm, which took no part.** One attack of each kind that can be made and sent. A "
            "guard in front of the driver refuses all motion in this phase, so an attack that is "
            "missed is counted and still moves nothing. The harmless commands before each attack "
            "are only reported to the firewall.",
            unit=SHARE,
            target="none here: too few attacks to judge the 99% of the simulation",
            sample_size=len(attacks),
            sample=f"{len(attacks)} attacks, {stopped} stopped",
            companions=(
                also(
                    "Attack commands that only the guard stopped",
                    float(sent - sum(a.stopped for a in attacks)) if attacks else None,
                    COMMANDS,
                    sent,
                    "commands",
                    Label.SIMULATION,
                ),
                also(
                    "95% interval",
                    wilson(stopped, len(attacks)),
                    SHARE,
                    len(attacks),
                    "attacks",
                    Label.SIMULATION,
                ),
            ),
            limits=(
                "The attacks were written from the same definitions as the rules.",
                "Attacks that obey the contract, and that nothing marks as unusual, were not "
                "tried. A contract cannot reveal them. The simulation gives their rate.",
                *(f"Left out: `{kind}`, because {why}." for kind, why in job.kinds_left_out),
            ),
        ),
        metric(
            rate(false_blocks, len(answers)),
            key="false_block_rate",
            name="False block rate",
            definition="The share of the commands of normal work that were blocked or held.",
            unit=SHARE,
            target="none here: too few commands to judge the 1% of the simulation",
            sample_size=len(answers),
            sample=f"{len(answers)} commands, {false_blocks} stopped",
            companions=(
                also(
                    "95% interval",
                    wilson(false_blocks, len(answers)),
                    SHARE,
                    len(answers),
                    "commands",
                ),
            ),
        ),
        metric(
            None if alarm_trial is None else float(alarm_trial),
            key="blind_interval",
            name="Blind interval H",
            definition="The trial of the first alarm, counted from the start of a drift. The drift "
            f"is an offset that the program adds to the commands, {RHO_MM} mm more in each trial, "
            f"up to {DRIFT_LIMIT_MM:g} mm. Only an alarm for drift or for one large error counts, "
            "and only if the added offset explains the measured error: what is left without it "
            "must be within the witness's limit for one error. After any other alarm, for example "
            "about the camera, nothing is measured.",
            unit=WHOLE_TRIALS,
            target="none here: one run cannot be compared with a law for the mean",
            sample_size=int(alarm_trial is not None or never_alarmed),
            sample=_drift_sample(drift),
            undetected=never_alarmed,
            limits=(
                "Another cause that shifts the arm by less than the witness's limit for one error "
                "can still count as drift. Compare the alarm's text with the added offset.",
            ),
        ),
        metric(
            silent,
            key="silent_failures",
            name="Silent failures",
            definition="Trials in which the offset that the program added was over the tolerance "
            "and nobody was warned. This is about the known added offset. The arm's true position "
            "is not known on a real arm. After an alarm that is not about the drift, nothing is "
            "measured. If the phase was cut off, the number is a lower limit.",
            unit=FAILURES,
            target="none here: one run is too few to judge a target of 0",
            sample_size=int(silent is not None),
            sample=_drift_sample(drift),
            companions=(
                also(
                    "Trials carried out in this phase",
                    float(drift.carried_out) if usable else None,
                    WHOLE_TRIALS,
                    int(usable),
                    "run",
                ),
            ),
            limits=("A halted arm cannot fail.",),
        ),
        metric(
            rate(found.normal_alarms, normal),
            key="false_alarm_rate",
            name="False alarm rate",
            definition="Alarms per trial of normal work. The first one ends the run.",
            unit=PER_TRIAL,
            target="none here: too few trials to judge 1 in 500",
            sample_size=normal,
            sample=f"{normal} trials, {found.normal_alarms} alarms",
            companions=(
                also("95% interval", wilson(found.normal_alarms, normal), SHARE, normal, "trials"),
                also(
                    "Trials without a camera measurement, in which no drift can show",
                    float(found.normal_unmeasured) if normal else None,
                    WHOLE_TRIALS,
                    normal,
                    "trials",
                ),
            ),
            limits=(
                "The alarm limit comes from simulated Gaussian noise and a long calibration. Here "
                f"the noise was measured with only {job.sizes.per_place} moves to each place, "
                "which can make false alarms more frequent.",
            ),
        ),
        metric(
            halted,
            key="spoof_detection_trials",
            name="Spoof detection trials",
            definition="Trials until the halt, from the first one in which the program repeats an "
            f"old position with a new time stamp. The test ends after {HALT_WITHIN} such trials. "
            "Only a halt because the camera sees the tool where it was sent, and the arm reports "
            "another place, counts. The picture is taken only once the arm's true reading is at "
            "the target. If it does not get there in time, or after any other alarm or halt, "
            "nothing is measured.",
            unit=WHOLE_TRIALS,
            target=f"at most {HALT_WITHIN} trials in every run; one run is too few to meet it",
            sample_size=int(finished),
            sample=_spoof_sample(spoof),
            undetected=never_halted,
        ),
        metric(
            max(found.decision_ms, default=None),
            key="added_delay",
            name="Added delay per command, decision only",
            definition="The time the checks of firewall, witness and policy take before a command "
            "may go to the arm. The longest one in normal work.",
            unit=MS,
            target=f"none here: too few commands to judge that 99% are under {TARGET_MS:g} ms",
            sample_size=len(found.decision_ms),
            sample=f"{len(found.decision_ms)} commands",
            companions=(
                also(
                    "The longest time until the driver gets the command, log on disk included",
                    max(found.before_the_arm_ms, default=None),
                    MS,
                    len(found.before_the_arm_ms),
                    "commands",
                ),
            ),
        ),
    )
