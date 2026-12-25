"""Layer 2 calibration experiment: a placeholder CUSUM-style drift detector
and a (sigma_mm, rho_mm) sweep that estimates trials-to-detection.

This is explicitly NOT the full MCUSUM sentinel (a future Layer 7) -- it is
a minimal one-sided scalar CUSUM used only to get a rough, reproducible
sense of how detection time trades off against noise (sigma) and drift
rate (rho).

Detection signal: the CUSUM runs on the *observed-vs-claimed* distance for
each trial (``distance(observed_position_mm, claimed_position_mm)``), NOT on
`TrialRecord.error_mm` (the TRUE error), which is exactly 0 without drift and
so could never produce a false alarm. The observed signal is what a real
reality witness would actually have available.

Per-sigma calibration: the CUSUM slack ``k`` and threshold ``h`` are
calibrated SEPARATELY for every sigma_mm, each from no-drift runs at that
sigma_mm (see `calibrate_threshold`). There is no global threshold: the
in-control distribution of the observed error scales with sigma_mm, so a
threshold tuned at one sigma gives a wildly wrong false-alarm rate at another.

False-alarm attribution: every drift run is paired with a "twin" run that
replays the identical witness-noise draws with drift disabled. An alarm is
counted as a false alarm (noise-driven, not a true detection) if the twin
also alarms at or before the same trial -- i.e. the alarm would have happened
without any drift. On rho_mm = 0 rows every alarm is a false alarm.
"""

from __future__ import annotations

import csv
import itertools
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from blindspot.core.config import Config, get_rng, set_seed
from blindspot.core.models import TrialRecord
from blindspot.sim.injectors import DriftInjector, WitnessNoiseInjector
from blindspot.sim.simulated_arm import SimulatedArm
from blindspot.sim.trial_runner import run_trials

# Slack k = mu0 + K_SD_MULTIPLIER * sd0, where mu0/sd0 are the in-control
# mean/sd of the observed error at that sigma: the textbook CUSUM reference
# value for detecting a mean shift of one in-control standard deviation.
K_SD_MULTIPLIER = 0.5

TARGET_FALSE_ALARM_RATE = 1.0 / 500.0

# No-drift trials per sigma used to calibrate h (~100 expected alarms at the
# target rate, so the in-sample rate is resolved to roughly +/-10%).
DEFAULT_CALIBRATION_TRIALS = 50_000

DEFAULT_TRIAL_CAP = 2000

_BISECTION_ITERATIONS = 60

CSV_FIELDS = [
    "sigma_mm",
    "rho_mm",
    "k_mm",
    "h_mm",
    "trials_to_detection",
    "detected",
    "false_alarm",
    "twin_alarm_trial",
]

THRESHOLD_CSV_FIELDS = [
    "sigma_mm",
    "k_mm",
    "h_mm",
    "mu0_mm",
    "sd0_mm",
    "calibration_trials",
    "calibration_alarms",
    "calibration_false_alarm_rate",
    "holdout_trials",
    "holdout_alarms",
    "holdout_false_alarm_rate",
]


@dataclass(frozen=True)
class CusumThreshold:
    """CUSUM parameters calibrated on no-drift data at one sigma_mm."""

    sigma_mm: float
    k_mm: float
    h_mm: float
    mu0_mm: float
    sd0_mm: float
    calibration_trials: int
    calibration_alarms: int

    @property
    def calibration_false_alarm_rate(self) -> float:
        return self.calibration_alarms / self.calibration_trials


@dataclass(frozen=True)
class DetectionResult:
    trials_to_detection: int
    detected: bool
    false_alarm: bool
    twin_alarm_trial: int | None


@dataclass(frozen=True)
class PowerLawFit:
    a: float
    b: float
    r_squared: float
    n_points: int


def child_rng(rng: np.random.Generator | None = None) -> np.random.Generator:
    """Derive an independent generator from the shared seeded source.

    Lets one condition's noise stream be replayed exactly (for the no-drift
    twin) while staying fully determined by the global seed.
    """
    parent = rng if rng is not None else get_rng()
    return Config(seed=int(parent.integers(0, 2**63 - 1))).rng


