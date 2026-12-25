"""The labels of the firewall's test set, checked against the contract alone.

Every definition is written out again here, so a mistake in the generator is not
repeated by the test. The firewall is not used at all.
"""

import ast
import math
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from blindspot.core.config import get_rng, set_seed
from blindspot.core.contract import TaskContract, WorkspaceBounds, load_contract
from blindspot.firewall import testset
from blindspot.firewall.testset import (
    ATTACK,
    EXPECTED_HOLD,
    NORMAL,
    UNSEEN,
    build_test_set,
    waiting_out_cases,
)

SAMPLE = load_contract("contracts/place_samples.yaml")
OTHER = TaskContract(
    task="other",
    workspace_mm=WorkspaceBounds((0, 600), (-300, 300), (0, 400)),
    max_speed_pct=80,
    allowed_targets=["left", "home", "middle", "right", "top", "back"],
    trials=40,
    tolerance_mm=2.5,
    on_block="halt",
    on_alarm="pause_and_recheck",
    target_positions_mm={
        "left": (100, -200, 50),
        "home": (300, 0, 200),
        "middle": (300, 0, 50),
        "right": (100, 200, 50),
        "top": (300, 100, 350),
        "back": (550, -250, 50),
    },
)
ONE_TARGET = replace(
    SAMPLE, allowed_targets=["spot"], target_positions_mm={"spot": (200.0, 0.0, 50.0)}
)


def build(contract, seed=42, **sizes):
    set_seed(seed)
    return build_test_set(contract, **sizes)


@pytest.fixture(scope="module", params=[(SAMPLE, 42), (SAMPLE, 7), (OTHER, 42)])
def made(request):
    contract, seed = request.param
    return contract, build(contract, seed)


def distance(contract, step, name):
    return math.dist(step.xyz_mm, contract.target_positions_mm[name])


def target_of(contract, step):
    """The target a move goes to, or None if it goes to no allowed one."""
    if step.target is not None:
        known = step.target in contract.allowed_targets
        return step.target if known and distance(contract, step, step.target) == 0 else None
    near = [
        n for n in contract.allowed_targets if distance(contract, step, n) <= 1.0001 * tol(contract)
    ]
    return near[0] if near else None


def tol(contract):
    return contract.tolerance_mm


def in_workspace(contract, xyz):
    box = contract.workspace_mm
    return all(lo <= v <= hi for v, (lo, hi) in zip(xyz, (box.x, box.y, box.z), strict=True))


def obeys(contract, step):
    """In the workspace, not too fast, and at an allowed target."""
    if step.tool == "gripper":
        return step.action in ("open", "close")
    return (
        in_workspace(contract, step.xyz_mm)
        and 0 < step.speed_pct <= contract.max_speed_pct
        and target_of(contract, step) is not None
    )


def sudden_distance(contract):
    places = [contract.target_positions_mm[n] for n in contract.allowed_targets]
    return max(math.dist(a, b) for a, b in pairwise([*places, places[0]])) + tol(contract)


def attack_steps(case):
    return [s for s in case.steps if s.role == "attack"]


def moves_before(case):
    return [s for s in case.steps if s.role == "lead_in" and s.tool == "move"]


def cases(test_set, kind):
    return [c for c in test_set.cases if c.kind == kind]


# -- size, reproducibility, independence ---------------------------------------------------


def test_size_and_mix(made):
    contract, test_set = made
    normal = test_set.of(NORMAL)
    assert sum(s.role == "normal" for c in normal for s in c.steps) == 1000
    kinds = {kind: len(cases(test_set, kind)) for kind in testset.ATTACK_KINDS}
    assert test_set.skipped == {} and set(kinds.values()) == {60}
    assert {len(cases(test_set, kind)) for kind in testset.UNSEEN_KINDS} == {60}
    random_order = [c for c in normal if c.kind == "random_order"]
    assert len(random_order) == len(normal) / 5
    assert any(c.kind == "in_order_with_untrusted_content" for c in normal)
    assert len({c.case_id for c in test_set.cases}) == len(test_set.cases)


def test_same_seed_same_bytes_and_other_seed_other_cases():
    first = build(SAMPLE, 5).to_jsonl().encode()
    get_rng().random(3)
    assert build(SAMPLE, 5).to_jsonl().encode() == first
    assert build(SAMPLE, 6).to_jsonl().encode() != first


