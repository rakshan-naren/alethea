"""Physics checks: ok, suspicious or skipped, and never ok without a reading."""

import math

import pytest

from blindspot.core.models import RobotState
from blindspot.witness.physics import CheckStatus, PhysicsLimits, check_physics, claimed_position

OK, BAD, SKIPPED = CheckStatus.OK, CheckStatus.SUSPICIOUS, CheckStatus.SKIPPED
A, B = (220.0, 0.0, 60.0), (260.0, 0.0, 60.0)


def state(t=0.0, xyz=A, angle=0.0, current=0.5, temp=30.0, current_valid=True):
    def six(value):
        return (value,) * 6

    return RobotState(
        six(angle),
        six(current),
        six(temp),
        six(angle is not None),
        six(current is not None and current_valid),
        six(temp is not None),
        t,
        xyz if xyz is not None else (None,) * 3,
        (xyz is not None,) * 3,
    )


def run(now, before=None, target=B, **kwargs):
    readings = now if isinstance(now, list) else [now]
    return {r.name: r for r in check_physics(readings, before, target, 1.0, **kwargs)}


def test_a_normal_move_is_ok():
    results = run(state(2.0, B, angle=20.0), state(0.0, A))
    assert {r.status for r in results.values()} == {OK}


@pytest.mark.parametrize("t", [5.0, 4.0])
def test_time_that_does_not_move_forward(t):
    results = run(state(t, B, angle=20), state(5.0, A))
    assert results["timestamp"].status is BAD
    assert results["joint speed"].status is SKIPPED
    assert results["temperature"].status is SKIPPED


def test_position_unchanged_after_a_move():
    results = run(state(1.0, A), state(0.0, A))
    assert results["position changed"].status is BAD
    assert results["arrived"].status is BAD
    assert run(state(1.0, A), state(0.0, A), target=A)["position changed"].status is SKIPPED


def test_a_failed_move_need_not_arrive():
    results = run(state(1.0, A), state(0.0, A), carried_out=False)
    assert results["position changed"].status is SKIPPED
    assert results["arrived"].status is SKIPPED


def test_joint_too_fast():
    assert run(state(1.0, B, angle=300), state(0.0))["joint speed"].status is BAD
    assert run(state(1.0, B, angle=100), state(0.0))["joint speed"].status is OK


def test_joint_speed_is_judged_between_neighbouring_readings():
    before = state(0.0)
    # 170 degrees in 0.05 s, seen some seconds after the last trial.
    jump = [state(5.0, A, angle=0), state(5.05, B, angle=170), state(5.1, B, angle=170)]
    result = run(jump, before)["joint speed"]
    assert result.status is BAD and "3400.0 deg/s" in result.reason
    # There and back again within one move.
    assert run([*jump[:2], state(5.1, B, angle=0)], before)["joint speed"].status is BAD
    assert run(jump, None)["joint speed"].status is BAD
    # A reading without an angle, or two at the same time, is passed over.
    gap = [state(5.0, A, angle=0), state(5.05, B, angle=None), state(6.0, B, angle=170)]
    assert run(gap, before)["joint speed"].status is OK
    twice = [state(5.0, A, angle=0), state(5.0, B, angle=170)]
    assert run(twice, None)["joint speed"].status is SKIPPED


def test_moved_without_current():
    before = state(0.0)
    check = "current while moving"
    assert run(state(1.0, B, angle=20, current=0.001), before)[check].status is BAD
    flagged = state(1.0, B, angle=20, current=0.0, current_valid=False)
    assert run(flagged, before)[check].status is SKIPPED
    limits = PhysicsLimits(no_current_joints=frozenset(range(6)))
    quiet = state(1.0, B, angle=20, current=0.001)
    assert run(quiet, before, limits=limits)[check].status is SKIPPED
    # Current seen while it moved, though it is at rest by the last reading.
    assert run([state(0.5, A, angle=10), quiet], before)[check].status is OK


def test_temperature_jump():
    assert run(state(1.0, B, temp=60.0), state(0.0))["temperature"].status is BAD
    assert run(state(100.0, B, temp=60.0), state(0.0))["temperature"].status is OK


def test_missing_readings_are_skipped_never_ok():
    empty = state(1.0, None, angle=None, current=None, temp=None)
    results = run(empty, state(0.0, None, angle=None, current=None, temp=None))
    assert results.pop("timestamp").status is OK
    assert {r.status for r in results.values()} == {SKIPPED}
    first = run(state(1.0, B))
    assert first.pop("arrived").status is OK
    assert {r.status for r in first.values()} == {SKIPPED}


def test_claimed_position_needs_all_three_finite():
    assert claimed_position(state(xyz=A)) == A
    assert claimed_position(state(xyz=None)) is None
    assert claimed_position(state(xyz=(1.0, math.nan, 2.0))) is None
