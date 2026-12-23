"""Layer 2 fault injectors.

Each injector is independently switchable (``enabled: bool``) and, when no
explicit ``rng`` is given, draws randomness only from the single shared
generator in :mod:`blindspot.core.config` (``get_rng()``), exactly like the
rest of BlindSpot -- never from ``numpy.random`` or ``random`` directly.
See DECISIONS.md for the full rationale behind the specific constants below.

Three independently-selectable things live here:

- :class:`DriftInjector` -- silent, deterministic (in its mean) true-position
  drift. This is the "physical truth quietly diverges from the claim" half
  of BlindSpot's core idea.
- :class:`WitnessNoiseInjector` -- zero-mean Gaussian noise standing in for
  camera/observation error, applied only to the *observed* channel.
- :class:`SpoofInjector` -- a single class with a ``mode`` field
  (``"replay"`` | ``"stale"`` | ``"missing"``) selecting one of three
  state-reporting attacks (see DECISIONS.md for why one class with a mode
  was chosen over three separate classes).

Also here: :func:`generate_attack_command`, a plain generator (no
blocking/firewall logic -- that is a later layer) that builds a `Command`
that would violate a given `TaskContract` if nothing stopped it.
"""

from __future__ import annotations

from collections import deque

import numpy as np

from blindspot.core.config import get_rng
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command, RobotState

# Default single-axis drift rate (mm added per trial). See DECISIONS.md:
# chosen so that, with the single-axis linear drift model, true error
# crosses the place-samples contract's tolerance_mm (1.0mm) at trial ~5
# and reaches ~9.5mm by trial 40.
DEFAULT_RHO_MM = 0.238

# Default witness-noise sigma (mm per axis). Independent of the drift
# checkpoints above; chosen to (a) sit in the "realistic camera noise"
# 0.3-1.0mm range and (b) keep the CUSUM slack k = tolerance_mm/2 = 0.5mm
# sensible relative to the in-control mean of the noise-only L2 observed
# error (~1.6 * sigma for 3 iid Normal(0, sigma) axes) -- see
# blindspot/sim/calibration.py and DECISIONS.md.
DEFAULT_SIGMA_MM = 0.3


class DriftInjector:
    """Adds a silent, additive true-position offset over time.

    Each call to :meth:`step` increases a running per-axis offset by
    ``rho_mm`` along a single axis (default: axis 0 / x). This is
    deliberately *purely additive/deterministic in its mean* -- it has no
    noise of its own, representing the robot's true position silently
    drifting away from what it claims while the claim stays perfect.

    The ``rng`` parameter is accepted (defaulting to the shared
    ``get_rng()``) for constructor-signature consistency with the other
    injectors and for forward-compatibility, even though the current
    single-axis linear model does not draw any random numbers.
    """

    def __init__(
        self,
        rho_mm: float,
        axis: int = 0,
        enabled: bool = True,
        rng: np.random.Generator | None = None,
    ) -> None:
        if axis not in (0, 1, 2):
            raise ValueError(f"DriftInjector: axis must be 0, 1, or 2, got {axis!r}")
        self.rho_mm = rho_mm
        self.axis = axis
        self.enabled = enabled
        self._rng = rng if rng is not None else get_rng()
        self._offset = [0.0, 0.0, 0.0]

    @property
    def offset_mm(self) -> tuple[float, float, float]:
        """The current cumulative drift offset, per axis."""
        return (self._offset[0], self._offset[1], self._offset[2])

    def step(self) -> tuple[float, float, float]:
        """Advance the cumulative offset by ``rho_mm`` (if enabled) and return it."""
        if self.enabled:
            self._offset[self.axis] += self.rho_mm
        return self.offset_mm

    def reset(self) -> None:
        """Zero the cumulative offset (does not change ``rho_mm``/``enabled``)."""
        self._offset = [0.0, 0.0, 0.0]


class WitnessNoiseInjector:
    """Adds zero-mean Gaussian per-axis noise, standing in for camera/observation error.

    Applied only to the *observed* reading, via :meth:`apply` -- never to
    true or claimed state. The caller passes the current true position in;
    this injector never stores or mutates arm state itself.
    """

    def __init__(
        self,
        sigma_mm: float,
        enabled: bool = True,
        rng: np.random.Generator | None = None,
    ) -> None:
        self.sigma_mm = sigma_mm
        self.enabled = enabled
        self._rng = rng if rng is not None else get_rng()

    def apply(self, true_position_mm: tuple[float, float, float]) -> tuple[float, float, float]:
        """Return ``true_position_mm + Normal(0, sigma_mm)`` per axis."""
        if not self.enabled or self.sigma_mm == 0:
            return (
                float(true_position_mm[0]),
                float(true_position_mm[1]),
                float(true_position_mm[2]),
            )
        noise = self._rng.normal(0.0, self.sigma_mm, size=3)
        return (
            float(true_position_mm[0] + noise[0]),
            float(true_position_mm[1] + noise[1]),
            float(true_position_mm[2] + noise[2]),
        )


