from pathlib import Path

import numpy as np
import pytest

from blindspot.core.config import Config, set_seed
from blindspot.sim.calibration import (
    CSV_FIELDS,
    CusumThreshold,
    calibrate_threshold,
    calibrate_thresholds,
    child_rng,
    cusum_alarm_count,
    cusum_first_alarm,
    estimate_false_alarm_rate,
    fit_power_law,
    no_drift_errors,
    run_pipeline,
    run_sweep,
    trials_to_detection,
    write_csv,
)
from blindspot.sim.injectors import DriftInjector, WitnessNoiseInjector
from blindspot.sim.simulated_arm import SimulatedArm
from blindspot.sim.trial_runner import run_trials

SMALL_GRID = [(0.1, 0.0), (0.1, 1.0), (0.5, 0.0), (0.5, 1.0)]
SMALL_CAP = 100
SMALL_CALIBRATION_TRIALS = 5000

# The pre-fix global parameters, kept here only to show why one threshold
# cannot serve every sigma.
OLD_GLOBAL_K = 0.5
OLD_GLOBAL_H = 2.45


def _small_thresholds(sigmas):
    return calibrate_thresholds(sigmas, n_trials=SMALL_CALIBRATION_TRIALS)


def test_cusum_first_alarm_detects_a_clear_shift():
    idx = cusum_first_alarm([5.0] * 20, k=0.5, h=2.0)
    assert idx is not None
    assert idx < 5


def test_cusum_first_alarm_never_fires_on_pure_zero_signal():
    assert cusum_first_alarm([0.0] * 200, k=0.5, h=2.0) is None


def test_cusum_alarm_count_resets_after_each_alarm():
    # k=0, h=5, steps of 3: with reset S goes 3, 6 (alarm, reset), 3, 6 (alarm) ...
    # Without reset S would stay above h, giving 2 and 3 alarms respectively.
    assert cusum_alarm_count([3.0] * 3, k=0.0, h=5.0) == 1
    assert cusum_alarm_count([3.0] * 4, k=0.0, h=5.0) == 2


def test_false_alarm_rate_holds_at_two_different_sigmas():
    """Calibrate at two sigmas an order of magnitude apart, then check the rate
    on independent held-out no-drift data (in-sample it matches by construction)."""
    set_seed(42)
    n = 20_000
    thresholds = {}
    for sigma in (0.1, 1.0):
        th = calibrate_threshold(sigma, n_trials=n, rng=child_rng())
        thresholds[sigma] = th
        alarms = cusum_alarm_count(
            no_drift_errors(n, sigma, rng=child_rng()), th.k_mm, th.h_mm
        )
        # 40 alarms expected. The held-out count varies by more than Poisson noise
        # (sd ~6.3) because h itself is estimated from a 40-alarm sample: across
        # 300 seed x sigma cases the held-out count had sd ~9.1 (~sqrt(40 + 40)).
        # 40 +/- 3 * 9.1 gives [13, 67].
        assert 13 <= alarms <= 67, f"sigma={sigma}: {alarms} held-out alarms in {n} trials"

    # k and h genuinely differ per sigma (they scale with the noise level).
    assert thresholds[1.0].k_mm > 5 * thresholds[0.1].k_mm
    assert thresholds[1.0].h_mm > 5 * thresholds[0.1].h_mm

    # The old single global k/h is badly wrong at sigma=1.0.
    old_rate = estimate_false_alarm_rate(5000, 1.0, OLD_GLOBAL_K, OLD_GLOBAL_H, rng=child_rng())
    assert old_rate > 1 / 50


def test_calibrate_threshold_hits_target_in_sample():
    set_seed(7)
    th = calibrate_threshold(0.3, n_trials=10_000)
    assert th.calibration_alarms == 20  # round(10_000 / 500)
    assert th.calibration_false_alarm_rate == pytest.approx(1 / 500)
    assert th.k_mm > th.mu0_mm > 0
    assert th.sd0_mm > 0
    assert th.h_mm > 0


