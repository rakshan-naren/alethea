"""`RealityWitness` measures one error per trial; `WitnessCheck` puts it in the gateway.

A trial is a move that was carried out to anything but `home`, as in Layer 6. "Carried
out" includes a move the driver reported as failed, since it may have happened.

The witness error is the position the robot claims minus the one the camera sees (mm,
arm base frame). If either is missing there is no error: it is logged as None with a
reason and not given to the sentinel. A claim that is absurd but finite is an error like
any other, and a large one.

Four things raise an alarm: errors that add up (`DRIFT`), one large error (`LARGE_ERROR`),
too many trials without a measurement (`BLIND`), and a camera or table marker that moved
(`BUMPED`).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from blindspot.agent.gateway import XYZ_TARGET, Gateway, ToolResult
from blindspot.agent.pipeline import Check, Pipeline, ToolCall, Verdict, describe_error
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, RobotState
from blindspot.core.robot import Robot
from blindspot.drivers.base import is_finite_number
from blindspot.firewall import FirewallConfig, IntentFirewall
from blindspot.log import BlackBoxLog
from blindspot.witness.camera import Camera
from blindspot.witness.markers import MarkerTracker
from blindspot.witness.physics import (
    CheckResult,
    PhysicsLimits,
    Point,
    check_physics,
    claimed_position,
)
from blindspot.witness.sentinel import Calibration, DriftSentinel

HOME = "home"

DRIFT = "drift"
LARGE_ERROR = "large error"
BLIND = "witness blind"
BUMPED = "camera"

# This many trials without a measurement among the last few. Three in a row are included.
BLIND_AFTER = 3
BLIND_WINDOW = 5
BASELINE_IMAGES = 10


@dataclass(frozen=True)
class Settling:
    """How long to wait for the arm after a move: "sent" does not mean "arrived".

    The arm counts as settled once `stable_readings` readings in a row are within `still_mm`
    and at the commanded position. If it is still but elsewhere, that is accepted only
    after `grace_s`, because a real arm may not have started yet.

    UNVERIFIED[C10]: that these times suit the real arm.
    """

    poll_s: float = 0.05
    stable_readings: int = 3
    still_mm: float = 0.1
    grace_s: float = 1.0
    timeout_s: float = 15.0

    def __post_init__(self) -> None:
        for name in ("poll_s", "still_mm", "grace_s", "timeout_s"):
            value = getattr(self, name)
            if not is_finite_number(value) or value < 0:
                raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
        if self.poll_s == 0 and self.timeout_s > 0:
            raise ValueError("poll_s must be above 0 unless timeout_s is 0")
        if type(self.stable_readings) is not int or self.stable_readings < 1:
            raise ValueError("stable_readings must be an integer >= 1")


# The simulated arm arrives at once, so one reading is enough.
AT_ONCE = Settling(poll_s=0.0, stable_readings=1, grace_s=0.0, timeout_s=0.0)


@dataclass(frozen=True)
class Observation:
    """One trial as the witness saw it."""

    claimed_mm: Point | None
    observed_mm: Point | None
    reason: str = ""  # why there is no error
    bump: str | None = None
    physics: tuple[CheckResult, ...] = field(default_factory=tuple)
    # Of the robot's last reading, as its driver gives it: the simulated time from `SimBackend`,
    # the computer's clock at the moment of reading from `PiperBackend`.
    timestamp: float | None = None

    @property
    def error_mm(self) -> Point | None:
        if self.claimed_mm is None or self.observed_mm is None:
            return None
        x, y, z = (c - o for c, o in zip(self.claimed_mm, self.observed_mm, strict=True))
        return (x, y, z)


class RealityWitness:
    """Compares what the robot says with what the camera sees. It never moves anything.

    `robot` is only read. `camera` must be open. Not thread-safe by itself.
    """

    def __init__(
        self,
        robot: Robot,
        camera: Camera,
        tracker: MarkerTracker,
        contract: TaskContract,
        settling: Settling | None = None,
        limits: PhysicsLimits | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if camera.lens != tracker.lens:
            raise ValueError("the camera and the tracker have different lens data")
        self._robot = robot
        self._camera = camera
        self._tracker = tracker
        self._tolerance = contract.tolerance_mm
        self._settling = settling if settling is not None else Settling()
        self._limits = limits if limits is not None else PhysicsLimits()
        self._clock = clock
        self._sleep = sleep
        self._previous: RobotState | None = None  # only to compare with, never as a value

    def set_camera_baseline(self, images: int = BASELINE_IMAGES) -> None:
        """Take the camera's present view as the right one. Raises if it is not usable."""
        self._tracker.set_baseline([self._camera.read() for _ in range(images)])

    def observe(self, command: Command, carried_out: bool = True) -> Observation:
        """Measure one trial. Any failure gives an observation without an error."""
        claimed: Point | None = None
        stamp: float | None = None
        physics: tuple[CheckResult, ...] = ()
        bump = self._tracker.bump
        reasons = []
        try:
            readings, moving = self._wait(command.xyz_mm, carried_out)
            previous, self._previous = self._previous, readings[-1]
            if is_finite_number(readings[-1].timestamp):
                stamp = float(readings[-1].timestamp)
            physics = tuple(
                check_physics(
                    readings,
                    previous,
                    command.xyz_mm,
                    self._tolerance,
                    self._limits,
                    carried_out,
                )
            )
            if moving:
                reasons.append("the reported position did not settle in time")
            elif (claimed := claimed_position(readings[-1])) is None:
                reasons.append("the robot did not report its position")
        except Exception as exc:
            reasons.append(f"the robot could not be read ({describe_error(exc)})")

        observed: Point | None = None
        try:
            # Also without a claim: a bumped camera must not go unnoticed.
            seen = self._tracker.measure(self._camera.read())
            observed, bump = seen.position_mm, seen.bump
            if observed is None:
                reasons.append(seen.reason)
        except Exception as exc:
            reasons.append(f"the camera measurement failed ({describe_error(exc)})")
        return Observation(claimed, observed, "; ".join(reasons), bump, physics, stamp)

    def _wait(self, target: Point, carried_out: bool) -> tuple[list[RobotState], bool]:
        """Read until the arm has settled. Returns the readings, and whether it still moves."""
        settling = self._settling
        # Counted as well as timed, so a broken clock cannot make this endless.
        most = 1 if settling.poll_s == 0 else 1 + math.ceil(settling.timeout_s / settling.poll_s)
        most = max(most, settling.stable_readings)
        start = self._clock()
        readings: list[RobotState] = []
        still = 0
        last: Point | None = None
        while True:
            readings.append(self._robot.read_state())
            here = claimed_position(readings[-1])
            if here is None:
                still = 0
            elif last is not None and math.dist(here, last) <= settling.still_mm:
                still += 1
            else:
                still = 1
            last = here
            waited = self._clock() - start
            at_target = here is not None and math.dist(here, target) <= self._tolerance
            settled = still >= settling.stable_readings
            if settled and ((at_target and carried_out) or waited >= settling.grace_s):
                return readings, False
            if here is None and waited >= settling.grace_s:
                return readings, False  # nothing is reported; not a matter of waiting
            if len(readings) >= most or not waited < settling.timeout_s:
                return readings, here is not None and not settled
            self._sleep(settling.poll_s)


