"""Layer 2 calibration experiment: a placeholder CUSUM-style drift detector
and a (sigma_mm, rho_mm) sweep that estimates trials-to-detection.

This is explicitly NOT the full MCUSUM sentinel (a future Layer 7) -- it is
a minimal one-sided scalar CUSUM used only to get a rough, reproducible
sense of how detection time trades off against noise (sigma) and drift
rate (rho). See DECISIONS.md for the k/h choices and the search process
that produced them.

Detection signal: the CUSUM here runs on the *observed-vs-claimed*
distance for each trial (``distance(observed_position_mm,
claimed_position_mm)``), NOT on `TrialRecord.error_mm` (which is the TRUE
error, `distance(true_position_mm, claimed_position_mm)`). This is a
deliberate choice -- the TRUE error is exactly 0 under `rho_mm=0` /
witness-noise-only in this simulation (there is no drift to produce a true
error), so it could never produce false alarms; the *observed* signal
(which includes witness noise) is a stand-in for what a real reality-
witness/drift-sentinel would actually have available to monitor, and is
what lets the no-drift sweep below produce a nonzero false-alarm rate.
"""

from __future__ import annotations

import csv
import itertools
from pathlib import Path

import numpy as np

from blindspot.core.config import get_rng
from blindspot.core.models import TrialRecord
from blindspot.sim.injectors import DriftInjector, WitnessNoiseInjector
from blindspot.sim.simulated_arm import SimulatedArm
from blindspot.sim.trial_runner import run_trials

# CUSUM slack k: half of the place-samples contract's tolerance_mm (1.0mm).
# A conventional k = delta/2 choice; also, at the default sigma_mm below,
# it sits just above the in-control mean of the noise-only observed error
# (~1.6 * sigma_mm for 3 iid Normal(0, sigma_mm) axes combined via L2
# norm), which is what keeps the no-drift false-alarm rate low instead of
# runaway.
DEFAULT_K = 0.5

# CUSUM alarm threshold h, chosen via the grid search documented in
# DECISIONS.md: at sigma_mm=DEFAULT_SIGMA_MM_FOR_H (0.3mm) and k=DEFAULT_K,
# h=2.45 produced 41 alarms over 20000 no-drift trials (rate ~= 1/488),
# close to the "~1 per 500 trials" target.
DEFAULT_H = 2.45

# The ONE sigma_mm value DEFAULT_H above was actually calibrated at. `h` is
# a single global threshold reused across every sigma_mm in the sweep grid
# (see `default_sweep_grid`) -- it is NOT re-tuned per sigma (a known,
# documented limitation; see DECISIONS.md). At sigma_mm values above this
# one, the detector's no-drift false-alarm rate is much higher than the
# "~1 per 500 trials" target this threshold was tuned for, so sweep rows at
# sigma_mm > DEFAULT_SIGMA_MM_FOR_H are increasingly false-alarm-dominated
# rather than reflecting a clean drift-vs-noise detection-time relationship.
DEFAULT_SIGMA_MM_FOR_H = 0.3

# Trial cap used by the detection sweep: large enough that even small
# rho_mm / large sigma_mm combinations reliably detect (or conclusively
# fail to, within a reasonable budget), small enough that a 30-condition
# sweep finishes in low tens of seconds.
DEFAULT_TRIAL_CAP = 2000


def observed_errors(records: list[TrialRecord]) -> list[float]:
    """Per-trial observed-vs-claimed L2 distance -- the CUSUM's input signal."""
    return [
        float(np.linalg.norm(np.array(r.observed_position_mm) - np.array(r.claimed_position_mm)))
        for r in records
    ]


def cusum_first_alarm(
    errors: list[float], k: float = DEFAULT_K, h: float = DEFAULT_H
) -> int | None:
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


def cusum_alarm_count(errors: list[float], k: float = DEFAULT_K, h: float = DEFAULT_H) -> int:
    """Count how many times the CUSUM alarms over `errors`, resetting S to 0 after each alarm.

    Used (with a long no-drift sequence) to estimate a false-alarm RATE,
    as opposed to `cusum_first_alarm`'s single "how long until the first
    alarm" question used by the detection-time sweep.
    """
    s = 0.0
    alarms = 0
    for err in errors:
        s = max(0.0, s + (err - k))
        if s > h:
            alarms += 1
            s = 0.0
    return alarms