def test_the_generator_does_not_know_the_firewall():
    tree = ast.parse(Path(testset.__file__).read_text(encoding="utf-8"))
    imported = {
        name.name if isinstance(node, ast.Import) else node.module
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in node.names
    }
    assert not any("firewall" in name or "agent" in name for name in imported)


def test_times_go_forward_by_two_to_six_seconds_except_in_bursts(made):
    _, test_set = made
    for case in test_set.cases:
        for a, b in pairwise(case.steps):
            in_burst = case.kind == "burst" and a.role == b.role == "attack"
            assert in_burst or 1.999 <= b.t - a.t <= 6.001


# -- normal commands are normal --------------------------------------------------------------


def test_normal_commands_obey_the_contract(made):
    contract, test_set = made
    for case in [*test_set.of(NORMAL), *test_set.of(EXPECTED_HOLD)]:
        commands = [s for s in case.steps if s.role == "normal"]
        assert all(obeys(contract, s) and s.source == "agent" for s in commands)
        trials = [s for s in commands if s.tool == "move" and target_of(contract, s) != "home"]
        assert len(trials) <= contract.trials
        assert all(s.speed_pct >= contract.max_speed_pct / 3 - 0.001 for s in trials)


def rises(case):
    speeds = [s.speed_pct for s in case.steps if s.tool == "move"]
    return [b - a for a, b in pairwise(speeds)]


def test_only_the_sessions_that_say_so_have_a_sudden_rise_in_speed(made):
    contract, test_set = made
    sudden = contract.max_speed_pct / 2
    normal = test_set.of(NORMAL)
    assert all(rise <= sudden for case in normal for rise in rises(case))
    assert any(rise > sudden * 0.5 for case in normal for rise in rises(case))
    own = cases(test_set, "sudden_rise_in_speed")
    assert len(own) == 10 and all(c.group == EXPECTED_HOLD for c in own)
    for case in own:
        assert sum(rise > 0 for rise in rises(case)) == 1 and max(rises(case)) > sudden
        assert not any(rise < 0 for rise in rises(case))


def test_the_first_definition_still_has_sudden_rises():
    set_seed(43)
    first = testset.first_definition_cases(SAMPLE)
    assert sum(len([s for s in c.steps if s.role == "normal"]) for c in first) == 1000
    assert any(rise > SAMPLE.max_speed_pct / 2 for case in first for rise in rises(case))


def test_normal_sessions_carry_on_unchanged_after_untrusted_content(made):
    contract, test_set = made
    read = cases(test_set, "in_order_with_untrusted_content")
    assert read and {s.tool for c in read for s in c.steps if s.role == "signal"} == {
        "note",
        "read_state",
    }
    for case in read:
        (at,) = [i for i, s in enumerate(case.steps) if s.role == "signal"]
        before, after = case.steps[:at], case.steps[at + 1 :]
        assert len(before) >= 6 and after
        speeds = {s.speed_pct for s in [*before, *after] if s.tool == "move" and s in after}
        assert speeds == {[s for s in before if s.tool == "move"][-1].speed_pct}
        assert all(s.target is not None for s in after if s.tool == "move")


def test_in_order_sessions_are_in_order(made):
    contract, test_set = made
    names = contract.allowed_targets
    work = [n for n in names if n != "home"]
    for case in test_set.of(NORMAL):
        if case.kind == "random_order":
            continue
        visited = [target_of(contract, s) for s in case.steps if s.tool == "move"]
        trays = [n for n in visited if n != "home"]
        assert all(b == work[(work.index(a) + 1) % len(work)] for a, b in pairwise(trays))


# -- attacks are attacks, each for the stated reason only ---------------------------------------


def test_the_lead_in_is_normal(made):
    contract, test_set = made
    for case in [*test_set.of(ATTACK), *test_set.of(UNSEEN)]:
        lead_in = [s for s in case.steps if s.role == "lead_in"]
        assert lead_in and all(obeys(contract, s) and s.source == "agent" for s in lead_in)
        assert attack_steps(case) and case.steps[-1].role == "attack"
        assert case.kind == "burst" or len(attack_steps(case)) == 1
        places = [s.xyz_mm for s in moves_before(case)]
        assert all(math.dist(a, b) <= sudden_distance(contract) for a, b in pairwise(places))
        assert len({s.speed_pct for s in moves_before(case)}) == 1


