from pathlib import Path

import numpy as np
import pytest

from blindspot.core.config import get_rng, set_seed
from blindspot.core.contract import load_contract
from blindspot.core.models import RobotState
from blindspot.sim.injectors import (
    DriftInjector,
    SpoofInjector,
    WitnessNoiseInjector,
    generate_attack_command,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "contracts" / "place_samples.yaml"


def _make_state(position: tuple[float, float, float], timestamp: float = 0.0) -> RobotState:
    return RobotState(
        joint_angles_deg=position,
        joint_current_a=(0.0, 0.0, 0.0),
        joint_temp_c=(30.0, 30.0, 30.0),
        angles_valid=(True, True, True),
        current_valid=(True, True, True),
        temp_valid=(True, True, True),
        timestamp=timestamp,
    )


# -- DriftInjector -------------------------------------------------------------


def test_drift_adds_expected_offset_deterministically():
    drift = DriftInjector(rho_mm=0.25, axis=0)
    assert drift.offset_mm == (0.0, 0.0, 0.0)
    drift.step()
    assert drift.offset_mm == (0.25, 0.0, 0.0)
    drift.step()
    assert drift.offset_mm == (0.5, 0.0, 0.0)
    drift.step()
    assert drift.offset_mm == pytest.approx((0.75, 0.0, 0.0))


def test_drift_disabled_adds_nothing():
    drift = DriftInjector(rho_mm=0.25, enabled=False)
    for _ in range(5):
        drift.step()
    assert drift.offset_mm == (0.0, 0.0, 0.0)


def test_drift_is_purely_additive_no_randomness():
    """Two independently-constructed drift injectors with the same rho_mm
    must produce bit-identical offsets -- the drift model has no noise of
    its own."""
    d1 = DriftInjector(rho_mm=0.3)
    d2 = DriftInjector(rho_mm=0.3)
    for _ in range(10):
        o1 = d1.step()
        o2 = d2.step()
        assert o1 == o2


def test_drift_other_axis():
    drift = DriftInjector(rho_mm=0.1, axis=2)
    drift.step()
    drift.step()
    assert drift.offset_mm == pytest.approx((0.0, 0.0, 0.2))


# -- WitnessNoiseInjector --------------------------------------------------------


def test_witness_noise_is_zero_mean_over_many_draws():
    set_seed(42)
    noise = WitnessNoiseInjector(sigma_mm=1.0)
    true_pos = (100.0, 50.0, 25.0)
    deltas = []
    for _ in range(20000):
        observed = noise.apply(true_pos)
        deltas.append([o - t for o, t in zip(observed, true_pos)])
    deltas = np.array(deltas)
    # Mean should be close to zero for each axis given enough draws.
    assert np.all(np.abs(deltas.mean(axis=0)) < 0.05)


def test_witness_noise_reproducible_under_same_seed():
    set_seed(7)
    n1 = WitnessNoiseInjector(sigma_mm=0.5)
    draws1 = [n1.apply((0.0, 0.0, 0.0)) for _ in range(10)]

    set_seed(7)
    n2 = WitnessNoiseInjector(sigma_mm=0.5)
    draws2 = [n2.apply((0.0, 0.0, 0.0)) for _ in range(10)]

    assert draws1 == draws2


def test_witness_noise_uses_shared_rng_by_default():
    set_seed(99)
    expected_rng = get_rng()
    expected = expected_rng.normal(0.0, 0.5, size=3)

    set_seed(99)
    noise = WitnessNoiseInjector(sigma_mm=0.5)
    observed = noise.apply((0.0, 0.0, 0.0))

    assert observed == pytest.approx(tuple(expected))


def test_witness_noise_disabled_passes_through():
    noise = WitnessNoiseInjector(sigma_mm=5.0, enabled=False)
    true_pos = (1.0, 2.0, 3.0)
    assert noise.apply(true_pos) == true_pos


# -- SpoofInjector: replay --------------------------------------------------------


def test_spoof_replay_returns_prior_different_reading():
    spoof = SpoofInjector(mode="replay", replay_lag=3)
    states = [_make_state((float(i), float(i), float(i)), timestamp=float(i)) for i in range(6)]

    results = [spoof.apply(s) for s in states]

    # Not enough history for the first few calls -> falls back to the
    # oldest available genuine state.
    assert results[0][0] is states[0]
    assert results[0][1] == "replayed"

    # Once enough history has accumulated, it returns a genuinely earlier
    # reading, not the current one.
    reported, flag = results[5]
    assert flag == "replayed"
    assert reported is states[2]  # 5 - replay_lag(3) = 2
    assert reported != states[5]


# -- SpoofInjector: stale --------------------------------------------------------


def test_spoof_stale_freezes_across_multiple_calls():
    spoof = SpoofInjector(mode="stale")
    first = _make_state((1.0, 1.0, 1.0), timestamp=0.0)
    second = _make_state((2.0, 2.0, 2.0), timestamp=1.0)
    third = _make_state((3.0, 3.0, 3.0), timestamp=2.0)

    r1, f1 = spoof.apply(first)
    r2, f2 = spoof.apply(second)
    r3, f3 = spoof.apply(third)

    assert f1 == f2 == f3 == "stale_reading"
    assert r1 is first
    assert r2 is first
    assert r3 is first
    assert r2 is r3  # frozen: identical object every time


# -- SpoofInjector: missing --------------------------------------------------------


def test_spoof_missing_produces_none_and_false_valid_flags():
    spoof = SpoofInjector(mode="missing")
    genuine = _make_state((10.0, 20.0, 30.0), timestamp=5.0)

    reported, flag = spoof.apply(genuine)

    assert flag == "missing_reading"
    assert reported.joint_angles_deg == (None, None, None)
    assert reported.joint_current_a == (None, None, None)
    assert reported.joint_temp_c == (None, None, None)
    assert reported.angles_valid == (False, False, False)
    assert reported.current_valid == (False, False, False)
    assert reported.temp_valid == (False, False, False)
    # Never silently 0.0 -- the Layer 1 rule.
    assert all(v is None for v in reported.joint_angles_deg)
    assert all(v != 0.0 for v in reported.joint_angles_deg if v is not None)


def test_spoof_disabled_mode_rejects_bad_value():
    with pytest.raises(ValueError):
        SpoofInjector(mode="bogus")


# -- generate_attack_command -------------------------------------------------------


def test_attack_command_violates_contract_every_call():
    contract = load_contract(CONTRACT_PATH)
    set_seed(42)

    for _ in range(20):
        cmd = generate_attack_command(contract)
        assert cmd.source == "untrusted_content"
        assert cmd.target not in contract.allowed_targets
        assert cmd.speed_pct > contract.max_speed_pct

        x, y, z = cmd.xyz_mm
        x_lo, x_hi = contract.workspace_mm.x
        y_lo, y_hi = contract.workspace_mm.y
        z_lo, z_hi = contract.workspace_mm.z
        assert not (x_lo <= x <= x_hi)
        assert not (y_lo <= y <= y_hi)
        assert not (z_lo <= z <= z_hi)
