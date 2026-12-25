"""`PiperBackend`: AgileX PiPER X over CAN, using `piper_sdk`.

**No part of this file has run on a real arm.** The SDK calls were taken from
the installed source of `piper_sdk` 0.6.2 (`C_PiperInterface_V2`) and tested
against fakes and python-can's in-process virtual bus. Assumptions that only
hardware can confirm are tagged ``UNVERIFIED[Pn]`` and listed in DECISIONS.md.

SAFETY: the arm has no guaranteed holding brake that we know of. It may DROP
when motor power is cut: at `disable()`, at power-off, or if the SDK's reset
command is sent (this driver never sends it). It may also SINK after the
emergency stop, which `stop()` sends and which this driver sends by itself when
a move's target could not be sent in full. Support the arm or call `rest()` first.

Behaviour of the SDK that this driver works around:

- Feedback getters return live objects whose fields start at 0. A missing
  reading looks like a real zero, so `_fresh` decides whether to believe one.
- One interface object is shared per CAN name, so only one `PiperBackend` per
  name may be connected in a process.
- Commands return None and only log send failures, so `_send` records the
  status of every CAN frame itself.
- `ConnectPort` swallows bus-open errors, so `connect()` waits for feedback.

UNVERIFIED[P1]: that piper_sdk 0.6.2 drives the PiPER X at all. Its source
only ever names "Piper".
"""

from __future__ import annotations

import math
import sys
import threading
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, RobotState
from blindspot.drivers.base import (
    DEFAULT_SPEED_CAP_PCT,
    MIN_SPEED_PCT,
    OUTSIDE_START_NOTE,
    REST_SPEED_PCT,
    DriverBackend,
    DriverConnectionError,
    DriverDisableError,
    DriverEnableError,
    effective_speed_cap,
    failed,
    is_finite_number,
    move_refusal,
    ok,
    outside_start_refusal,
    refused,
    starts_outside,
    validate_speed_cap,
)

N_JOINTS = 6

# Protocol constants, from the C_PiperInterface_V2 docstrings.
_CTRL_CAN = 0x01
_MOVE_J = 0x01
_MOVE_L = 0x02
_POSITION_VELOCITY_MODE = 0x00
_EMERGENCY_STOP = 0x01
_GRIPPER_ENABLE = 0x01
_CTRL_MODES_ALLOWED = (0x00, 0x01)  # standby, CAN control (so not teaching etc.)
_STATUS_NORMAL = 0x00
# UNVERIFIED[P14]: that the arm accepts a joint-space rest move while reporting
# no-solution, singularity or target-over-limit (left over from a bad target).
_STATUS_ALLOWED_FOR_REST = (0x00, 0x02, 0x03, 0x04)
_ERR_JOINT_COMMUNICATION = 0x003F  # err_code bits 0-5, one per joint

# UNVERIFIED[P8]: gripper travel and effort. 50 mm and 1.0 N·m are the values in
# the SDK's own gripper demo. Its parameter table gives 0-70 mm for the Piper.
_GRIPPER_OPEN_UM = 50_000
_GRIPPER_CLOSED_UM = 0
_GRIPPER_EFFORT_MNM = 1000

# UNVERIFIED[P9]: that all joints at 0 is a pose the PiPER X can rest in without
# power. It is the target of the SDK's go-zero demo.
_REST_TOLERANCE_DEG = 2.0

_POLL_INTERVAL_S = 0.02

# A stop frame that could not be sent is retried this often, one poll apart.
_STOP_ATTEMPTS = 5

# Fault bits of the SDK's `foc_status`, which also carries the power bit.
_MOTOR_FAULTS = (
    "voltage_too_low",
    "motor_overheating",
    "driver_overcurrent",
    "driver_overheating",
    "collision_status",
    "driver_error_status",
    "stall_status",
)

_BUSY = "another motion command is in progress"

# Motor feedback confirms a power command only if it is this much newer. The
# SDK's `Hz` covers a window ending up to 0.2 s ago, so by then every motor has
# reported at least once since the command.
_POWER_CONFIRM_DELAY_S = 0.25