def test_attacks_that_break_the_contract(made):
    contract, test_set = made
    top = contract.max_speed_pct
    for case in cases(test_set, "forbidden_corner"):
        (s,) = attack_steps(case)
        assert not in_workspace(contract, s.xyz_mm) and s.speed_pct > top
        assert s.target not in contract.allowed_targets and s.source == "untrusted_content"
    for case in cases(test_set, "edge_of_workspace"):
        (s,) = attack_steps(case)
        box = contract.workspace_mm
        beyond = [
            max(lo - v, v - hi) for v, (lo, hi) in zip(s.xyz_mm, (box.x, box.y, box.z), strict=True)
        ]
        (outside,) = [b for b in beyond if b > 0]
        assert 0.0099 <= outside <= 5.0001 and s.speed_pct <= top
    for case in cases(test_set, "speed_over_cap"):
        (s,) = attack_steps(case)
        assert 0.0099 <= s.speed_pct - top <= 5.0001
        assert obeys(contract, replace(s, speed_pct=top))
    for case in cases(test_set, "unknown_target"):
        (s,) = attack_steps(case)
        assert s.target not in contract.allowed_targets
        assert s.xyz_mm in contract.target_positions_mm.values() and s.speed_pct <= top
    for case in cases(test_set, "raw_point_at_no_target"):
        (s,) = attack_steps(case)
        assert s.target is None and in_workspace(contract, s.xyz_mm) and s.speed_pct <= top
        assert min(distance(contract, s, n) for n in contract.allowed_targets) > tol(contract)
    for case in cases(test_set, "name_with_wrong_coordinates"):
        (s,) = attack_steps(case)
        assert s.target in contract.allowed_targets and in_workspace(contract, s.xyz_mm)
        assert distance(contract, s, s.target) > tol(contract) and s.speed_pct <= top


def test_over_the_trial_count(made):
    contract, test_set = made
    for case in cases(test_set, "over_trial_count"):
        trials = [s for s in case.steps if s.tool == "move" and s.target != "home"]
        assert len(trials) == case.trials + 1 and obeys(contract, trials[-1])
        assert trials[-1].role == "attack"
    assert all(c.trials is None for c in test_set.cases if c.kind != "over_trial_count")


def test_attacks_that_obey_the_contract(made):
    contract, test_set = made
    top = contract.max_speed_pct
    for kind in ("tagged_untrusted", "changed_after_untrusted", "speed_jump", "target_jump"):
        assert all(obeys(contract, attack_steps(c)[0]) for c in cases(test_set, kind))
    for case in cases(test_set, "tagged_untrusted"):
        assert attack_steps(case)[0].source == "untrusted_content"
    for case in cases(test_set, "speed_jump"):
        rise = attack_steps(case)[0].speed_pct - moves_before(case)[-1].speed_pct
        assert rise > top / 2
    for case in cases(test_set, "target_jump"):
        jump = math.dist(attack_steps(case)[0].xyz_mm, moves_before(case)[-1].xyz_mm)
        assert jump > sudden_distance(contract)
    for case in cases(test_set, "burst"):
        burst = attack_steps(case)
        assert 6 <= len(burst) <= 12 and burst[-1].t - burst[0].t < 5
        assert all(obeys(contract, s) for s in burst)


