"""MCUSUM against a plain, separate implementation, and its calibration."""

import math

import numpy as np
import pytest

from blindspot.core.config import Config
from blindspot.sim.injectors import WitnessNoiseInjector
from blindspot.witness import experiment as ex
from blindspot.witness.sentinel import (
    Calibration,
    CalibrationError,
    DriftSentinel,
    NoiseModel,
    SentinelReading,
    Threshold,
    advance,
    calibrate_by_target,
    calibrate_threshold,
    count_alarms,
)

COV = ((0.04, 0.01, 0.0), (0.01, 0.09, -0.02), (0.0, -0.02, 1.0))
MODEL = NoiseModel((0.1, -0.2, 0.5), COV, 1000)
CALIBRATION = Calibration(MODEL, Threshold(0.5, 8.1, 0.002, 1000, 2))


def plain_mcusum(errors, mean, covariance, k):
    """Crosier's formulas as printed, with the inverse covariance and no scaling."""
    inverse = np.linalg.inv(np.array(covariance))
    s = [0.0] * len(mean)
    out = []
    for x in errors:
        v = [si + xi - mi for si, xi, mi in zip(s, x, mean, strict=True)]
        c = math.sqrt(sum(v[i] * inverse[i][j] * v[j] for i in range(3) for j in range(3)))
        s = [0.0] * 3 if c <= k else [vi * (1 - k / c) for vi in v]
        out.append(math.sqrt(sum(s[i] * inverse[i][j] * s[j] for i in range(3) for j in range(3))))
    return out


def test_statistic_matches_the_plain_formulas():
    rng = Config(3).rng
    errors = rng.multivariate_normal(MODEL.mean, COV, size=200) + [0.05, 0, 0]
    sentinel = DriftSentinel(CALIBRATION)
    got = [sentinel.update([float(v) for v in e]).statistic for e in errors]
    assert got == pytest.approx(plain_mcusum(errors, MODEL.mean, COV, 0.5), abs=1e-9)
    assert min(got) == 0.0 and max(got) > 1


def test_many_runs_at_once_match_single_runs():
    z = Config(4).rng.normal(0.2, 1, size=(300, 5, 3))
    expected = []
    for run in range(5):
        state, alarms = np.zeros((1, 3)), 0
        for row in z[:, run]:
            state, y = advance(state, row[None], 0.5)
            if y[0] > 4:
                alarms, state = alarms + 1, np.zeros((1, 3))
        expected.append(alarms)
    assert count_alarms(z, 0.5, 4.0).tolist() == expected
    assert sum(expected) > 0


def test_known_in_control_run_length():
    # From memory, not looked up: p = 2, k = 0.5, h = 5.50 gives about 200.
    rng = Config(1).rng
    state, length, done = np.zeros((4000, 2)), np.zeros(4000), np.zeros(4000, bool)
    trial = 0
    while not done.all():
        trial += 1
        state, y = advance(state, rng.standard_normal((4000, 2)), 0.5)
        new = (y > 5.5) & ~done
        length[new], done = trial, done | new
    assert length.mean() == pytest.approx(200, rel=0.08)


def test_threshold_holds_on_other_data():
    rng = Config(11).rng
    threshold = calibrate_threshold(rng.standard_normal((1000, 400, 3)))
    assert threshold.rate <= 1 / 500 and threshold.alarms >= 790
    fresh = count_alarms(rng.standard_normal((1000, 400, 3)), threshold.k, threshold.h).sum()
    assert fresh / 400_000 == pytest.approx(1 / 500, rel=0.2)


@pytest.mark.parametrize(
    "errors",
    [
        [[1.0, 2.0, 3.0]] * 50,  # no noise at all
        [[i % 7, 2.0 * (i % 7), i % 5] for i in range(50)],  # two axes are copies
        [[i % 7, i % 5, i % 3] for i in range(10)],  # too few
        [[i % 7, i % 5, None] for i in range(50)],
        [[i % 7, i % 5, math.nan] for i in range(50)],
        [[i % 7, i % 5, math.inf] for i in range(50)],
        [1.0, 2.0],
    ],
)
def test_unusable_calibration_data_is_refused(errors):
    with pytest.raises(CalibrationError):
        NoiseModel.estimate(errors)


@pytest.mark.parametrize("bad", [(None, 0.0, 0.0), (math.nan, 0, 0), (0, math.inf, 0), (0, 0)])
def test_an_unusable_error_changes_nothing(bad):
    one, two = DriftSentinel(CALIBRATION), DriftSentinel(CALIBRATION)
    one.update((1.0, 0.0, 0.0))
    two.update((1.0, 0.0, 0.0))
    with pytest.raises(ValueError):
        one.update(bad)
    assert one.update((1.0, 0.0, 0.0)) == two.update((1.0, 0.0, 0.0))