@pytest.mark.parametrize("sigma", [0.0, -0.1])
def test_calibrate_threshold_rejects_nonpositive_sigma(sigma):
    with pytest.raises(ValueError, match="sigma_mm"):
        calibrate_threshold(sigma, n_trials=100)


def test_calibrate_threshold_rejects_too_few_trials_for_target_rate():
    # 100 trials at 1/500 is 0.2 expected alarms: refuse rather than silently
    # calibrating to 1 alarm / 100 trials.
    with pytest.raises(ValueError, match="n_trials \\* target_rate"):
        calibrate_threshold(0.3, n_trials=100)
    with pytest.raises(ValueError, match="n_trials \\* target_rate"):
        calibrate_threshold(0.3, n_trials=499)


def test_calibration_is_deterministic_under_fixed_seed():
    set_seed(3)
    a = calibrate_thresholds([0.2, 0.6], n_trials=3000)
    set_seed(3)
    b = calibrate_thresholds([0.2, 0.6], n_trials=3000)
    assert a == b


def test_twin_run_replays_identical_noise():
    """The false-alarm twin is only valid if it sees the exact same noise draws."""
    seed = 1234

    def noise(rho):
        arm = SimulatedArm(
            drift=DriftInjector(rho_mm=rho, enabled=rho > 0),
            witness_noise=WitnessNoiseInjector(sigma_mm=0.5, rng=Config(seed=seed).rng),
        )
        return [
            tuple(o - t for o, t in zip(r.observed_position_mm, r.true_position_mm, strict=True))
            for r in run_trials(50, arm)
        ]

    # Equal up to float rounding of (true + noise) - true.
    np.testing.assert_allclose(noise(0.3), noise(0.0), rtol=0, atol=1e-12)


def test_trials_to_detection_counts_trials_not_indices():
    set_seed(42)
    # k=0, h=0: the first trial's observed error is > 0, so S > h at index 0.
    # That is 1 trial consumed (the old 0-based code returned 0).
    th = CusumThreshold(0.5, k_mm=0.0, h_mm=0.0, mu0_mm=0.8, sd0_mm=0.3,
                        calibration_trials=1, calibration_alarms=1)
    result = trials_to_detection(0.5, 0.1, th, trial_cap=SMALL_CAP)
    assert result.detected
    assert result.trials_to_detection == 1
    assert result.twin_alarm_trial == 1


def test_trials_to_detection_flags_no_drift_alarm_as_false_alarm():
    set_seed(42)
    # A deliberately tiny h so the no-drift run alarms almost at once.
    th = CusumThreshold(0.5, k_mm=0.0, h_mm=0.01, mu0_mm=0.8, sd0_mm=0.3,
                        calibration_trials=1, calibration_alarms=1)
    result = trials_to_detection(0.5, 0.0, th, trial_cap=SMALL_CAP)
    assert result.detected
    assert result.false_alarm
    assert result.twin_alarm_trial == result.trials_to_detection


def test_trials_to_detection_rejects_threshold_from_other_sigma():
    th = CusumThreshold(0.3, 1.0, 1.0, 0.5, 0.2, 10, 1)
    with pytest.raises(ValueError, match="calibrated at sigma_mm"):
        trials_to_detection(0.5, 0.1, th)


def test_large_drift_detects_sooner_than_no_drift():
    set_seed(42)
    thresholds = _small_thresholds([0.3])
    drift = trials_to_detection(0.3, 2.0, thresholds[0.3], trial_cap=SMALL_CAP)
    still = trials_to_detection(0.3, 0.0, thresholds[0.3], trial_cap=SMALL_CAP)
    assert drift.detected and not drift.false_alarm
    assert (not still.detected) or still.trials_to_detection > drift.trials_to_detection


def test_run_sweep_requires_threshold_for_every_sigma():
    set_seed(42)
    thresholds = _small_thresholds([0.1])
    with pytest.raises(ValueError, match="no calibrated threshold"):
        run_sweep(SMALL_GRID, thresholds, trial_cap=SMALL_CAP)