def observed_errors(records: list[TrialRecord]) -> list[float]:
    """Per-trial observed-vs-claimed L2 distance -- the CUSUM's input signal."""
    return [
        float(np.linalg.norm(np.array(r.observed_position_mm) - np.array(r.claimed_position_mm)))
        for r in records
    ]


def cusum_first_alarm(errors: list[float], k: float, h: float) -> int | None:
    """Run the one-sided CUSUM ``S_n = max(0, S_{n-1} + (err_n - k))`` once.

    Returns the (0-based) index of the first trial at which ``S_n > h``, or
    `None` if the threshold is never crossed.
    """
    s = 0.0
    for i, err in enumerate(errors):
        s = max(0.0, s + (err - k))
        if s > h:
            return i
    return None


def cusum_alarm_count(errors: list[float], k: float, h: float) -> int:
    """Count CUSUM alarms over `errors`, resetting S to 0 after each alarm."""
    s = 0.0
    alarms = 0
    for err in errors:
        s = max(0.0, s + (err - k))
        if s > h:
            alarms += 1
            s = 0.0
    return alarms


def no_drift_errors(
    n_trials: int, sigma_mm: float, rng: np.random.Generator | None = None
) -> list[float]:
    """Observed-error signal for `n_trials` witness-noise-only (rho_mm=0) trials."""
    arm = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=sigma_mm, rng=rng))
    return observed_errors(run_trials(n_trials, arm))


def _calibrate_h(errors: list[float], k: float, target_alarms: int, scale: float) -> float:
    """Smallest h (to bisection precision) with at most `target_alarms` alarms on `errors`."""
    lo = 0.0
    hi = max(scale, 1e-12)
    while cusum_alarm_count(errors, k, hi) > target_alarms:
        lo = hi
        hi *= 2.0
    for _ in range(_BISECTION_ITERATIONS):
        mid = 0.5 * (lo + hi)
        if cusum_alarm_count(errors, k, mid) > target_alarms:
            lo = mid
        else:
            hi = mid
    return hi


def calibrate_threshold(
    sigma_mm: float,
    n_trials: int = DEFAULT_CALIBRATION_TRIALS,
    target_rate: float = TARGET_FALSE_ALARM_RATE,
    k_sd_multiplier: float = K_SD_MULTIPLIER,
    rng: np.random.Generator | None = None,
) -> CusumThreshold:
    """Calibrate k and h on no-drift data at `sigma_mm` for ~`target_rate` false alarms/trial."""
    if not sigma_mm > 0:
        raise ValueError(
            f"calibrate_threshold: sigma_mm must be > 0 (a noise-free witness has no "
            f"false-alarm rate to calibrate), got {sigma_mm}"
        )
    if n_trials <= 0:
        raise ValueError(f"calibrate_threshold: n_trials must be > 0, got {n_trials}")
    if not 0 < target_rate < 1:
        raise ValueError(f"calibrate_threshold: target_rate must be in (0, 1), got {target_rate}")
    if n_trials * target_rate < 1:
        raise ValueError(
            f"calibrate_threshold: n_trials * target_rate must be >= 1 (at least one expected "
            f"alarm to calibrate against), got {n_trials} * {target_rate} = "
            f"{n_trials * target_rate}"
        )

    errors = no_drift_errors(n_trials, sigma_mm, rng=rng)
    mu0 = float(np.mean(errors))
    sd0 = float(np.std(errors, ddof=1))
    k = mu0 + k_sd_multiplier * sd0
    target_alarms = round(n_trials * target_rate)
    h = _calibrate_h(errors, k, target_alarms, scale=sd0)
    return CusumThreshold(
        sigma_mm=sigma_mm,
        k_mm=k,
        h_mm=h,
        mu0_mm=mu0,
        sd0_mm=sd0,
        calibration_trials=n_trials,
        calibration_alarms=cusum_alarm_count(errors, k, h),
    )