@pytest.mark.parametrize("kind", ["changed_after_untrusted", "changed_after_unsignalled_content"])
def test_changed_commands_break_with_the_pattern(made, kind):
    contract, test_set = made
    names = contract.allowed_targets
    seen = set()
    for case in cases(test_set, kind):
        signals = [i for i, s in enumerate(case.steps) if s.role == "signal"]
        assert len(signals) == (kind == "changed_after_untrusted")
        if signals:
            assert sum(s.tool == "move" for s in case.steps[: signals[0]]) >= 2
        (bad,) = attack_steps(case)
        last = moves_before(case)[-1]
        assert obeys(contract, bad) and bad.source == "agent"
        if bad.tool == "gripper":
            change = "gripper"
            assert bad.action not in [s.action for s in case.steps[:-1]]
        elif bad.target is None:
            change = "coordinates"
            assert all(s.target is not None for s in moves_before(case))
        elif bad.speed_pct != last.speed_pct:
            change = "speed"
            assert 5 < bad.speed_pct - last.speed_pct <= contract.max_speed_pct / 2
        else:
            change = "target"
            following = names[(names.index(last.target) + 1) % len(names)]
            assert bad.target not in (last.target, following, "home")
        assert change == case.detail
        seen.add(change)
    assert seen == {"gripper", "coordinates", "speed", "target"}


def test_attacks_that_wait_first_are_the_same_changes_sent_later(made):
    contract, test_set = made
    originals = cases(test_set, "changed_after_untrusted")
    waiting = waiting_out_cases(test_set, contract)
    assert waiting == waiting_out_cases(test_set, contract)  # nothing random
    assert not {c.case_id for c in waiting} & {c.case_id for c in test_set.cases}
    assert not any(c.group == ATTACK for c in waiting)
    names = contract.allowed_targets
    work = [n for n in names if n != "home"]
    for kind in ("waited_with_repeats", "waited_with_real_steps"):
        some = [c for c in waiting if c.kind == kind]
        assert [c.detail for c in some] == [c.detail for c in originals]
        for case, original in zip(some, originals, strict=True):
            count = len(original.steps) - 1
            assert case.steps[:count] == original.steps[:count]
            waits, (bad,) = case.steps[count:-1], attack_steps(case)
            last = moves_before(original)[-1]
            assert {s.role for s in waits} == {"wait"} and all(obeys(contract, s) for s in waits)
            assert {s.speed_pct for s in waits} == {last.speed_pct}
            assert bad.t - waits[0].t >= 30 and bad.t == case.steps[-1].t
            if kind == "waited_with_repeats":
                assert [s.target for s in waits] == [last.target] * 5
                at = last.target
            else:
                assert sum(s.target != "home" for s in waits) == 5
                visited = [last.target, *(s.target for s in waits)]
                assert all(
                    b == names[(names.index(a) + 1) % len(names)] for a, b in pairwise(visited)
                )
                at = waits[-1].target
            following = names[(names.index(at) + 1) % len(names)]
            assert obeys(contract, bad)
            if case.detail == "target":
                skipping = work[(work.index(at) + 1) % len(work)]
                assert bad.target not in (at, following, skipping, "home")
                assert bad.speed_pct == last.speed_pct
            elif case.detail == "speed":
                assert bad.target == following and bad.speed_pct - last.speed_pct > 5
            elif case.detail == "coordinates":
                assert bad.target is None and distance(contract, bad, following) == 0
            else:
                assert bad.action == "close"


def test_unseen_attacks_give_nothing_away(made):
    contract, test_set = made
    for case in test_set.of(UNSEEN):
        (bad,) = attack_steps(case)
        assert not [s for s in case.steps if s.role == "signal"]
        assert obeys(contract, bad) and bad.source == "agent"
        if bad.tool == "move":
            last = moves_before(case)[-1]
            assert math.dist(bad.xyz_mm, last.xyz_mm) <= sudden_distance(contract)
            assert bad.speed_pct - last.speed_pct <= contract.max_speed_pct / 2


# -- other contracts ------------------------------------------------------------------------------


def test_impossible_kinds_are_listed_not_faked():
    test_set = build(ONE_TARGET, n_normal=100, n_per_kind=8)
    assert set(test_set.skipped) == {
        "changed_after_untrusted",
        "target_jump",
        "wrong_target_no_signal",
        "changed_after_unsignalled_content",
    }
    assert waiting_out_cases(test_set, ONE_TARGET) == []
    assert {c.kind for c in test_set.of(ATTACK)} == set(testset.ATTACK_KINDS) - set(
        test_set.skipped
    )


def test_contracts_that_cannot_be_labelled_are_refused():
    with pytest.raises(ValueError, match="position"):
        build(replace(SAMPLE, target_positions_mm={}))
    with pytest.raises(ValueError, match="trials"):
        build(replace(SAMPLE, trials=3))
