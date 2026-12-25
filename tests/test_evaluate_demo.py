"""The script that repeats the demo."""

import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip("cv2")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_demo.py"
spec = importlib.util.spec_from_file_location("evaluate_demo", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


def test_the_seeds_are_those_of_the_plan():
    assert (script.FIRST_SEED, script.RUNS) == (10101, 100)


def test_one_seed_and_its_summary():
    row = script.repeat(7)
    acts = script.summarize([row, row])
    for act, info in acts.items():
        assert set(info["criteria_met"].values()) == {2}, act
    assert acts["1"]["halt_trial"] == {"5": 2} and acts["1"]["first_alarm_trial"] == {"None": 2}
    assert acts["2"]["runs_with_a_false_alarm_or_halt"] is None
    assert acts["3"]["runs_with_a_false_alarm_or_halt"] == 0
    json.dumps(acts, allow_nan=False)


def test_silent_failures_come_with_their_cause():
    with_pause, early = script.repeat(700), script.repeat(709)
    act = script.summarize([with_pause, early])["2"]
    assert [s["trial"] for s in with_pause["acts"]["2"]["silent_with"]] == [5, 6]
    assert [s["off_mm"] for s in early["acts"]["2"]["silent_with"]] == [pytest.approx(1.19)]
    assert act["runs_with_a_silent_failure"] == {
        "before_any_alarm": 1,
        "after_a_passed_recheck": 1,
    }
    assert act["trials_carried_out_with"] == {"6": 1, "7": 1}


def test_a_bad_seed_is_refused():
    with pytest.raises(SystemExit) as stop:
        script.main(["--first-seed", "-3"])
    assert stop.value.code == 2


def test_misses_are_counted_as_misses():
    row = script.repeat(7)
    bad = json.loads(json.dumps(row))
    name = next(name for name in bad["acts"]["2"]["criteria"] if "range" in name)
    bad["acts"]["2"]["criteria"][name] = False
    bad["acts"]["2"]["first_alarm_trial"] = None
    act = script.summarize([row, bad])["2"]
    assert act["criteria_met"][name] == 1 and act["first_alarm_trial"]["None"] == 1