@dataclass(frozen=True)
class Alarm:
    kind: str  # DRIFT, LARGE_ERROR, BLIND or BUMPED
    reason: str
    call_id: str


class WitnessCheck(Check):
    """Measures after each trial and holds moves while an alarm is active. Thread-safe.

    Use one instance per session, after the firewall. `acknowledge` and
    `set_camera_baseline` are for the operator; the agent cannot reach them through the
    gateway.

    - Each trial leaves one `witness_error` entry, and each new alarm one `alarm` entry.
    - If an entry cannot be written, `observe` raises, which closes the gateway, and all
      further moves are blocked.
    - Any other failure counts as "no measurement".
    - Text from outside (an operator's note, a camera driver's error) is made loggable first,
      so it cannot cause a failed entry.
    """

    name = "reality_witness"

    def __init__(
        self,
        witness: RealityWitness,
        calibration: Calibration,
        contract: TaskContract,
        log: BlackBoxLog,
    ) -> None:
        if len(calibration.noise.mean) != 3:
            raise ValueError("the calibration must be for errors in x, y and z")
        # What is in the calibration counts as normal, so an offset this large would be hidden.
        means = {"all targets together": calibration.noise.mean, **calibration.target_means}
        for name, mean in means.items():
            if math.hypot(*mean) > contract.tolerance_mm:
                raise ValueError(
                    f"the calibration is {math.hypot(*mean):.4g} mm off at {name}, more than the "
                    f"tolerance of {contract.tolerance_mm:.4g} mm: "
                    "find the cause and calibrate again"
                )
        self._witness = witness
        self._sentinel = DriftSentinel(calibration)
        self._contract = contract
        self._log = log
        self._lock = threading.RLock()
        self._alarms: dict[str, Alarm] = {}
        # For each of the last trials, whether it had no measurement.
        self._missing: deque[bool] = deque(maxlen=BLIND_WINDOW)
        self._trials = 0
        self._last_trial: tuple[str, Observation, tuple[Alarm, ...]] | None = None
        self._log_failed = False

    # -- for the policy engine (Layer 8) -----------------------------------------------------

    @property
    def calibration(self) -> Calibration:
        return self._sentinel.calibration

    @property
    def last_trial(self) -> tuple[str, Observation, tuple[Alarm, ...]] | None:
        """The last trial that was judged and logged in full: call id, observation, alarms.

        The alarms are those active when it ended, also if they were acknowledged since.
        """
        with self._lock:
            return self._last_trial

    def remeasure(self, command: Command, images: int) -> tuple[Observation, ...]:
        """Measure again after `command`, with a new reading and a new image each time.

        Not a trial: nothing goes to the sentinel, the count of missing measurements, the
        alarms or the log. The caller decides what the result means.
        """
        with self._lock:
            return tuple(self._witness.observe(command) for _ in range(images))

    # -- for the operator ----------------------------------------------------------------

    @property
    def alarms(self) -> tuple[Alarm, ...]:
        """Active alarms. Moves are held while there is one."""
        with self._lock:
            return tuple(self._alarms.values())

    def acknowledge(self, note: str) -> tuple[Alarm, ...]:
        """Clear the active alarms and let moves go on. Returns what was cleared.

        Logged first: if that fails, the alarms stay. The sentinel starts again from no
        evidence and the count of missing measurements from 0. The calibration and the
        camera's baseline are not changed, so a cause that is still there raises a new alarm.
        """
        if not isinstance(note, str) or not note.strip():
            raise ValueError("say who acknowledges the alarm and why")
        with self._lock:
            cleared = tuple(self._alarms.values())
            if cleared:
                kinds = [alarm.kind for alarm in cleared]
                self._write(
                    "note", {"witness": "acknowledged", "alarms": kinds, "note": _clean(note)}
                )
                self._alarms.clear()
                self._sentinel.reset()
                self._missing.clear()
            return cleared

    def set_camera_baseline(self, note: str) -> None:
        """Accept the camera's present view, at the start or after a bump.

        Raises `BaselineError` if the view is not usable, also if a table marker is not where
        the layout says. The sentinel starts again from no
        evidence, since errors before and after belong to different set-ups. Active alarms
        stay until `acknowledge`. A camera that really moved also needs a new calibration.
        """
        if not isinstance(note, str) or not note.strip():
            raise ValueError("say who sets the baseline and why")
        with self._lock:
            # Logged first, so no baseline can change without a trace.
            self._write("note", {"witness": "new camera baseline requested", "note": _clean(note)})
            self._witness.set_camera_baseline()
            self._sentinel.reset()

    # -- the check ---------------------------------------------------------------------------

    def check(self, call: ToolCall) -> Verdict:
        if call.tool != "move":
            return Verdict.allow()
        with self._lock:
            if self._log_failed:
                return Verdict.block("the witness could not write to the log")
            if self._alarms:
                why = "; ".join(f"{alarm.kind}: {alarm.reason}" for alarm in self._alarms.values())
                return Verdict.hold(f"an operator must acknowledge the witness alarm ({why})")
        return Verdict.allow()

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        carried_out = result.status in ("sent", "failed")
        if not (call.valid and call.tool == "move" and call.command is not None and carried_out):
            return
        if not is_trial(call.command, self._contract):
            return
        with self._lock:
            self._trial(call, result.status)

    def _trial(self, call: ToolCall, status: str) -> None:
        assert call.command is not None
        self._trials += 1
        seen = self._witness.observe(call.command, carried_out=status == "sent")
        error, reason = seen.error_mm, _clean(seen.reason)[:500]
        calibration, tolerance = self._sentinel.calibration, self._contract.tolerance_mm
        limit, distance_limit = calibration.threshold.h, calibration.distance_limit(tolerance)
        statistic: float | None = None
        distance: float | None = None
        new: list[Alarm] = []
        # After a move that failed, the arm may be anywhere.
        place = place_of(call.command, self._contract) if status == "sent" else None
        if error is not None:
            distance = math.dist(error, calibration.mean_at(place))
            if distance > distance_limit:
                text = f"the claim is {distance:.4g} mm off, limit {distance_limit:.4g} mm"
                new.append(Alarm(LARGE_ERROR, text, call.call_id))
            # With this alarm active the sentinel has done its work and waits for the operator.
            if DRIFT not in self._alarms:
                reading = self._sentinel.update(error, place)
                statistic = reading.statistic
                if reading.alarm:
                    text = f"witness errors add up to {statistic:.4g}, limit {limit:.4g}"
                    new.append(Alarm(DRIFT, text, call.call_id))
        self._missing.append(error is None)
        if seen.bump is not None:
            new.append(Alarm(BUMPED, seen.bump, call.call_id))
        if error is None and sum(self._missing) >= BLIND_AFTER:
            text = (
                f"no measurement in {sum(self._missing)} of the last {len(self._missing)} "
                f"trials, last: {reason}"
            )
            new.append(Alarm(BLIND, text, call.call_id))
        new = [alarm for alarm in new if alarm.kind not in self._alarms]
        self._alarms.update({alarm.kind: alarm for alarm in new})

        self._write(
            "witness_error",
            {
                "call_id": call.call_id,
                "trial": self._trials,
                "move": status,
                "claimed_mm": _plain(seen.claimed_mm),
                "observed_mm": _plain(seen.observed_mm),
                "error_mm": _plain(error),
                "reason": reason,
                "bump": seen.bump,
                # The target whose calibrated mean was used; None is the overall one.
                "mean_of": place if place in calibration.target_means else None,
                "statistic": _finite(statistic),
                "limit": limit,
                "distance_mm": _finite(distance),
                "distance_limit_mm": distance_limit,
                # Measured, like distance_mm, from the calibrated mean.
                "over_tolerance": None if distance is None else distance > tolerance,
                "missing_of_last": [sum(self._missing), len(self._missing)],
                "physics": [
                    {"check": c.name, "status": c.status.value, "reason": c.reason[:500]}
                    for c in seen.physics
                ],
            },
        )
        for alarm in new:
            self._write(
                "alarm", {"call_id": call.call_id, "kind": alarm.kind, "reason": alarm.reason}
            )
        # Last, so it is missing if anything failed.
        self._last_trial = (call.call_id, seen, tuple(self._alarms.values()))

    def _write(self, event: str, payload: dict[str, Any]) -> None:
        try:
            self._log.append(event, payload)
        except BaseException:
            self._log_failed = True
            raise