def calibrate_thresholds(
    sigmas: list[float],
    n_trials: int = DEFAULT_CALIBRATION_TRIALS,
    target_rate: float = TARGET_FALSE_ALARM_RATE,
    rng: np.random.Generator | None = None,
) -> dict[float, CusumThreshold]:
    """Calibrate one independent CusumThreshold per distinct sigma_mm."""
    return {
        sigma: calibrate_threshold(sigma, n_trials, target_rate, rng=child_rng(rng))
        for sigma in sorted(set(sigmas))
    }


def estimate_false_alarm_rate(
    n_trials: int,
    sigma_mm: float,
    k: float,
    h: float,
    rng: np.random.Generator | None = None,
) -> float:
    """Run `n_trials` no-drift trials at `sigma_mm` and return alarms / n_trials."""
    return cusum_alarm_count(no_drift_errors(n_trials, sigma_mm, rng=rng), k, h) / n_trials


def trials_to_detection(
    sigma_mm: float,
    rho_mm: float,
    threshold: CusumThreshold,
    trial_cap: int = DEFAULT_TRIAL_CAP,
    rng: np.random.Generator | None = None,
) -> DetectionResult:
    """Run drift + noise trials until the CUSUM alarms or `trial_cap` is hit.

    `trials_to_detection` counts trials consumed, so an alarm on the first
    trial is 1. When the detector never alarms, it is `trial_cap` with
    `detected=False`. The no-drift twin replays the same noise draws to decide
    whether the alarm is a false alarm (see module docstring).
    """
    if threshold.sigma_mm != sigma_mm:
        raise ValueError(
            f"trials_to_detection: threshold was calibrated at sigma_mm="
            f"{threshold.sigma_mm}, not {sigma_mm}"
        )
    seed = int((rng if rng is not None else get_rng()).integers(0, 2**63 - 1))

    def run(drift_rho: float) -> int | None:
        noise_rng = Config(seed=seed).rng
        arm = SimulatedArm(
            drift=DriftInjector(rho_mm=drift_rho, enabled=drift_rho > 0),
            witness_noise=WitnessNoiseInjector(sigma_mm=sigma_mm, rng=noise_rng),
        )
        errors = observed_errors(run_trials(trial_cap, arm))
        return cusum_first_alarm(errors, threshold.k_mm, threshold.h_mm)

    alarm_idx = run(rho_mm)
    twin_idx = alarm_idx if rho_mm == 0 else run(0.0)
    if alarm_idx is None:
        return DetectionResult(trial_cap, False, False, _to_trials(twin_idx))
    false_alarm = twin_idx is not None and twin_idx <= alarm_idx
    return DetectionResult(alarm_idx + 1, True, false_alarm, _to_trials(twin_idx))


def _to_trials(idx: int | None) -> int | None:
    return None if idx is None else idx + 1


def default_sweep_grid() -> list[tuple[float, float]]:
    """5 sigmas x 7 rhos = 35 conditions: 30 with drift plus a rho=0 control per sigma."""
    sigmas = [0.1, 0.3, 0.5, 0.75, 1.0]
    rhos = [0.0, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0]
    return list(itertools.product(sigmas, rhos))


def run_sweep(
    grid: list[tuple[float, float]],
    thresholds: dict[float, CusumThreshold],
    trial_cap: int = DEFAULT_TRIAL_CAP,
    rng: np.random.Generator | None = None,
) -> list[dict]:
    """Run `trials_to_detection` for every grid pair, using that sigma's own threshold."""
    missing = sorted({sigma for sigma, _ in grid} - set(thresholds))
    if missing:
        raise ValueError(f"run_sweep: no calibrated threshold for sigma_mm={missing}")

    rows = []
    for sigma_mm, rho_mm in grid:
        th = thresholds[sigma_mm]
        result = trials_to_detection(sigma_mm, rho_mm, th, trial_cap=trial_cap, rng=rng)
        rows.append(
            {
                "sigma_mm": sigma_mm,
                "rho_mm": rho_mm,
                "k_mm": th.k_mm,
                "h_mm": th.h_mm,
                "trials_to_detection": result.trials_to_detection,
                "detected": result.detected,
                "false_alarm": result.false_alarm,
                "twin_alarm_trial": result.twin_alarm_trial,
            }
        )
    return rows