def estimate_false_alarm_rate(
    n_trials: int,
    sigma_mm: float,
    k: float = DEFAULT_K,
    h: float = DEFAULT_H,
    rng: np.random.Generator | None = None,
) -> float:
    """Run `n_trials` no-drift (rho_mm=0) trials at `sigma_mm` and return alarms / n_trials."""
    arm = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=sigma_mm, rng=rng))
    records = run_trials(n_trials, arm)
    errors = observed_errors(records)
    return cusum_alarm_count(errors, k=k, h=h) / n_trials


def trials_to_detection(
    sigma_mm: float,
    rho_mm: float,
    k: float = DEFAULT_K,
    h: float = DEFAULT_H,
    trial_cap: int = DEFAULT_TRIAL_CAP,
    rng: np.random.Generator | None = None,
) -> tuple[int, bool]:
    """Run trials (drift + noise both enabled) until the CUSUM alarms or `trial_cap` is hit.

    Returns ``(trials_to_detection, detected)``. When the detector never
    alarms within `trial_cap` trials, this returns ``(trial_cap, False)``
    -- the trial cap doubles as the "never detected" sentinel value, with
    `detected=False` disambiguating it from a genuine detection that
    happened to land exactly on the cap.
    """
    drift = DriftInjector(rho_mm=rho_mm, enabled=rho_mm > 0, rng=rng)
    witness = WitnessNoiseInjector(sigma_mm=sigma_mm, enabled=sigma_mm > 0, rng=rng)
    arm = SimulatedArm(drift=drift, witness_noise=witness)
    records = run_trials(trial_cap, arm)
    errors = observed_errors(records)
    alarm_idx = cusum_first_alarm(errors, k=k, h=h)
    if alarm_idx is None:
        return trial_cap, False
    return alarm_idx, True


def default_sweep_grid() -> list[tuple[float, float]]:
    """The default (sigma_mm, rho_mm) grid used by `run_sweep`: 5 sigmas x 6 rhos = 30 points."""
    sigmas = [0.1, 0.3, 0.5, 0.75, 1.0]
    rhos = [0.0, 0.05, 0.1, 0.2, 0.5, 1.0]
    return list(itertools.product(sigmas, rhos))


def run_sweep(
    grid: list[tuple[float, float]] | None = None,
    k: float = DEFAULT_K,
    h: float = DEFAULT_H,
    trial_cap: int = DEFAULT_TRIAL_CAP,
    rng: np.random.Generator | None = None,
) -> list[dict]:
    """Run `trials_to_detection` for every (sigma_mm, rho_mm) pair in `grid`.

    Returns a list of row dicts with keys: sigma_mm, rho_mm,
    trials_to_detection, detected.
    """
    if grid is None:
        grid = default_sweep_grid()
    if rng is None:
        rng = get_rng()

    rows = []
    for sigma_mm, rho_mm in grid:
        n, detected = trials_to_detection(sigma_mm, rho_mm, k=k, h=h, trial_cap=trial_cap, rng=rng)
        rows.append(
            {
                "sigma_mm": sigma_mm,
                "rho_mm": rho_mm,
                "trials_to_detection": n,
                "detected": detected,
            }
        )
    return rows


def write_csv(rows: list[dict], path: str | Path) -> Path:
    """Write sweep rows to a CSV with columns: sigma_mm, rho_mm, trials_to_detection, detected."""
    path = Path(path)
    fieldnames = ["sigma_mm", "rho_mm", "trials_to_detection", "detected"]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def fit_power_law(rows: list[dict]) -> tuple[float, float]:
    """Fit H = a * (sigma_mm / rho_mm)^b via log-log linear regression.

    Only uses rows where `detected` is true and `rho_mm > 0` (a log of
    ratio-to-rho is undefined at rho_mm=0, and an undetected run gives no
    real detection-time data point). Returns ``(a, b)``.

    Raises:
        ValueError: if fewer than 2 usable rows are available to fit.
    """
    xs = []
    ys = []
    for row in rows:
        if not row["detected"] or row["rho_mm"] <= 0:
            continue
        ratio = row["sigma_mm"] / row["rho_mm"]
        if ratio <= 0 or row["trials_to_detection"] <= 0:
            continue
        xs.append(np.log(ratio))
        ys.append(np.log(row["trials_to_detection"]))

    if len(xs) < 2:
        raise ValueError(
            "fit_power_law: need at least 2 detected rows with rho_mm > 0 to fit, "
            f"got {len(xs)}"
        )

    b, log_a = np.polyfit(xs, ys, 1)
    a = float(np.exp(log_a))
    return a, float(b)