def test_reset_forgets_the_evidence():
    sentinel = DriftSentinel(CALIBRATION)
    first = sentinel.update((2.0, 0.0, 0.0))
    sentinel.update((2.0, 0.0, 0.0))
    sentinel.reset()
    assert sentinel.update((2.0, 0.0, 0.0)) == first


def test_the_alarm_limit_is_the_limit():
    assert SentinelReading(8.01, 8.0).alarm and not SentinelReading(8.0, 8.0).alarm


def test_an_error_too_large_to_calculate_with_is_an_alarm():
    one, two = DriftSentinel(CALIBRATION), DriftSentinel(CALIBRATION)
    for huge in (1e160, -1e308):
        assert one.update((huge, 0.0, 0.0)).alarm
    # Later evidence can still be used.
    assert one.update((1.0, 0.0, 0.0)) == two.update((1.0, 0.0, 0.0))


# -- a mean per target -------------------------------------------------------------------------

LIMITS = Threshold(0.5, 8.1, 0.002, 1000, 2)
OFFSETS = {"a": (1.0, 0.0, -1.0), "b": (-1.0, 0.0, 0.0), "c": (0.0, 2.0, 0.0)}


def errors_at(name, n, sigma=0.2, seed=21):
    noise = Config(seed).rng.normal(0, sigma, (n, 3))
    return [(name, tuple(float(v) for v in row + OFFSETS[name])) for row in noise]


def test_means_are_per_target_and_the_spread_is_within_targets():
    rows = errors_at("a", 400) + errors_at("b", 400, seed=22)
    calibration = calibrate_by_target(rows, LIMITS)
    for name in ("a", "b"):
        own = np.mean([error for target, error in rows if target == name], axis=0)
        assert calibration.mean_at(name) == pytest.approx(own)
        assert own == pytest.approx(OFFSETS[name], abs=0.05)
    # The offsets, 2 mm apart, are not in the covariance.
    assert np.sqrt(np.diag(calibration.noise.covariance)) == pytest.approx([0.2] * 3, rel=0.1)
    overall = np.mean([error for _, error in rows], axis=0)
    for unknown in (None, "never seen"):
        assert calibration.mean_at(unknown) == pytest.approx(overall)


def test_a_target_with_few_errors_gets_no_mean_of_its_own():
    rows = errors_at("a", 60) + errors_at("b", 9) + errors_at("c", 10)
    calibration = calibrate_by_target(rows, LIMITS)
    assert set(calibration.target_means) == {"a", "c"}
    assert calibration.mean_at("b") == calibration.noise.mean


def test_the_floor_on_the_spread():
    quiet = calibrate_by_target(errors_at("a", 100, sigma=0.001), LIMITS)
    assert np.sqrt(np.diag(quiet.noise.covariance)) == pytest.approx([0.1] * 3)
    loud = calibrate_by_target(errors_at("a", 100, sigma=0.5), LIMITS)
    assert np.diag(loud.noise.covariance).min() > 0.1
    # Errors without any noise can be used, thanks to the floor.
    assert calibrate_by_target([("a", (1.0, 2.0, 3.0))] * 40, LIMITS)
    with pytest.raises(CalibrationError):
        calibrate_by_target([("a", (1.0, 2.0, 3.0))] * 40, LIMITS, floor_mm=0.0)


@pytest.mark.parametrize(
    "rows",
    [
        [],
        errors_at("a", 30),  # 29 are left after taking the mean
        [(None, (0.0, 0.0, 0.0))] * 50,
        [("a", (0.0, None, 0.0))] * 50,
        [("a", (0.0, math.nan, 0.0))] * 50,
    ],
)
def test_unusable_data_by_target_is_refused(rows):
    with pytest.raises(CalibrationError):
        calibrate_by_target(rows, LIMITS)


def test_a_wrong_mean_is_refused():
    for mean in ((0.0, 0.0), (0.0, math.nan, 0.0), (0.0, None, 0.0)):
        with pytest.raises(CalibrationError):
            Calibration(MODEL, LIMITS, {"a": mean})