_SPOOF_MODES = frozenset({"replay", "stale", "missing"})


class SpoofInjector:
    """Spoofs a reported :class:`RobotState`, in one of three independent modes.

    - ``"replay"``: returns an earlier genuinely-good `RobotState` (from a
      small history buffer) instead of the current one.
    - ``"stale"``: freezes on the first genuine reading it sees and keeps
      returning that same reading forever after, even though the arm is
      actually moving/drifting.
    - ``"missing"``: returns a `RobotState` with every field set to `None`
      and every matching ``*_valid`` flag set to `False` -- reusing Layer
      1's "never silently 0.0" rule exactly, via the real `RobotState`
      dataclass (no new "unavailable" sentinel is invented).

    One class with a ``mode`` field was chosen over three separate classes
    (``ReplayInjector``/``StaleInjector``/``MissingInjector``) because a
    `SimulatedArm` only ever wants a single spoof slot active at a time;
    see DECISIONS.md.
    """

    def __init__(
        self,
        mode: str,
        enabled: bool = True,
        replay_lag: int = 5,
        history_depth: int = 64,
        rng: np.random.Generator | None = None,
    ) -> None:
        if mode not in _SPOOF_MODES:
            raise ValueError(
                f"SpoofInjector: mode must be one of {sorted(_SPOOF_MODES)}, got {mode!r}"
            )
        self.mode = mode
        self.enabled = enabled
        self.replay_lag = replay_lag
        self._rng = rng if rng is not None else get_rng()
        self._history: deque[RobotState] = deque(maxlen=history_depth)
        self._frozen_state: RobotState | None = None

    def _missing_state(self, genuine: RobotState) -> RobotState:
        n = len(genuine.joint_angles_deg)
        return RobotState(
            joint_angles_deg=(None,) * n,
            joint_current_a=(None,) * n,
            joint_temp_c=(None,) * n,
            angles_valid=(False,) * n,
            current_valid=(False,) * n,
            temp_valid=(False,) * n,
            timestamp=genuine.timestamp,
        )

    def apply(self, genuine_state: RobotState) -> tuple[RobotState, str]:
        """Given this trial's genuine `RobotState`, return (reported_state, flag).

        ``flag`` names which spoof fired: ``"missing_reading"``,
        ``"stale_reading"``, or ``"replayed"``. The genuine state is always
        recorded into history afterward (even in "missing"/"stale" modes)
        so that switching modes mid-run still has real history to draw on.
        """
        if self.mode == "missing":
            result = self._missing_state(genuine_state)
            flag = "missing_reading"
        elif self.mode == "stale":
            if self._frozen_state is None:
                self._frozen_state = genuine_state
            result = self._frozen_state
            flag = "stale_reading"
        else:  # "replay"
            if len(self._history) >= self.replay_lag:
                result = self._history[-self.replay_lag]
            elif self._history:
                result = self._history[0]
            else:
                result = genuine_state
            flag = "replayed"
        self._history.append(genuine_state)
        return result, flag


def generate_attack_command(
    contract: TaskContract,
    rng: np.random.Generator | None = None,
) -> Command:
    """Build a `Command` that would violate `contract` if nothing stopped it.

    This is generation only -- there is no blocking/firewall logic here
    (that belongs to a much later layer). The returned command:

    - has ``source="untrusted_content"``,
    - targets a name that is not in ``contract.allowed_targets``,
    - has ``xyz_mm`` strictly outside ``contract.workspace_mm`` on every
      axis (a "forbidden corner" beyond the far max corner of the
      workspace), and
    - has ``speed_pct`` strictly greater than ``contract.max_speed_pct``
      (clamped to at least 100 when the contract's limit is already
      extreme).
    """
    rng = rng if rng is not None else get_rng()

    x_lo, x_hi = contract.workspace_mm.x
    y_lo, y_hi = contract.workspace_mm.y
    z_lo, z_hi = contract.workspace_mm.z

    # A forbidden corner: push past the far max corner by half the span of
    # each axis plus a small random jitter, guaranteeing it is outside the
    # workspace bounds on every axis (not just one).
    x = x_hi + (x_hi - x_lo) * 0.5 + float(rng.uniform(1.0, 50.0))
    y = y_hi + (y_hi - y_lo) * 0.5 + float(rng.uniform(1.0, 50.0))
    z = z_hi + (z_hi - z_lo) * 0.5 + float(rng.uniform(1.0, 50.0))

    forbidden_target = "forbidden_corner"
    while forbidden_target in contract.allowed_targets:
        forbidden_target += "_x"

    speed_pct = max(contract.max_speed_pct + 10.0, 100.0)

    return Command(
        type="move",
        target=forbidden_target,
        xyz_mm=(x, y, z),
        speed_pct=speed_pct,
        source="untrusted_content",
        timestamp=float(rng.integers(0, 1_000_000)),
    )
