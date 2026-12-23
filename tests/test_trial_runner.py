import pytest

from blindspot.core.config import set_seed
from blindspot.sim.injectors import (
    DEFAULT_RHO_MM,
    DriftInjector,
    SpoofInjector,
    WitnessNoiseInjector,
)
from blindspot.sim.simulated_arm import SimulatedArm
from blindspot.sim.trial_runner import run_trials

TOLERANCE_MM = 1.0  # from contracts/place_samples.yaml


def test_determinism_same_seed_produces_identical_records():
    set_seed(42)
    arm1 = SimulatedArm(
        drift=DriftInjector(rho_mm=DEFAULT_RHO_MM),
        witness_noise=WitnessNoiseInjector(sigma_mm=0.3),
    )
    records1 = run_trials(50, arm1)

    set_seed(42)
    arm2 = SimulatedArm(
        drift=DriftInjector(rho_mm=DEFAULT_RHO_MM),
        witness_noise=WitnessNoiseInjector(sigma_mm=0.3),
    )
    records2 = run_trials(50, arm2)

    assert records1 == records2


def test_different_seed_produces_different_observed_positions():
    set_seed(1)
    arm1 = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=1.0))
    records1 = run_trials(20, arm1)

    set_seed(2)
    arm2 = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=1.0))
    records2 = run_trials(20, arm2)

    observed1 = [r.observed_position_mm for r in records1]
    observed2 = [r.observed_position_mm for r in records2]
    assert observed1 != observed2


# -- drift calibration checkpoints (DECISIONS.md) --------------------------------


def test_drift_calibration_checkpoints():
    """With only the drift injector enabled, at the default fixed seed:

    - true error (claimed-vs-true distance) ~= 0mm at trial 0
    - true error crosses tolerance_mm (1.0mm) at around trial 5
    - true error ~= 9.5mm by trial 40
    """
    set_seed(42)
    arm = SimulatedArm(drift=DriftInjector(rho_mm=DEFAULT_RHO_MM))
    records = run_trials(41, arm)

    assert records[0].error_mm == pytest.approx(0.0, abs=1e-9)

    crossing_trial = next(i for i, r in enumerate(records) if r.error_mm > TOLERANCE_MM)
    assert crossing_trial == pytest.approx(5, abs=1)

    assert records[40].error_mm == pytest.approx(9.5, abs=0.5)


def test_believed_error_stays_at_zero_under_drift_only():
    """Believed (claimed-vs-claimed) error is derivable as always 0: the
    claimed position is identical across every trial when no move() calls
    happen in between -- drift never touches the claim."""
    set_seed(42)
    arm = SimulatedArm(drift=DriftInjector(rho_mm=DEFAULT_RHO_MM))
    records = run_trials(41, arm)

    first_claimed = records[0].claimed_position_mm
    for r in records:
        assert r.claimed_position_mm == first_claimed
        believed_error = 0.0  # distance(claimed, claimed) is trivially 0
        assert believed_error == 0.0
        # True error, by contrast, is free to grow.
    assert records[40].error_mm > records[0].error_mm


# -- flags from spoof injectors ---------------------------------------------------


def test_flags_populated_for_missing_spoof():
    arm = SimulatedArm(spoof=SpoofInjector(mode="missing"))
    records = run_trials(5, arm)
    for r in records:
        assert r.flags == ["missing_reading"]


def test_flags_populated_for_stale_spoof():
    arm = SimulatedArm(spoof=SpoofInjector(mode="stale"))
    records = run_trials(5, arm)
    for r in records:
        assert r.flags == ["stale_reading"]


def test_flags_populated_for_replay_spoof():
    arm = SimulatedArm(spoof=SpoofInjector(mode="replay", replay_lag=2))
    records = run_trials(5, arm)
    for r in records:
        assert r.flags == ["replayed"]


def test_flags_empty_without_spoof():
    arm = SimulatedArm(drift=DriftInjector(rho_mm=0.1))
    records = run_trials(5, arm)
    for r in records:
        assert r.flags == []


def test_run_trials_rejects_negative_n():
    arm = SimulatedArm()
    with pytest.raises(ValueError):
        run_trials(-1, arm)


def test_run_trials_zero_returns_empty():
    arm = SimulatedArm()
    assert run_trials(0, arm) == []


# -- regression: one witness-noise draw per trial, not two (REVIEW_layer2.md) ----


def test_read_state_observed_matches_trial_record_for_same_trial():
    """`read_state()`'s observed reading for trial i must be the SAME draw as
    `TrialRecord.observed_position_mm` for that same trial i.

    Before the fix, `SimulatedArm.read_state()` and `run_trials()` each
    independently called `get_observed_position_mm()`, drawing TWO separate
    witness-noise samples per trial from the shared RNG -- so the "genuine"
    reading `read_state()` saw and what got logged into
    `TrialRecord.observed_position_mm` for that trial silently diverged.
    This spies on every `read_state()` call made during a normal
    `run_trials()` run and checks it against the corresponding record.
    """
    set_seed(42)
    arm = SimulatedArm(witness_noise=WitnessNoiseInjector(sigma_mm=2.0))

    captured_joint_angles: list[tuple[float, float, float]] = []
    original_read_state = arm.read_state

    def _spying_read_state():
        state = original_read_state()
        captured_joint_angles.append(state.joint_angles_deg)
        return state

    arm.read_state = _spying_read_state  # type: ignore[method-assign]

    records = run_trials(30, arm)

    assert len(captured_joint_angles) == len(records) == 30
    for i, (joint_angles, record) in enumerate(zip(captured_joint_angles, records, strict=True)):
        assert joint_angles == record.observed_position_mm, (
            f"trial {i}: read_state() observed {joint_angles} != "
            f"TrialRecord.observed_position_mm {record.observed_position_mm}"
        )
