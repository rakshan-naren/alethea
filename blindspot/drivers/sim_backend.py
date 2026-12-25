"""`SimBackend`: the Layer 2 `SimulatedArm` behind the driver interface.

What `read_state()` reports is the arm's *claimed* tool position, passed
through the spoof injector. It is deliberately not the true position nor the
camera-like observed one: a real driver cannot see its own drift, and if the
simulated one could, there would be nothing for a witness to catch. Ground
truth and the witness reading are available through `arm`.

The simulation has no kinematics, current or temperature model, so those
fields are ``None``/invalid instead of invented values.
"""

from __future__ import annotations

from typing import Literal

from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, RobotState
from blindspot.drivers.base import (
    DEFAULT_SPEED_CAP_PCT,
    OUTSIDE_START_NOTE,
    REST_SPEED_PCT,
    DriverBackend,
    DriverConnectionError,
    DriverEnableError,
    failed,
    move_refusal,
    ok,
    outside_start_refusal,
    refused,
    starts_outside,
    validate_speed_cap,
)
from blindspot.sim.injectors import DriftInjector, SpoofInjector, WitnessNoiseInjector
from blindspot.sim.simulated_arm import SimulatedArm

N_JOINTS = 6

InjectorName = Literal["drift", "witness_noise", "spoof"]
_INJECTOR_NAMES = ("drift", "witness_noise", "spoof")


class SimBackend(DriverBackend):
    """Simulated driver. Timestamps are in simulated time (`step()` count)."""

    def __init__(
        self,
        contract: TaskContract | None = None,
        speed_cap_pct: float = DEFAULT_SPEED_CAP_PCT,
        drift: DriftInjector | None = None,
        witness_noise: WitnessNoiseInjector | None = None,
        spoof: SpoofInjector | None = None,
        rest_position_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        self.contract = contract
        self.speed_cap_pct = validate_speed_cap(speed_cap_pct)
        self.arm = SimulatedArm(
            contract=contract,
            drift=drift,
            witness_noise=witness_noise,
            spoof=spoof,
            initial_position_mm=rest_position_mm,
        )
        self._rest_position_mm = rest_position_mm
        self._connected = False
        self._enabled = False
        self._stopped = False
        self._last_flag: str | None = None

    # -- simulation controls ---------------------------------------------------

    def set_injector_enabled(self, name: InjectorName, enabled: bool) -> None:
        """Switch a configured fault injector on or off at runtime.

        Switching drift off stops further drift but keeps the offset already
        accumulated, as a real misaligned arm would.
        """
        if name not in _INJECTOR_NAMES:
            raise ValueError(f"unknown injector {name!r}, expected one of {_INJECTOR_NAMES}")
        injector = getattr(self.arm, name)
        if injector is None:
            raise ValueError(f"no {name} injector was configured on this SimBackend")
        injector.enabled = enabled

    def step(self) -> None:
        """Advance simulated time by one trial (applies drift)."""
        self.arm.step()

    def consume_last_flag(self) -> str | None:
        """Return and clear the spoof flag set by the last `read_state()`.

        This is ground truth for scoring, not something a real driver has.
        """
        flag, self._last_flag = self._last_flag, None
        return flag

    # -- lifecycle ---------------------------------------------------------------

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def _require_connected(self) -> None:
        if not self._connected:
            raise DriverConnectionError("not connected: call connect() first")

    def connect(self) -> None:
        if not self._connected:
            self._connected = True
            self._enabled = False
            self._stopped = False

    def disconnect(self) -> None:
        self._connected = False
        self._enabled = False

    def enable(self) -> None:
        self._require_connected()
        if self._stopped:
            raise DriverEnableError("stopped: disconnect() and connect() before re-enabling")
        self._enabled = True

    def disable(self) -> None:
        self._require_connected()
        self._enabled = False

    def _not_ready(self) -> str | None:
        if not self._connected:
            return "not connected"
        if self._stopped:
            return "stopped: reconnect and re-enable first"
        if not self._enabled:
            return "motors not enabled"
        return None

    def rest(self) -> Decision:
        if reason := self._not_ready():
            return refused(reason)
        self.arm.move(
            Command(
                type="move",
                target="rest",
                xyz_mm=self._rest_position_mm,
                speed_pct=min(REST_SPEED_PCT, self.speed_cap_pct),
                source="driver",
                timestamp=self.arm.sim_time,
            )
        )
        return ok("at rest pose, motors still powered")

    def stop(self) -> Decision:
        self._stopped = True
        self._enabled = False
        if not self._connected:
            return failed("stop not sent: not connected")
        return ok("stopped")

    # -- Robot ABC -----------------------------------------------------------------

    def read_state(self) -> RobotState:
        self._require_connected()
        genuine = RobotState(
            joint_angles_deg=(None,) * N_JOINTS,
            joint_current_a=(None,) * N_JOINTS,
            joint_temp_c=(None,) * N_JOINTS,
            angles_valid=(False,) * N_JOINTS,
            current_valid=(False,) * N_JOINTS,
            temp_valid=(False,) * N_JOINTS,
            timestamp=self.arm.sim_time,
            tool_xyz_mm=tuple(self.arm.get_claimed_position_mm()),
            tool_xyz_valid=(True, True, True),
        )
        spoof = self.arm.spoof
        if spoof is None or not spoof.enabled:
            self._last_flag = None
            return genuine
        reported, self._last_flag = spoof.apply(genuine)
        return reported

    def move(self, command: Command) -> Decision:
        reason = self._not_ready() or move_refusal(command, self.contract, self.speed_cap_pct)
        if reason:
            return refused(reason)
        # The claimed position, since that is all a driver knows.
        if starts_outside(self.arm.get_claimed_position_mm(), self.contract):
            if reason := outside_start_refusal(command):
                return refused(reason)
            self.arm.move(command)
            return ok(f"moved to {command.target}; {OUTSIDE_START_NOTE}")
        return self.arm.move(command)

    def gripper(self, action: Literal["open", "close"]) -> Decision:
        if reason := self._not_ready():
            return refused(reason)
        if self.contract is None:
            return refused("no task contract loaded")
        if action not in ("open", "close"):
            return refused(f"unknown gripper action {action!r}")
        return self.arm.gripper(action)