def _plain(point: Point | None) -> list[float] | None:
    return None if point is None else [float(value) for value in point]


def _finite(value: float | None) -> float | None:
    """The log holds no infinity. The alarm raised with it says that the error was too large."""
    return value if value is not None and math.isfinite(value) else None


def _clean(text: str) -> str:
    """Text the log can hold: characters that UTF-8 cannot carry are written as escapes."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def is_trial(command: Command, contract: TaskContract) -> bool:
    """Whether a move counts as a trial, by the same rule as the Layer 6 firewall.

    A point given as coordinates is not a trial only if `home` is the one target it matches.
    """
    if command.target != XYZ_TARGET:
        return command.target != HOME
    return _matches(command, contract) != [HOME]


def place_of(command: Command, contract: TaskContract) -> str | None:
    """The target a trial was made at, whose calibrated mean applies, or None if unknown.

    For a point given as coordinates it is the nearest target within the tolerance, other
    than `home`, which has no trials and so no mean.
    """
    if command.target != XYZ_TARGET:
        return command.target
    return next((name for name in _matches(command, contract) if name != HOME), None)


def _matches(command: Command, contract: TaskContract) -> list[str]:
    """Allowed targets within the tolerance of the commanded point, nearest first."""
    near = [
        (math.dist(command.xyz_mm, place), name)
        for name in contract.allowed_targets
        if (place := contract.target_positions_mm.get(name)) is not None
    ]
    return [name for distance, name in sorted(near) if distance <= contract.tolerance_mm]


def open_witnessed_gateway(
    robot: Robot,
    contract: TaskContract,
    log: BlackBoxLog,
    witness: RealityWitness,
    calibration: Calibration,
    config: FirewallConfig | None = None,
    clock: Callable[[], float] = time.time,
) -> tuple[Gateway, IntentFirewall, WitnessCheck]:
    """A gateway with the firewall first and then the witness.

    Call `set_camera_baseline` on the returned check before the first move; without a
    baseline no measurement counts.
    """
    firewall = IntentFirewall(contract, config)
    check = WitnessCheck(witness, calibration, contract, log)
    return Gateway(robot, contract, log, Pipeline([firewall, check]), clock), firewall, check