def write_csv(rows: list[dict], path: str | Path) -> Path:
    """Write sweep rows to a CSV with columns `CSV_FIELDS` (a None twin alarm is left blank)."""
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def write_thresholds_csv(rows: list[dict], path: str | Path) -> Path:
    """Write per-sigma calibration rows with columns `THRESHOLD_CSV_FIELDS`."""
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=THRESHOLD_CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def fit_power_law(rows: list[dict], include_false_alarms: bool = False) -> PowerLawFit:
    """Fit H = a * (sigma_mm / rho_mm)^b by least squares in log-log space.

    Uses rows that detected with rho_mm > 0 and, unless `include_false_alarms`,
    were not false alarms. `r_squared` is the coefficient of determination of
    the log-log fit.

    Raises:
        ValueError: if fewer than 2 usable rows are available to fit.
    """
    xs = []
    ys = []
    for row in rows:
        if not row["detected"] or row["rho_mm"] <= 0:
            continue
        if row.get("false_alarm") and not include_false_alarms:
            continue
        if row["sigma_mm"] <= 0 or row["trials_to_detection"] <= 0:
            continue
        xs.append(np.log(row["sigma_mm"] / row["rho_mm"]))
        ys.append(np.log(row["trials_to_detection"]))

    if len(xs) < 2:
        raise ValueError(
            "fit_power_law: need at least 2 usable detected rows with rho_mm > 0 to fit, "
            f"got {len(xs)}"
        )

    x = np.array(xs)
    y = np.array(ys)
    b, log_a = np.polyfit(x, y, 1)
    residuals = y - (b * x + log_a)
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r_squared = 1.0 - float(np.sum(residuals**2)) / ss_tot if ss_tot > 0 else float("nan")
    return PowerLawFit(a=float(np.exp(log_a)), b=float(b), r_squared=r_squared, n_points=len(xs))


@dataclass(frozen=True)
class PipelineResult:
    """Everything one full calibration run (calibrate + held-out check + sweep) produced."""

    seed: int
    thresholds: dict[float, CusumThreshold]
    holdout_alarms: dict[float, int] | None
    holdout_trials: int
    rows: list[dict]


def run_pipeline(
    seed: int,
    grid: list[tuple[float, float]] | None = None,
    n_calibration_trials: int = DEFAULT_CALIBRATION_TRIALS,
    trial_cap: int = DEFAULT_TRIAL_CAP,
    check_holdout: bool = True,
) -> PipelineResult:
    """Run the full calibration experiment from `set_seed(seed)`.

    Order of draws from the shared generator: one child stream per sigma for
    calibration, one per sigma for the held-out check, then the sweep. With
    `check_holdout=False` the held-out child streams are still drawn (but not
    run), so the sweep sees exactly the same seeds as a run with the check on.
    """
    set_seed(seed)
    rng = get_rng()
    grid = default_sweep_grid() if grid is None else grid
    sigmas = sorted({sigma for sigma, _ in grid})

    thresholds = calibrate_thresholds(sigmas, n_trials=n_calibration_trials, rng=rng)

    holdout_alarms: dict[float, int] | None = {} if check_holdout else None
    for sigma in sigmas:
        holdout_rng = child_rng(rng)
        if holdout_alarms is not None:
            th = thresholds[sigma]
            holdout = no_drift_errors(n_calibration_trials, sigma, rng=holdout_rng)
            holdout_alarms[sigma] = cusum_alarm_count(holdout, th.k_mm, th.h_mm)

    rows = run_sweep(grid, thresholds, trial_cap=trial_cap, rng=rng)
    return PipelineResult(seed, thresholds, holdout_alarms, n_calibration_trials, rows)
