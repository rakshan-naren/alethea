"""Drift sentinel: a multivariate CUSUM (MCUSUM, Crosier 1988) over witness errors.

Each trial gives one error vector x (mm, base frame). With the mean m and covariance V
of errors without drift, and S = 0 at the start:

    C = length of (S + x - m), measured with V
    S = 0                          if C <= k
    S = (S + x - m) * (1 - k / C)  otherwise
    Y = length of S, measured with V      alarm if Y > h

Small errors that all point the same way add up; random ones cancel out. k = 0.5 and h
are in units of the noise. "Length measured with V" is sqrt(v' V^-1 v); the code gets it
by first turning x into z, which has mean 0 and covariance 1.

Steady errors add up this way, but errors that alternate in direction cancel. So one error
that is far from the mean by itself is reported as well, see `Calibration.distance_limit`.

What it assumes: errors are Gaussian and independent from trial to trial, with the same
covariance everywhere. Errors of a real camera only come near that. Its mean error
depends on the place, so the mean can be kept per target (`calibrate_by_target`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from blindspot.drivers.base import is_finite_number

DEFAULT_K = 0.5
TARGET_FALSE_ALARM_RATE = 1 / 500  # alarms per trial without drift

MIN_CALIBRATION_ERRORS = 30
# Fewer leave a target's mean uncertain by more than a third of the noise. An offset of k = 0.5
# or more would add up to an alarm. Such a target gets no mean of its own.
MIN_TARGET_ERRORS = 10
# Least standard deviation per axis with a camera: a tenth of the sample contract's tolerance.
# Otherwise systematic errors far below what matters would raise alarms.
CAMERA_FLOOR_MM = 0.1
# Above this ratio of largest to smallest variance, one direction has practically no noise
# (a repeated reading, or two axes that are copies), and its error would be blown up.
MAX_CONDITION = 1e6

# One error this many standard deviations beyond the tolerance is an alarm by itself.
LARGE_ERROR_SIGMAS = 4.5

_H_PRECISION = 1e-4  # far below the chance error of h, which is about 0.03


class CalibrationError(ValueError):
    """The no-drift data cannot be used to calibrate a sentinel."""


def _error_array(errors: object) -> np.ndarray:
    try:
        array = np.asarray(errors, dtype=float)
    except (TypeError, ValueError):
        raise CalibrationError("errors must be numbers; leave missing ones out") from None
    if array.ndim != 2 or array.shape[1] < 1:
        raise CalibrationError(f"errors must be a list of vectors, got shape {array.shape}")
    if not np.isfinite(array).all():  # a None becomes NaN above
        raise CalibrationError("an error is missing or not finite; leave such trials out")
    return array


@dataclass(frozen=True)
class NoiseModel:
    """Mean (mm) and covariance (mm^2) of witness errors without drift."""

    mean: tuple[float, ...]
    covariance: tuple[tuple[float, ...], ...]
    n_errors: int  # how many errors it was estimated from

    def __post_init__(self) -> None:
        size = len(self.mean)
        covariance = np.asarray(self.covariance, dtype=float)
        if size < 1 or covariance.shape != (size, size):
            raise CalibrationError("mean and covariance do not fit together")
        if not (np.isfinite(self.mean).all() and np.isfinite(covariance).all()):
            raise CalibrationError("mean and covariance must be finite")
        if not np.allclose(covariance, covariance.T, rtol=1e-9, atol=0):
            raise CalibrationError("the covariance is not symmetric")
        variances = np.linalg.eigvalsh(covariance)
        smallest, largest = float(variances[0]), float(variances[-1])
        if not (smallest > 0 and largest <= MAX_CONDITION * smallest):
            raise CalibrationError(
                "the covariance is singular or nearly so (variances along its axes from "
                f"{smallest:.3g} to {largest:.3g} mm^2): the errors have no usable noise in "
                "some direction"
            )

    @classmethod
    def estimate(cls, errors: Sequence[Sequence[float]] | np.ndarray) -> NoiseModel:
        array = _error_array(errors)
        if len(array) < MIN_CALIBRATION_ERRORS:
            raise CalibrationError(
                f"{len(array)} errors are too few, at least {MIN_CALIBRATION_ERRORS} are needed"
            )
        covariance = np.atleast_2d(np.cov(array, rowvar=False))
        return cls(
            tuple(float(v) for v in array.mean(axis=0)),
            tuple(tuple(float(v) for v in row) for row in covariance),
            len(array),
        )

    def scaling(self) -> np.ndarray:
        """W such that z = W (x - mean) has covariance 1."""
        return np.linalg.inv(np.linalg.cholesky(np.asarray(self.covariance)))

    def standardize(self, errors: np.ndarray) -> np.ndarray:
        """z for errors of any leading shape (..., p)."""
        return (np.asarray(errors, dtype=float) - np.asarray(self.mean)) @ self.scaling().T


@dataclass(frozen=True)
class Threshold:
    """An alarm limit and the no-drift data it came from."""

    k: float
    h: float
    target_rate: float
    trials: int
    alarms: int

    def __post_init__(self) -> None:
        if not (is_finite_number(self.k) and self.k > 0):
            raise CalibrationError(f"k must be a finite number above 0, got {self.k!r}")
        if not (is_finite_number(self.h) and self.h > 0):
            raise CalibrationError(f"h must be a finite number above 0, got {self.h!r}")

    @property
    def rate(self) -> float:
        return self.alarms / self.trials


@dataclass(frozen=True)
class Calibration:
    """Everything a sentinel needs, for one noise level.

    `target_means` holds the mean error (mm) at each target that has its own. Everywhere
    else the mean of `noise` is used.
    """

    noise: NoiseModel
    threshold: Threshold
    target_means: Mapping[str, tuple[float, ...]] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        means = {name: tuple(mean) for name, mean in self.target_means.items()}
        for name, mean in means.items():
            if len(mean) != len(self.noise.mean) or not all(is_finite_number(v) for v in mean):
                raise CalibrationError(f"the mean of target {name!r} does not fit the noise model")
        object.__setattr__(self, "target_means", means)

    def mean_at(self, target: str | None) -> tuple[float, ...]:
        """The mean error at a target; the overall one if it is unknown or None."""
        return self.noise.mean if target is None else self.target_means.get(target, self.noise.mean)

    def distance_limit(self, tolerance_mm: float) -> float:
        """How far one error may be from its mean before it is an alarm by itself (mm)."""
        largest = max(row[i] for i, row in enumerate(self.noise.covariance))
        return tolerance_mm + LARGE_ERROR_SIGMAS * math.sqrt(largest)

    def to_dict(self) -> dict[str, Any]:
        """Plain data for a JSON file."""
        data = asdict(self)
        data["target_means"] = {name: list(mean) for name, mean in self.target_means.items()}
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Calibration:
        """The opposite of `to_dict`. Raises `CalibrationError` if anything is missing or bad."""
        try:
            noise, threshold = data["noise"], data["threshold"]
            return cls(
                NoiseModel(
                    tuple(noise["mean"]),
                    tuple(tuple(row) for row in noise["covariance"]),
                    noise["n_errors"],
                ),
                Threshold(**threshold),
                {name: tuple(mean) for name, mean in data["target_means"].items()},
            )
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            if isinstance(exc, CalibrationError):
                raise
            raise CalibrationError(f"not a stored calibration ({type(exc).__name__})") from exc


def calibrate_by_target(
    errors: Iterable[tuple[str, Sequence[float]]],
    threshold: Threshold,
    floor_mm: float = CAMERA_FLOOR_MM,
) -> Calibration:
    """A calibration with a mean per target, from (target, error) pairs without drift.

    The data must be free of drift: whatever is in it counts as normal from then on. A
    running sentinel never changes these means, so drift shows at every target.

    - A target with fewer than `MIN_TARGET_ERRORS` errors gets no mean of its own and is
      treated like a place that was never calibrated: with the mean of all errors.
    - The covariance is the spread around each target's own mean, over all targets, with at
      least `floor_mm` of standard deviation on each axis.
    """
    if not (is_finite_number(floor_mm) and floor_mm >= 0):
        raise CalibrationError(f"floor_mm must be a finite number >= 0, got {floor_mm!r}")
    groups: dict[str, list[Sequence[float]]] = {}
    for target, error in errors:
        if not isinstance(target, str):
            raise CalibrationError(f"every calibration error needs a target, got {target!r}")
        groups.setdefault(target, []).append(error)
    everything = _error_array([error for group in groups.values() for error in group])
    arrays = {name: _error_array(group) for name, group in groups.items()}
    free = len(everything) - len(arrays)  # one mean was taken from each target
    if free < MIN_CALIBRATION_ERRORS:
        raise CalibrationError(
            f"{len(everything)} errors at {len(arrays)} targets are too few, at least "
            f"{MIN_CALIBRATION_ERRORS} more than there are targets are needed"
        )
    spread = np.concatenate([group - group.mean(axis=0) for group in arrays.values()])
    covariance = spread.T @ spread / free
    np.fill_diagonal(covariance, np.maximum(np.diag(covariance), floor_mm**2))
    noise = NoiseModel(
        tuple(float(v) for v in everything.mean(axis=0)),
        tuple(tuple(float(v) for v in row) for row in covariance),
        len(everything),
    )
    means = {
        name: tuple(float(v) for v in group.mean(axis=0))
        for name, group in arrays.items()
        if len(group) >= MIN_TARGET_ERRORS
    }
    return Calibration(noise, threshold, means)


@dataclass(frozen=True)
class SentinelReading:
    statistic: float  # infinite if the error was too large to work with
    limit: float

    @property
    def alarm(self) -> bool:
        return self.statistic > self.limit


# -- many runs at once -------------------------------------------------------------------------


def advance(state: np.ndarray, z: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray]:
    """One trial for many runs. `state` and `z` are (runs, p). Returns the new state and Y."""
    total = state + z
    length = np.sqrt(np.einsum("ij,ij->i", total, total))
    statistic = np.maximum(length - k, 0.0)
    # Same as 1 - k / C above k and 0 below it, without dividing by zero.
    factor = statistic / np.maximum(length, k)
    return total * factor[:, None], statistic


def count_alarms(z: np.ndarray, k: float, h: float, stop_after: int | None = None) -> np.ndarray:
    """Alarms per run for `z` of shape (trials, runs, p). Each alarm restarts that run at 0.

    With `stop_after`, counting ends early once there are more alarms than that in all.
    """
    state = np.zeros(z.shape[1:])
    alarms = np.zeros(z.shape[1], dtype=np.int64)
    for row in z:
        state, statistic = advance(state, row, k)
        alarm = statistic > h
        alarms += alarm
        state[alarm] = 0.0
        if stop_after is not None and alarm.any() and alarms.sum() > stop_after:
            break
    return alarms


def calibrate_threshold(
    z: np.ndarray, target_rate: float = TARGET_FALSE_ALARM_RATE, k: float = DEFAULT_K
) -> Threshold:
    """The smallest h with at most `target_rate` alarms per trial on no-drift data.

    `z` holds standardized errors (trials, runs, p), other ones than the noise model was
    estimated from.
    """
    if z.ndim != 3 or not np.isfinite(z).all():
        raise CalibrationError("z must be finite numbers of shape (trials, runs, p)")
    if not 0 < target_rate < 1:
        raise CalibrationError(f"target_rate must be between 0 and 1, got {target_rate}")
    trials = z.shape[0] * z.shape[1]
    allowed = math.floor(trials * target_rate)
    if allowed < 1:
        raise CalibrationError(f"{trials} trials are too few for a rate of {target_rate}")

    def alarms(h: float) -> int:
        return int(count_alarms(z, k, h, stop_after=allowed).sum())

    low, high = 0.0, 1.0
    while alarms(high) > allowed:
        low, high = high, high * 2
    while high - low > _H_PRECISION:
        middle = (low + high) / 2
        if alarms(middle) > allowed:
            low = middle
        else:
            high = middle
    return Threshold(k, high, target_rate, trials, alarms(high))


# -- one run -------------------------------------------------------------------------------------


class DriftSentinel:
    """Watches one robot. Give it one error per trial; it never fills in a missing one."""

    def __init__(self, calibration: Calibration) -> None:
        self.calibration = calibration
        self._size = len(calibration.noise.mean)
        self._scaling = calibration.noise.scaling()
        self.reset()

    def reset(self) -> None:
        """Forget all evidence so far (S = 0)."""
        self._state = np.zeros((1, self._size))

    def update(self, error_mm: Sequence[float], target: str | None = None) -> SentinelReading:
        """Add one trial, made at `target` (None: a place that was not calibrated).

        Raises ValueError, and changes nothing, for an error that is missing or not
        finite. A finite error too large to calculate with is an alarm.
        """
        if len(error_mm) != self._size or not all(is_finite_number(v) for v in error_mm):
            raise ValueError(f"the error must be {self._size} finite numbers")
        difference = np.asarray(error_mm, dtype=float) - self.calibration.mean_at(target)
        threshold = self.calibration.threshold
        with np.errstate(over="ignore", invalid="ignore"):
            z = self._scaling @ difference
            state, statistic = advance(self._state, z[None, :], threshold.k)
        if not (np.isfinite(state).all() and np.isfinite(statistic).all()):
            return SentinelReading(math.inf, threshold.h)  # the evidence so far is kept
        self._state = state
        return SentinelReading(float(statistic[0]), threshold.h)