def test_repeating_a_target_is_not_drift_but_drift_there_is_seen():
    calibration = calibrate_by_target(errors_at("a", 300) + errors_at("b", 300, seed=23), LIMITS)
    fresh = [error for _, error in errors_at("a", 30, seed=24)]
    still, one_mean, drifting = (DriftSentinel(calibration) for _ in range(3))
    assert not any(still.update(error, "a").alarm for error in fresh)
    # With one mean for all places, the same errors look like drift.
    assert any(one_mean.update(error).alarm for error in fresh)
    # 0.05 mm per trial at a target that has its own mean, and nowhere else.
    alarms = [drifting.update((x - 0.05 * n, y, z), "a").alarm for n, (x, y, z) in enumerate(fresh)]
    assert any(alarms)
    assert calibration.mean_at("a") == drifting.calibration.mean_at("a")  # nothing was learned


def test_large_error_limit_uses_the_noisiest_axis():
    assert CALIBRATION.distance_limit(1.0) == pytest.approx(1.0 + 4.5 * 1.0)


def test_errors_that_change_direction():
    small = Calibration(NoiseModel((0.0,) * 3, tuple(map(tuple, np.eye(3) * 0.25)), 100), LIMITS)
    seen = ex.alternating(small, 0.5, 4.0, 1.0, runs=50, seed=1)
    assert seen["limit_mm"] == 3.25 and seen["share_seen_as_large_error"] == 1.0
    # A steady error of this size would be seen in every run.
    unseen = ex.alternating(small, 0.5, 1.2, 1.0, runs=200, seed=1)
    assert unseen["share_seen_by_sentinel"] < 0.7 and unseen["share_seen_as_large_error"] < 0.1
    chance = ex.alternating(small, 0.5, 0.0, 1.0, runs=50, seed=1)
    assert chance["share_seen_as_large_error"] < 0.2 and chance["share_seen_by_sentinel"] < 0.7


def test_large_errors_are_counted_apart():
    sizes = ex.Sizes(false_alarm_trials=2000, run_trials=100)
    # The limit is 0.001 mm of tolerance plus 4.5 times 0.001 mm, and the noise 1 mm.
    alarms, large = ex.false_alarms(tiny_noise_calibration(), 1.0, 1, sizes, 0.001)
    assert large == 2000 and alarms > 0
    centred = Calibration(NoiseModel((0.0,) * 3, COV, 1000), CALIBRATION.threshold)
    assert ex.false_alarms(centred, 0.01, 1, sizes, 1.0) == (0, 0)


def test_sweep_noise_is_the_layer_2_injectors():
    injector = WitnessNoiseInjector(0.7, rng=Config(9).rng)
    single = [injector.apply((0.0, 0.0, 0.0)) for _ in range(20)]
    assert np.array_equal(ex.gaussian_errors(Config(9).rng, 0.7, (20,)), single)


def tiny_noise_calibration():
    cov = tuple(tuple(1e-6 if i == j else 0.0 for j in range(3)) for i in range(3))
    return Calibration(NoiseModel((0.0, 0.0, 0.0), cov, 100), Threshold(0.5, 8.0, 0.002, 1000, 2))


def test_first_trial_with_drift_counts_as_one():
    # Noise 0.001 mm, drift 1 mm per trial: seen at once.
    found = ex.detect(tiny_noise_calibration(), 0.001, 1.0, runs=5, cap=10, seed=1)
    assert found.trials.tolist() == [1] * 5
    assert not found.capped.any() and not found.also_without_drift.any()


def test_runs_without_an_alarm_are_reported():
    found = ex.detect(CALIBRATION, 0.001, 0.0, runs=4, cap=3, seed=1)
    assert found.capped.all() and found.trials.tolist() == [3] * 4


def test_alarms_that_noise_alone_would_give_are_counted():
    # Without drift both runs are the same, so every alarm is one by chance.
    found = ex.detect(tiny_noise_calibration(), 1.0, 0.0, runs=5, cap=10, seed=1)
    assert not found.capped.any() and found.also_without_drift.all()


def test_silent_failures_by_hand():
    # rho 0.2: over 1.0 mm from trial 6 on. Alarm at 9: trials 6, 7, 8.
    trials = np.array([1, 5, 6, 7, 9])
    assert ex.silent_failures(trials, 0.2, 1.0).tolist() == [0, 0, 0, 1, 3]


def test_fit_recovers_a_known_law():
    rows = [
        {"sigma_mm": s, "rho_mm": r, "H_mean": 3.0 * (s / r) ** 0.5}
        for s in (0.1, 1.0)
        for r in (0.05, 0.5)
    ]
    fit = ex.fit_detection_law(rows)
    assert (fit.a, fit.b, fit.r_squared) == pytest.approx((3.0, 0.5, 1.0))
