"""Layer 2 simulated robot arm.

`SimulatedArm` is a concrete `Robot` (see `blindspot.core.robot`) that
stands in for the real AgileX PiPER X driver. It tracks three separate
positions:

- *claimed* (``_claimed_position_mm``): what the (simulated) driver
  reports it did. Set exactly to the commanded target on every `move()`
  call -- the simulated driver always "believes" it succeeded.
- *true* (``_true_position_mm``): ground truth. Separate from claimed; a
  `DriftInjector`, if supplied, silently pushes this away from claimed
  over time.
- *observed* (via `get_observed_position_mm`): a camera-analog reading,
  computed as true position + `WitnessNoiseInjector` noise (if supplied).
  Never derived from claimed.

Position-vs-joint-angle simplification: this is a simple position-space
simulation, not full joint kinematics. `read_state()` represents "joint
angles" as a minimal 3-slot projection of the xyz position (one slot per
axis) rather than true per-joint forward/inverse kinematics -- see
DECISIONS.md. `joint_current_a`/`joint_temp_c` are not physically modeled;
they are filled with constant placeholder values (and are still subject to
the "missing" spoof mode, which can null them out like any other field).
"""

from __future__ import annotations

from typing import Literal

from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.core.robot import Robot
from blindspot.sim.injectors import DriftInjector, SpoofInjector, WitnessNoiseInjector

# Number of "joint-like" slots used by the position-space simplification:
# one per Cartesian axis (x, y, z). See module docstring / DECISIONS.md.
N_JOINTS = 3

_PLACEHOLDER_CURRENT_A = 0.0
_PLACEHOLDER_TEMP_C = 30.0


class SimulatedArm(Robot):
    """A simulated AgileX-PiPER-X-class arm with pluggable fault injectors."""

    def __init__(
        self,
        contract: TaskContract | None = None,
        drift: DriftInjector | None = None,
        witness_noise: WitnessNoiseInjector | None = None,
        spoof: SpoofInjector | None = None,
        initial_position_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        self.contract = contract
        self.drift = drift
        self.witness_noise = witness_noise
        self.spoof = spoof

        self._claimed_position_mm: tuple[float, float, float] = tuple(initial_position_mm)
        self._true_position_mm: tuple[float, float, float] = tuple(initial_position_mm)
        self._t: float = 0.0
        self._last_flag: str | None = None
        # Cache of the most recent `get_observed_position_mm()` draw -- see
        # `get_last_observed_position_mm()` below and DECISIONS.md's
        # "one witness-noise draw per trial" fix.
        self._cached_observed_position_mm: tuple[float, float, float] | None = None

    # -- position accessors --------------------------------------------------

    def get_claimed_position_mm(self) -> tuple[float, float, float]:
        """What the (simulated) driver reports it did. Always exact."""
        return self._claimed_position_mm

    def get_true_position_mm(self) -> tuple[float, float, float]:
        """Ground truth position, independent of what is claimed."""
        return self._true_position_mm

    def get_observed_position_mm(self) -> tuple[float, float, float]:
        """Camera-analog reading: true position + witness noise (never claimed).

        Draws a FRESH witness-noise sample (if `witness_noise` is configured)
        every time this is called -- this is the one and only place that
        draws from the witness-noise RNG. The result is cached as "the
        current trial's observed reading" so that
        `get_last_observed_position_mm()` can hand the SAME value to a
        second consumer (e.g. the trial runner) without triggering another
        draw. Call this at most once per trial/step if a single, consistent
        "observed reading for this trial" is required elsewhere.
        """
        if self.witness_noise is not None:
            observed = self.witness_noise.apply(self._true_position_mm)
        else:
            observed = self._true_position_mm
        self._cached_observed_position_mm = observed
        return observed

    def get_last_observed_position_mm(self) -> tuple[float, float, float]:
        """Return the most recently drawn observed reading WITHOUT drawing a new one.

        This is the cached result of the last `get_observed_position_mm()`
        call (made, in the normal trial-runner flow, by `read_state()`).
        Use this to consume "this trial's observed reading" a second time
        (e.g. to populate `TrialRecord.observed_position_mm`) without
        doubling witness-noise RNG draws per trial -- see DECISIONS.md.
        If `get_observed_position_mm()` has never been called yet, falls
        back to computing (and caching) one now.
        """
        if self._cached_observed_position_mm is None:
            return self.get_observed_position_mm()
        return self._cached_observed_position_mm

    @property
    def sim_time(self) -> float:
        """Simulated clock: the number of `step()` calls so far."""
        return self._t

    def consume_last_flag(self) -> str | None:
        """Return (and clear) the spoof flag, if any, set by the last `read_state()` call."""
        flag, self._last_flag = self._last_flag, None
        return flag

    # -- time stepping ---------------------------------------------------------

    def step(self) -> None:
        """Advance one trial: apply the drift injector (if any) to true position.

        Integration point for drift (see DECISIONS.md): the `DriftInjector`
        owns a persistent cumulative per-axis offset; stepping it advances
        that offset by `rho_mm`, and this arm re-derives true position as
        ``claimed + offset`` so that a later `move()` to a new target
        carries the already-accumulated offset forward.
        """
        if self.drift is not None:
            offset = self.drift.step()
            self._true_position_mm = tuple(
                c + o for c, o in zip(self._claimed_position_mm, offset, strict=True)
            )
        self._t += 1.0

    # -- Robot ABC ---------------------------------------------------------------

    def move(self, command: Command) -> Decision:
        """Claim success exactly at the commanded target; true position may lag.

        True position is recomputed as ``target + current cumulative drift
        offset`` -- the simulated driver drives toward the target, but
        physically ends up off by however much the drift injector has
        silently accumulated so far.
        """
        self._claimed_position_mm = command.xyz_mm
        offset = self.drift.offset_mm if self.drift is not None else (0.0, 0.0, 0.0)
        self._true_position_mm = tuple(
            c + o for c, o in zip(self._claimed_position_mm, offset, strict=True)
        )
        return Decision(decision=DecisionType.CONTINUE, reason=f"moved to {command.target}")

    def gripper(self, action: Literal["open", "close"]) -> Decision:
        return Decision(decision=DecisionType.CONTINUE, reason=f"gripper {action}")

    def read_state(self) -> RobotState:
        """Return a `RobotState` built from the observed position, subject to spoofing.

        Builds the genuine state from `get_observed_position_mm()`, then --
        if a `SpoofInjector` is active -- substitutes the replay/stale/
        missing reading in its place and records which fired via
        `consume_last_flag()`.
        """
        observed = self.get_observed_position_mm()
        genuine = RobotState(
            joint_angles_deg=tuple(observed),
            joint_current_a=(_PLACEHOLDER_CURRENT_A,) * N_JOINTS,
            joint_temp_c=(_PLACEHOLDER_TEMP_C,) * N_JOINTS,
            angles_valid=(True,) * N_JOINTS,
            current_valid=(True,) * N_JOINTS,
            temp_valid=(True,) * N_JOINTS,
            timestamp=self._t,
        )
        if self.spoof is not None and self.spoof.enabled:
            reported, flag = self.spoof.apply(genuine)
            self._last_flag = flag
            return reported
        self._last_flag = None
        return genuine