def test_run_sweep_uses_per_sigma_thresholds_and_writes_csv(tmp_path: Path):
    set_seed(42)
    thresholds = _small_thresholds([0.1, 0.5])
    rows = run_sweep(SMALL_GRID, thresholds, trial_cap=SMALL_CAP)

    assert len(rows) == len(SMALL_GRID)
    for row in rows:
        assert set(row) == set(CSV_FIELDS)
        assert row["k_mm"] == thresholds[row["sigma_mm"]].k_mm
        assert row["h_mm"] == thresholds[row["sigma_mm"]].h_mm
        assert 1 <= row["trials_to_detection"] <= SMALL_CAP
        if row["rho_mm"] == 0 and row["detected"]:
            assert row["false_alarm"]

    csv_path = write_csv(rows, tmp_path / "calibration_results.csv")
    lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
    assert lines[0] == ",".join(CSV_FIELDS)
    assert len(lines) == 1 + len(SMALL_GRID)


def test_run_pipeline_sweep_is_independent_of_holdout_check():
    """Skipping the held-out check (as the seed-spread runs do) must not shift the
    sweep's RNG draws, so seed 42 in the spread reproduces the headline run."""
    kwargs = dict(grid=SMALL_GRID, n_calibration_trials=SMALL_CALIBRATION_TRIALS,
                  trial_cap=SMALL_CAP)
    with_check = run_pipeline(42, check_holdout=True, **kwargs)
    without = run_pipeline(42, check_holdout=False, **kwargs)
    assert without.holdout_alarms is None
    assert set(with_check.holdout_alarms) == {0.1, 0.5}
    assert with_check.thresholds == without.thresholds
    assert with_check.rows == without.rows
    assert run_pipeline(43, check_holdout=False, **kwargs).rows != without.rows


def _synthetic_rows(a_true, b_true, noise=None):
    rows = []
    pairs = [(0.2, 0.1), (0.4, 0.1), (0.2, 0.4), (0.8, 0.1), (0.4, 0.4), (1.0, 0.05)]
    for i, (sigma_mm, rho_mm) in enumerate(pairs):
        h = a_true * (sigma_mm / rho_mm) ** b_true
        if noise is not None:
            h *= float(np.exp(noise[i]))
        rows.append({"sigma_mm": sigma_mm, "rho_mm": rho_mm, "trials_to_detection": h,
                     "detected": True, "false_alarm": False})
    return rows


def test_fit_power_law_recovers_exact_synthetic_parameters():
    fit = fit_power_law(_synthetic_rows(4.0, 0.6))
    assert fit.a == pytest.approx(4.0, rel=1e-6)
    assert fit.b == pytest.approx(0.6, rel=1e-6)
    assert fit.r_squared == pytest.approx(1.0)
    assert fit.n_points == 6


def test_fit_power_law_r_squared_below_one_with_noise():
    fit = fit_power_law(_synthetic_rows(4.0, 0.6, noise=[0.3, -0.2, 0.1, -0.3, 0.25, -0.1]))
    assert 0 < fit.r_squared < 1


def test_fit_power_law_excludes_false_alarms_unless_asked():
    rows = _synthetic_rows(4.0, 0.6)
    rows.append({"sigma_mm": 0.5, "rho_mm": 0.05, "trials_to_detection": 1000,
                 "detected": True, "false_alarm": True})
    assert fit_power_law(rows).n_points == 6
    assert fit_power_law(rows, include_false_alarms=True).n_points == 7


def test_fit_power_law_raises_with_insufficient_data():
    with pytest.raises(ValueError):
        fit_power_law([{"sigma_mm": 0.1, "rho_mm": 0.1, "trials_to_detection": 5,
                        "detected": True, "false_alarm": False}])


def test_no_drift_errors_are_nonnegative_and_scale_with_sigma():
    set_seed(5)
    small = no_drift_errors(2000, 0.1)
    large = no_drift_errors(2000, 1.0)
    assert min(small) >= 0
    assert np.mean(large) == pytest.approx(10 * np.mean(small), rel=0.1)