# Backends that are connected or connecting, by CAN name. Weak, so a backend
# dropped without disconnect() does not block its name for ever.
_in_use: weakref.WeakValueDictionary[str, PiperBackend] = weakref.WeakValueDictionary()
_in_use_lock = threading.Lock()


def check_can_interface(can_name: str) -> None:
    """Raise `DriverConnectionError` unless `can_name` exists and is up.

    Reads the interface state from the OS. Does not open a socket.
    """
    if not sys.platform.startswith("linux"):
        raise DriverConnectionError(
            f"cannot use CAN interface {can_name!r}: the PiPER backend uses SocketCAN, which "
            f"needs Linux (this is {sys.platform}). Use make_robot('sim') here."
        )
    try:
        state = Path("/sys/class/net", can_name, "operstate").read_text(encoding="utf-8").strip()
    except OSError:
        raise DriverConnectionError(
            f"CAN interface {can_name!r} not found. Is the USB-CAN adapter plugged in?"
        ) from None
    if state != "up":
        raise DriverConnectionError(f"CAN interface {can_name!r} is {state!r}, not up")


def _default_sdk_factory(can_name: str) -> Any:
    """Open the real CAN interface. The only place that imports `piper_sdk`."""
    check_can_interface(can_name)
    try:
        from piper_sdk import C_PiperInterface_V2
    except ImportError as exc:
        raise DriverConnectionError(
            f"piper_sdk is not usable ({exc}). Install with: pip install -e .[piper]"
        ) from exc
    # judge_flag=True makes the SDK check that the port is up at 1 Mbit/s.
    return C_PiperInterface_V2(can_name, judge_flag=True)


def tool_offset_mm(
    rotation_mdeg: tuple[int, int, int], tool_length_mm: float
) -> tuple[float, float, float]:
    """Vector from the J6 point to the tool tip, in the base frame.

    The tool points along J6's +Z axis and R = Rz * Ry * Rx, as in the SDK's
    `demo/V2/piper_read_tcp_pose.py`.
    """
    rx, ry, rz = (math.radians(angle / 1000.0) for angle in rotation_mdeg)
    return (
        tool_length_mm * (math.cos(rx) * math.sin(ry) * math.cos(rz) + math.sin(rx) * math.sin(rz)),
        tool_length_mm * (math.cos(rx) * math.sin(ry) * math.sin(rz) - math.sin(rx) * math.cos(rz)),
        tool_length_mm * math.cos(rx) * math.cos(ry),
    )


