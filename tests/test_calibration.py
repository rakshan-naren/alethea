from pathlib import Path

import numpy as np
import pytest

from blindspot.core.config import set_seed
from blindspot.sim.calibration import (
    cusum_alarm_count,
    cusum_first_alarm,
    fit_power_law,
    run_sweep,
    trials_to_detection,
    write_csv,
)

# A small sweep, NOT the full 30-condition/2000-cap sweep -- kept tiny so the
# test suite stays fast (<2s for this module).
SMALL_GRID = [(0.1, 0.0), (0.1, 1.0), (0.5, 0.0), (0.5, 1.0)]
SMALL_CAP = 100


def test_cusum_first_alarm_detects_a_clear_shift():
    # A clear, large, sustained shift well above k should alarm quickly.
    errors = [5.0] * 20
    idx = cusum_first_alarm(errors, k=0.5, h=2.0)
    assert idx is not None
    assert idx < 5


def test_cusum_first_alarm_never_fires_on_pure_zero_signal():
    errors = [0.0] * 200
    idx = cusum_first_alarm(errors, k=0.5, h=2.0)
    assert idx is None


def test_cusum_alarm_count_resets_after_each_alarm():
    # Repeating large-shift blocks should trigger multiple alarms, not just one.
    errors = [5.0] * 10 + [0.0] * 10 + [5.0] * 10
    count = cusum_alarm_count(errors, k=0.5, h=2.0)
    assert count >= 2


def test_trials_to_detection_alarms_sooner_with_large_drift_than_no_drift():
    set_seed(42)
    n_large_drift, detected_large = trials_to_detection(
        sigma_mm=0.3, rho_mm=2.0, trial_cap=SMALL_CAP
    )
    assert detected_large is True
    assert n_large_drift < SMALL_CAP

    set_seed(42)
    n_no_drift, detected_no_drift = trials_to_detection(
        sigma_mm=0.1, rho_mm=0.0, trial_cap=SMALL_CAP
    )
    # With small noise and no drift, detection should either never happen
    # within the small cap, or happen much later than the large-drift case.
    assert (not detected_no_drift) or (n_no_drift > n_large_drift)


def test_run_sweep_and_write_csv_small(tmp_path: Path):
    set_seed(42)
    rows = run_sweep(grid=SMALL_GRID, trial_cap=SMALL_CAP)

    assert len(rows) == len(SMALL_GRID)
    for row in rows:
        assert set(row.keys()) == {"sigma_mm", "rho_mm", "trials_to_detection", "detected"}
        assert isinstance(row["detected"], bool)
        assert 0 < row["trials_to_detection"] <= SMALL_CAP

    csv_path = tmp_path / "calibration_results.csv"
    written = write_csv(rows, csv_path)
    assert written == csv_path
    assert csv_path.exists()

    lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
    assert lines[0] == "sigma_mm,rho_mm,trials_to_detection,detected"
    assert len(lines) == 1 + len(SMALL_GRID)  # header + one row per condition


def test_fit_power_law_runs_on_synthetic_data_and_returns_two_finite_floats():
    # Perfectly synthetic data obeying H = 4.0 * (sigma/rho)^0.6 exactly.
    a_true, b_true = 4.0, 0.6
    rows = []
    for sigma_mm, rho_mm in [(0.2, 0.1), (0.4, 0.1), (0.2, 0.4), (0.8, 0.1), (0.4, 0.4)]:
        ratio = sigma_mm / rho_mm
        h = a_true * ratio**b_true
        rows.append(
            {
                "sigma_mm": sigma_mm,
                "rho_mm": rho_mm,
                "trials_to_detection": h,
                "detected": True,
            }
        )

    a_fit, b_fit = fit_power_law(rows)
    assert np.isfinite(a_fit)
    assert np.isfinite(b_fit)
    assert a_fit == pytest.approx(a_true, rel=1e-6)
    assert b_fit == pytest.approx(b_true, rel=1e-6)


def test_fit_power_law_raises_with_insufficient_data():
    with pytest.raises(ValueError):
        fit_power_law(
            [{"sigma_mm": 0.1, "rho_mm": 0.1, "trials_to_detection": 5, "detected": True}]
        )