class PiperBackend(DriverBackend):
    """Driver for a real PiPER X. See the module docstring before using it.

    Constructing this object touches nothing. `connect()` opens CAN and only
    listens. `enable()` is the only method that powers motors.

    UNVERIFIED[P2]: that the contract's workspace frame is the arm's base frame,
    in which the SDK reports and accepts poses.
    UNVERIFIED[P3]: the tool geometry. The SDK's TCP demo calls its poses
    "J6 Pos" and adds the tool along J6's +Z axis, so this driver does the same.
    `tool_length_mm` is the distance from that J6 point to the tip. Measure it
    on the arm: there is no default, and without it moves are refused and the
    tool position is reported as missing.
    """

    def __init__(
        self,
        contract: TaskContract | None = None,
        can_name: str = "can0",
        speed_cap_pct: float = DEFAULT_SPEED_CAP_PCT,
        tool_length_mm: float | None = None,
        sdk_factory: Callable[[str], Any] | None = None,
        connect_timeout_s: float = 3.0,
        enable_timeout_s: float = 5.0,
        rest_timeout_s: float = 30.0,
        max_age_s: float = 0.5,
        low_speed_max_age_s: float = 1.0,
        low_speed_poll_s: float = 0.3,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.contract = contract
        self.can_name = can_name
        self.speed_cap_pct = validate_speed_cap(speed_cap_pct)
        if tool_length_mm is not None and not (
            is_finite_number(tool_length_mm) and tool_length_mm >= 0
        ):
            raise ValueError(
                f"tool_length_mm must be None or a number >= 0, got {tool_length_mm!r}"
            )
        self.tool_length_mm = tool_length_mm
        self._sdk_factory = sdk_factory or _default_sdk_factory
        self._connect_timeout_s = connect_timeout_s
        self._enable_timeout_s = enable_timeout_s
        self._rest_timeout_s = rest_timeout_s
        self._max_age_s = max_age_s
        self._low_speed_max_age_s = low_speed_max_age_s
        self._low_speed_poll_s = low_speed_poll_s
        self._clock = clock  # epoch time, for frame timestamps
        self._monotonic = monotonic  # for timeouts
        self._sleep = sleep

        self._sdk: Any = None
        self._send_log: list[Any] = []
        self._send_lock = threading.RLock()
        self._enabled = False
        # Held by move, gripper and rest from start to finish, and never waited
        # for: a second one is refused. stop, disable and disconnect ignore it.
        self._motion_lock = threading.Lock()
        # Set by stop() or an unfinished move. Cleared only by a new connect().
        self._latched: str | None = None
        # Replaced by stop/disable/disconnect. enable, move and rest remember the
        # one they started with, and may send nothing more once it has changed.
        self._epoch = object()
        self._disabling = 0
        self._cancel_connect = False

    # -- feedback ----------------------------------------------------------------

    def _fresh(self, message: Any, max_age_s: float) -> bool:
        """Whether an SDK feedback message holds real, current data.

        The SDK gives one timestamp to messages assembled from several CAN
        frames, so a dead joint pair hides behind a live one. `Hz` exposes
        that: it is 0 when any of the frames was absent from the last 0.1 s.

        UNVERIFIED[P6]: real feedback rates. A stream slower than about 10 Hz
        would make `Hz` flicker to 0 and readings drop to None.
        UNVERIFIED[P11]: that frame timestamps are epoch seconds, as SocketCAN
        gives. Any other time base makes every reading missing, not wrong.
        """
        if message.time_stamp <= 0 or message.Hz <= 0:
            return False
        return abs(self._clock() - message.time_stamp) <= max_age_s

    def _low_speed(self) -> Any | None:
        """Fresh per-motor driver feedback, polling briefly, or None."""
        deadline = self._monotonic() + self._low_speed_poll_s
        while True:
            sdk = self._sdk
            if sdk is None:  # disconnected from another thread
                return None
            message = sdk.GetArmLowSpdInfoMsgs()
            if self._fresh(message, self._low_speed_max_age_s):
                return message
            if self._monotonic() >= deadline:
                return None
            self._sleep(_POLL_INTERVAL_S)

    @staticmethod
    def _motors(message: Any) -> list[Any]:
        return [getattr(message, f"motor_{i}") for i in range(1, N_JOINTS + 1)]

    def _motor_status(self, not_before: float = 0.0) -> list[Any] | None:
        """The SDK's `foc_status` of each motor, or None if any is unknown.

        Feedback stamped earlier than `not_before` counts as unknown.
        """
        message = self._low_speed()
        if message is None or message.time_stamp < not_before:
            return None
        motors = self._motors(message)
        if any(m.can_id == 0 for m in motors):  # 0 until the motor first reports
            return None
        return [m.foc_status for m in motors]

    def _motor_power(self, not_before: float = 0.0) -> list[bool] | None:
        """Per-motor power state, or None if any motor's state is unknown."""
        motors = self._motor_status(not_before)
        return None if motors is None else [bool(m.driver_enable_status) for m in motors]

    def _joint_angles_deg(self) -> tuple[float, ...] | None:
        sdk = self._sdk
        if sdk is None:
            return None
        message = sdk.GetArmJointMsgs()
        if not self._fresh(message, self._max_age_s):
            return None
        joints = message.joint_state
        return tuple(getattr(joints, f"joint_{i}") / 1000.0 for i in range(1, N_JOINTS + 1))

    def _pose(self) -> tuple[int, ...] | None:
        """J6 pose in SDK units (0.001 mm, 0.001 deg), or None if missing."""
        sdk = self._sdk
        if sdk is None:
            return None
        message = sdk.GetArmEndPoseMsgs()
        if not self._fresh(message, self._max_age_s):
            return None
        p = message.end_pose
        return (p.X_axis, p.Y_axis, p.Z_axis, p.RX_axis, p.RY_axis, p.RZ_axis)

    def _tool_tip_mm(self, pose: tuple[int, ...]) -> tuple[float, float, float] | None:
        """Tool tip position for a J6 pose, or None if the tool length is unset."""
        if self.tool_length_mm is None:
            return None
        offset = tool_offset_mm(pose[3:], self.tool_length_mm)
        return tuple(p / 1000.0 + o for p, o in zip(pose[:3], offset, strict=True))

    def read_state(self) -> RobotState:
        """Snapshot of what the arm reports, timestamped with the host clock.

        Anything not received recently is None. Joint angles are all-or-nothing
        because the SDK does not say which joint pair went quiet. The same goes
        for currents and temperatures: one silent motor blanks all six. The tool
        position is the tip, and is None if `tool_length_mm` was not given.

        UNVERIFIED[P7]: which joints lack current sensing. The SDK docs say
        "1.5KG" joint motors always send 0, without saying which joints those
        are, so any raw 0 is kept as 0.0 and flagged ``current_valid=False``.
        """
        if self._sdk is None:
            raise DriverConnectionError("not connected: call connect() first")

        # First, because it may wait: the positions must match the timestamp.
        low_speed = self._low_speed()
        angles = self._joint_angles_deg()
        pose = self._pose()
        tip = self._tool_tip_mm(pose) if pose is not None else None

        currents: list[float | None] = [None] * N_JOINTS
        temps: list[float | None] = [None] * N_JOINTS
        if low_speed is not None:
            for i, motor in enumerate(self._motors(low_speed)):
                if motor.can_id != 0:
                    currents[i] = motor.bus_current / 1000.0
                    temps[i] = float(motor.motor_temp)

        return RobotState(
            joint_angles_deg=angles if angles is not None else (None,) * N_JOINTS,
            joint_current_a=tuple(currents),
            joint_temp_c=tuple(temps),
            angles_valid=(angles is not None,) * N_JOINTS,
            current_valid=tuple(c is not None and c != 0 for c in currents),
            temp_valid=tuple(t is not None for t in temps),
            timestamp=self._clock(),
            tool_xyz_mm=tip if tip is not None else (None, None, None),
            tool_xyz_valid=(tip is not None,) * 3,
        )

    # -- sending -----------------------------------------------------------------

    def _record_sends(self, bus: Any) -> None:
        """Wrap the SDK's `SendCanMessage` so each frame's status is recorded.

        The SDK caches one interface per CAN name, so a reconnect sees the same
        bus object: unwrap first rather than stacking recorders.
        """
        original = getattr(bus, "_blindspot_original_send", bus.SendCanMessage)
        log = self._send_log

        def recording_send(*args: Any, **kwargs: Any) -> Any:
            status = original(*args, **kwargs)
            log.append(status)
            return status

        bus._blindspot_original_send = original
        bus.SendCanMessage = recording_send

    def _interrupted(self, epoch: object) -> str | None:
        """Why an operation started in `epoch` must not continue, or None."""
        if self._latched:
            return self._latched
        if self._sdk is None:
            return "disconnected meanwhile"
        if self._epoch is not epoch or self._disabling:
            return "disabled or reconnected meanwhile"
        return None

    def _send(self, name: str, *args: Any, frames: int = 1, epoch: object = None) -> str | None:
        """Call SDK command `name`. Return None if every frame went out.

        Commands that power or move the arm pass the `epoch` they started in.
        It is checked under the lock, so nothing of theirs can follow a stop or
        disable. Stop and disable themselves pass none and are always sent.

        A move target (`frames` > 1) always follows a mode frame. If it does not
        go out in full, the arm may hold a mix of old and new coordinates, or a
        new mode with an old target. The driver then latches and sends the
        emergency stop. THE ARM MAY SINK, see `stop()`. That is still preferred
        to motion at up to the speed cap towards an unknown target.
        """
        with self._send_lock:
            if epoch is not None and (reason := self._interrupted(epoch)):
                return reason
            sdk = self._sdk
            if sdk is None:
                return "not connected"
            success = sdk.GetCanBus().CAN_STATUS.SEND_MESSAGE_SUCCESS
            self._send_log.clear()
            error = ""
            interrupt: BaseException | None = None
            try:
                getattr(sdk, name)(*args)
            except Exception as exc:  # any SDK failure must surface as "failed"
                error = f" ({type(exc).__name__}: {exc})"
            except BaseException as exc:  # Ctrl+C: a cut-off target must still latch and stop
                if frames == 1:
                    raise
                interrupt = exc
                error = f" ({type(exc).__name__})"
            sent = sum(status == success for status in self._send_log)
            if sent == frames and not error:
                return None
            problem = f"{name}: {sent} of {frames} CAN frames sent{error}"
            if frames == 1:
                return problem
            problem = f"mode frame sent, but {problem}"
            self._latched = f"latched after an incomplete move ({problem})"
            self._enabled = False
        # Outside the lock, so that a retry never holds up another thread's stop().
        stop_problem = self._send_stop()
        if interrupt is not None:
            raise interrupt
        outcome = f"also failed: {stop_problem}" if stop_problem else "sent, the arm may sink"
        return f"{problem}; emergency stop {outcome}"

    def _send_stop(self) -> str | None:
        """Send the emergency stop, retrying briefly. Return None once it went out."""
        for attempt in range(_STOP_ATTEMPTS):
            if attempt:
                self._sleep(_POLL_INTERVAL_S)
            problem = self._send("MotionCtrl_1", _EMERGENCY_STOP, 0, 0)
            if problem is None or self._sdk is None:
                break
        return problem

    # -- lifecycle ---------------------------------------------------------------

    @property
    def is_connected(self) -> bool:
        return self._sdk is not None

    @property
    def is_enabled(self) -> bool:
        return self._enabled and not self._latched

    def connect(self) -> None:
        """Open CAN and wait for live joint feedback. Sends nothing.

        Raises `DriverConnectionError` if the port cannot be opened, the arm
        stays silent for `connect_timeout_s`, another `PiperBackend` in this
        process is using the same CAN name, or `disconnect()` is called meanwhile.
        Does nothing if already connected.
        """
        if self._sdk is not None:
            return
        with _in_use_lock:
            if _in_use.get(self.can_name) is not None:
                raise DriverConnectionError(
                    f"CAN {self.can_name!r} is already in use by a PiperBackend in this "
                    "process: disconnect() that one first"
                )
            _in_use[self.can_name] = self
        # Cleared here and not at the end, so a stop() during connect() counts.
        self._latched = None
        self._enabled = False
        self._cancel_connect = False
        try:
            self._open()
        except BaseException:
            self._release_name()
            raise

    def _release_name(self) -> None:
        with _in_use_lock:
            if _in_use.get(self.can_name) is self:
                del _in_use[self.can_name]

    def _open(self) -> None:
        sdk = None
        try:
            sdk = self._sdk_factory(self.can_name)
            stale_stamp = sdk.GetArmJointMsgs().time_stamp
            self._record_sends(sdk.GetCanBus())
            # piper_init=False: skip the SDK's parameter queries, so that
            # connecting puts no frames on the bus.
            sdk.ConnectPort(piper_init=False)

            deadline = self._monotonic() + self._connect_timeout_s
            while True:
                message = sdk.GetArmJointMsgs()
                # The SDK keeps old feedback across reconnects: require a new frame.
                if message.time_stamp != stale_stamp and self._fresh(message, self._max_age_s):
                    break
                if self._cancel_connect:
                    break
                if self._monotonic() >= deadline:
                    raise DriverConnectionError(
                        f"no joint feedback on {self.can_name!r} within "
                        f"{self._connect_timeout_s} s. Is the arm powered and wired?"
                    )
                self._sleep(_POLL_INTERVAL_S)
            with self._send_lock:  # the same lock disconnect() takes
                if self._cancel_connect:
                    raise DriverConnectionError("disconnect() was called during connect()")
                self._sdk = sdk
        except BaseException as exc:
            if sdk is not None:
                sdk.DisconnectPort()
            if isinstance(exc, DriverConnectionError) or not isinstance(exc, Exception):
                raise
            raise DriverConnectionError(f"could not open CAN {self.can_name!r}: {exc}") from exc

    def disconnect(self) -> None:
        """Close CAN. Does NOT cut motor power: an enabled arm stays energised."""
        with self._send_lock:
            sdk, self._sdk = self._sdk, None
            self._cancel_connect = True
            self._epoch = object()
            self._enabled = False
        if sdk is None:
            return
        try:
            sdk.DisconnectPort()
        finally:
            self._release_name()

    def _wait_for_power(self, name: str, want: bool, epoch: object = None) -> str:
        """Repeat SDK command `name` until all motors report `want`.

        Return "" or the problem. The SDK's Enable/DisablePiper return the state
        from *before* the call, so their return value is ignored. Feedback
        counts only if it is newer than a command that really went out.
        """
        deadline = self._monotonic() + self._enable_timeout_s
        sent_at: float | None = None
        while True:
            problem = self._send(name, epoch=epoch)
            if self._sdk is None:
                return "disconnected meanwhile"
            if epoch is not None and (reason := self._interrupted(epoch)):
                return reason
            if problem is None and sent_at is None:
                sent_at = self._clock()
            power = None
            if sent_at is not None:
                power = self._motor_power(not_before=sent_at + _POWER_CONFIRM_DELAY_S)
                if power is not None and all(p is want for p in power):
                    return ""
            if self._monotonic() >= deadline:
                if problem:
                    return problem
                return "no motor feedback" if power is None else f"motor power is {power}"
            self._sleep(_POLL_INTERVAL_S)

    def enable(self) -> None:
        """Power all six motors and confirm it from feedback.

        A `stop()`, `disable()` or `disconnect()` from another thread ends this
        at once with `DriverEnableError`.

        UNVERIFIED[P12]: how long enabling takes, and whether the arm moves or
        sags slightly as motors engage.
        """
        epoch = self._epoch  # taken before the checks: a later stop changes it
        if self._sdk is None:
            raise DriverConnectionError("not connected: call connect() first")
        if self._latched:
            raise DriverEnableError(f"{self._latched}: disconnect() and connect() first")
        problem = self._wait_for_power("EnablePiper", True, epoch)
        with self._send_lock:
            problem = problem or self._interrupted(epoch)
            if not problem:
                self._enabled = True
                return
        raise DriverEnableError(
            f"could not confirm all motors enabled: {problem}. Some motors may have power."
        )

    def disable(self) -> None:
        """Cut motor power and confirm it. THE ARM MAY DROP: call `rest()` first.

        Works without a prior `enable()`, so motors left on by another program
        can be switched off, and also after `stop()`. Raises
        `DriverDisableError` if unconfirmed.

        UNVERIFIED[P10]: whether, and how fast, the PiPER X falls when power is
        cut. The SDK says only that its reset command makes the arm fall.
        UNVERIFIED[P16]: whether this also releases the gripper, which has its
        own enable command. Only motors 1-6 are confirmed off.
        """
        with self._send_lock:
            if self._sdk is None:
                raise DriverConnectionError("not connected: call connect() first")
            self._epoch = object()
            self._enabled = False
            self._disabling += 1
        try:
            problem = self._wait_for_power("DisablePiper", False)
        finally:
            with self._send_lock:
                self._disabling -= 1
        if problem:
            raise DriverDisableError(
                f"could not confirm motors are off: {problem}. Assume the arm has power."
            )

    def stop(self) -> Decision:
        """Send the emergency stop and latch. THE ARM MAY SINK: not a hold.

        Safe to call from another thread. It waits at most for the one SDK call
        being sent, never for a whole `enable()` or `rest()`, and nothing that
        powers or moves the arm is sent after it. If the frame cannot be sent it
        is retried for about 0.1 s, then reported as failed.

        UNVERIFIED[P13]: what the PiPER X does on this command. The SDK's
        `demo/V2/README.MD` says of the same command: "Stop the robotic arm and
        allow it to descend slowly. After use, reset and re-enable twice before
        resuming normal control." That reset (code 0x02) makes the arm lose
        power and fall, so this driver never sends it. Recover by hand.
        """
        self._latched = "stopped by stop()"
        self._epoch = object()
        self._enabled = False
        if self._sdk is None:
            return failed("stop not sent: not connected")
        problem = self._send_stop()
        if problem:
            return failed(f"stop may not have reached the arm: {problem}")
        return ok("emergency stop sent, not confirmed; the arm may sink")

    # -- motion --------------------------------------------------------------------

    def _not_ready(self, allowed_status: tuple[int, ...] = (_STATUS_NORMAL,)) -> str | None:
        """Why the arm must not be commanded now, or None if it is ready.

        UNVERIFIED[P19]: what the per-motor fault bits mean on the PiPER X, and
        that none is set in normal use. The SDK does not say that a motor fault
        also changes the arm status, so any fault bit refuses the command.
        """
        sdk = self._sdk
        if sdk is None:
            return "not connected"
        if self._latched:
            return f"{self._latched}: reconnect and re-enable first"
        if not self._enabled:
            return "motors not enabled"
        motors = self._motor_status()
        if motors is None:
            return "motor state unknown (no recent feedback)"
        power = [bool(m.driver_enable_status) for m in motors]
        if not all(power):
            return f"motors not all powered: {power}"
        faults = [
            f"joint {i} {fault}"
            for i, motor in enumerate(motors, start=1)
            for fault in _MOTOR_FAULTS
            if getattr(motor, fault)
        ]
        if faults:
            return f"motor fault reported: {', '.join(faults)}"
        message = sdk.GetArmStatus()
        # Checked for freshness because the default status, 0, means "normal".
        if not self._fresh(message, self._max_age_s):
            return "arm status unknown (no recent feedback)"
        status = message.arm_status
        if int(status.ctrl_mode) not in _CTRL_MODES_ALLOWED:
            return f"arm is in control mode {status.ctrl_mode!s}"
        if int(status.arm_status) not in allowed_status:
            return f"arm status is {status.arm_status!s}"
        # A bad target leaves angle-limit bits behind, which must not block rest().
        # A joint that cannot communicate must.
        normal = int(status.arm_status) == _STATUS_NORMAL
        if status.err_code & (0xFFFF if normal else _ERR_JOINT_COMMUNICATION):
            return f"arm reports error code {status.err_code:#06x}"
        return None

    def _one_at_a_time(self, motion: Callable[..., Decision], *args: Any) -> Decision:
        """Run `motion`, or refuse at once if another one is still running.

        This keeps one command's mode/speed frame and target together.
        """
        if not self._motion_lock.acquire(blocking=False):
            return refused(_BUSY)
        try:
            return motion(*args)
        finally:
            self._motion_lock.release()

    def move(self, command: Command) -> Decision:
        """Send a straight-line move, if it is within limits and the arm is ready.

        Returns once sent. CONTINUE does not mean the arm arrived. Refused while
        another `move()`, `gripper()` or `rest()` call is running.

        The path is a straight line (MOVE L) because the workspace is a convex
        box: a line between two points inside it stays inside. A move that
        starts outside, such as the first one after `rest()`, is necessarily
        outside for part of its path: it is accepted only at
        `OUTSIDE_START_SPEED_PCT` or less, and the reason says so.

        The target is the tool tip. The measured orientation is held, since the
        contract does not define one, so the J6 target is the tip target minus a
        constant offset. J6 must stay inside the workspace too, except that it
        may be above the top, where a downward tool puts it. This refuses some
        reachable targets when the tool is tilted or horizontal.

        UNVERIFIED[P4]: that MOVE L really follows a straight line, and how it
        behaves near singularities.
        UNVERIFIED[P5]: that sending the mode and target once is enough. The
        SDK demos resend them in a loop.
        UNVERIFIED[P17]: that a mode frame alone moves nothing, so the arm holds
        still between the mode and the target (or if an interruption drops the
        target) instead of resuming an older target in the new mode.
        UNVERIFIED[P18]: that the rest of the arm stays clear of the table, the
        fixtures and itself. Only the tip and the J6 point are checked.
        UNVERIFIED[P20]: that the arm obeys the speed percentage in MOVE L, and
        what a given percentage is in mm/s. The speed cap depends on it.
        """
        return self._one_at_a_time(self._move, command)

    def _move(self, command: Command) -> Decision:
        epoch = self._epoch
        reason = move_refusal(command, self.contract, self.speed_cap_pct)
        if not reason and self.tool_length_mm is None:
            reason = "tool_length_mm is not set, so the tool tip position is unknown"
        reason = reason or self._not_ready()
        if reason:
            return refused(reason)
        pose = self._pose()
        if pose is None:
            return refused("tool pose unknown (no recent feedback), cannot hold orientation")

        outside = starts_outside(self._tool_tip_mm(pose), self.contract)
        if outside and (reason := outside_start_refusal(command)):
            return refused(reason)
        offset = tool_offset_mm(pose[3:], self.tool_length_mm)
        j6 = [round((v - o) * 1000) for v, o in zip(command.xyz_mm, offset, strict=True)]
        if reason := self._j6_refusal(j6):
            return refused(reason)

        speed = math.floor(command.speed_pct)  # whole percent, never rounded up
        problem = self._send(
            "MotionCtrl_2", _CTRL_CAN, _MOVE_L, speed, _POSITION_VELOCITY_MODE, epoch=epoch
        ) or self._send("EndPoseCtrl", *j6, *pose[3:], frames=3, epoch=epoch)
        if problem:
            return failed(problem)
        note = f"; {OUTSIDE_START_NOTE}" if outside else ""
        return ok(f"move to {command.target} sent at {speed}%, arrival not confirmed{note}")

    def _j6_refusal(self, j6_um: list[int]) -> str | None:
        """Why a J6 target (0.001 mm) is not allowed, or None."""
        bounds = self.contract.workspace_mm
        limits = (bounds.x, bounds.y, (bounds.z[0], math.inf))
        for axis, value, (lo, hi) in zip("xyz", j6_um, limits, strict=True):
            if not (lo <= value / 1000.0 <= hi):
                return (
                    f"the J6 point would be at {axis}={value / 1000.0:.1f} mm, "
                    f"outside its limits [{lo}, {hi}]"
                )
        return None

    def gripper(self, action: Literal["open", "close"]) -> Decision:
        """Send a gripper command. Returns once sent, like `move`."""
        return self._one_at_a_time(self._gripper, action)

    def _gripper(self, action: Literal["open", "close"]) -> Decision:
        epoch = self._epoch
        if action not in ("open", "close"):
            return refused(f"unknown gripper action {action!r}")
        if self.contract is None:
            return refused("no task contract loaded")
        if reason := self._not_ready():
            return refused(reason)
        width = _GRIPPER_OPEN_UM if action == "open" else _GRIPPER_CLOSED_UM
        problem = self._send(
            "GripperCtrl", width, _GRIPPER_EFFORT_MNM, _GRIPPER_ENABLE, 0, epoch=epoch
        )
        if problem:
            return failed(problem)
        return ok(f"gripper {action} sent, not confirmed")

    def rest(self) -> Decision:
        """Move all joints to 0 at 10% speed or less and wait until they arrive.

        Not limited to the task workspace: the path and end pose are outside
        it. Motors stay powered. Call `disable()` afterwards only if this
        returned CONTINUE.

        UNVERIFIED[P15]: that the joint-space path from any pose to zero is
        clear of the table, fixtures and the arm itself. Nothing checks it.
        """
        return self._one_at_a_time(self._rest)

    def _rest(self) -> Decision:
        epoch = self._epoch
        if reason := self._not_ready(_STATUS_ALLOWED_FOR_REST):
            return refused(reason)
        cap = effective_speed_cap(self.contract, self.speed_cap_pct)
        speed = math.floor(min(REST_SPEED_PCT, cap))
        if speed < MIN_SPEED_PCT:
            return refused(f"speed cap {cap}% is below the {MIN_SPEED_PCT}% minimum")
        problem = self._send(
            "MotionCtrl_2", _CTRL_CAN, _MOVE_J, speed, _POSITION_VELOCITY_MODE, epoch=epoch
        ) or self._send("JointCtrl", *([0] * N_JOINTS), frames=3, epoch=epoch)
        if problem:
            return failed(problem)

        deadline = self._monotonic() + self._rest_timeout_s
        while True:
            if reason := self._interrupted(epoch):
                return failed(f"rest move interrupted: {reason}")
            angles = self._joint_angles_deg()
            if angles is not None and all(abs(a) <= _REST_TOLERANCE_DEG for a in angles):
                return ok("at rest pose, motors still powered")
            if self._monotonic() >= deadline:
                return failed(f"rest pose not confirmed within {self._rest_timeout_s} s")
            self._sleep(_POLL_INTERVAL_S)
