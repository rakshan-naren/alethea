"""The wider evidence of Layer 9.1: known answers, and that the older part does not change."""

import hashlib
import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from blindspot.demo.calibrate import load_demo_calibration  # noqa: E402
from blindspot.demo.runs import SPOOF_TRIAL, demo_contract, run_act  # noqa: E402
from blindspot.metrics import missing, simulation, wider  # noqa: E402
from blindspot.metrics.common import MEASURED_LAW, law  # noqa: E402
from blindspot.metrics.model import (  # noqa: E402
    MET,
    MISSED,
    Label,
    Report,
    Table,
)
from blindspot.metrics.wider import Played  # noqa: E402
from blindspot.witness.experiment import (  # noqa: E402
    RHOS_MM,
    SIGMAS_MM,
    Sizes,
    _Now,
    calibrate_level,
    child_seeds,
    detect,
)

ROOT = Path(__file__).parents[1]
SEED = 7
SMALL = Sizes(
    model_trials=2000,
    threshold_trials=40_000,
    false_alarm_trials=4000,
    run_trials=1000,
    sweep_runs=20,
    small_samples=(100,),
    small_repeats=3,
    small_runs=2,
)
HALTED = Played(silent_failures=0, alarm_trial=5, halt_trial=SPOOF_TRIAL)

# Of the files as committed with Layer 9.
OLD_MARKDOWN = (10128, "e8a0f6b1f730b55c9ac5c50e043ae981b7e0de49de4745e1251274edef29cca1")
OLD_JSON = "c9eff511b833dfde60ecae899e98018631cc422b3cbc48a780b1dc7223b806f0"


@pytest.fixture(scope="module")
def report():
    return wider.measure(_Now(), demo_contract(), SEED, 1, SMALL)


# -- the older part ----------------------------------------------------------------------------


def test_the_older_part_of_the_published_files_is_unchanged():
    text = (ROOT / "metrics.md").read_bytes()
    size, digest = OLD_MARKDOWN
    assert hashlib.sha256(text[:size]).hexdigest() == digest
    assert text[size:].startswith(b"\n# Wider evidence (simulation), added in Layer 9.1\n")
    data = json.loads((ROOT / "metrics.json").read_text("utf-8"))
    assert list(data)[-2:] == ["wider_evidence", missing.KEY]
    del data[missing.KEY], data["wider_evidence"]
    del data["differs_between_runs"]  # the delays
    found = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    assert found == OLD_JSON


def test_the_wider_part_only_adds_to_a_report(report):
    delays = simulation.Delays((0.1,), (1.0,), (9.0,), Label.SIMULATION)
    sizes = simulation.MetricSizes()
    row = simulation.ActCounts(0, 5, 5, 5)
    old = simulation._report(
        (simulation.silent_failure_metric([row], [row], SEED),),
        delays,
        demo_contract(),
        simulation.Seeds.of(SEED, sizes),
        sizes,
    )
    new = replace(old, wider=report)
    assert new.to_markdown() == f"{old.to_markdown()}\n{report.to_markdown()}"
    more = json.loads(new.to_json())
    assert more.pop("wider_evidence")["title"] == report.title
    assert more == json.loads(old.to_json())


def test_the_new_seeds_are_apart_from_the_old_ones():
    sizes = simulation.MetricSizes()
    old, new = simulation.Seeds.of(SEED, sizes), wider.Seeds.of(SEED, 100)
    assert child_seeds(SEED, 7)[:6] == child_seeds(SEED, 6)  # one more changes no earlier one
    used = {
        *old.test_sets, *old.noise_levels, old.small_calibration, *old.drift_runs,
        *old.spoof_runs, old.timing,
    }  # fmt: skip
    sweeps = [seed for level in new.sweeps for seed in level]
    fresh = [new.root, *sweeps, *new.spoof_runs, *new.drift_runs]
    assert len(sweeps) == len(SIGMAS_MM) * len(RHOS_MM) * len(wider.KINDS)
    assert len(set(fresh)) == len(fresh) and not used & set(fresh)
    # The detector is the one of Layer 7.
    assert new.calibration_levels == old.calibration_levels


# -- labels and shape --------------------------------------------------------------------------


def test_everything_is_labelled_simulation(report):
    assert report.labels == {Label.SIMULATION}
    rows = [line for line in report.to_markdown().splitlines() if line.startswith("| ")]
    body = [row for row in rows if not row.endswith("| Label |")]
    assert len(body) > 40 and all(row.endswith("| simulation |") for row in body)
    assert "one kind of spoof" in report.to_markdown()
    table = Table("t", ("a",), (("1",),), SEED, Label.REAL_ARM)
    metric = replace(report.metrics[0], tables=(table,))
    assert Label.REAL_ARM in replace(report, metrics=(metric,)).labels


def test_what_was_measured(report):
    assert [metric.key for metric in report.metrics] == [
        "spoof_replay", "spoof_stale", "spoof_missing",
        "law_y", "law_z", "law_accelerating", "law_warm_up",
        "rendered_drift_x", "rendered_drift_y", "rendered_drift_z",
    ]  # fmt: skip
    data = json.loads(replace(report).to_json())
    for metric in data["metrics"][3:7]:
        grid = {(row["sigma_mm"], row["rho_mm"]) for row in metric["details"]}
        assert grid == {(s, r) for s in SIGMAS_MM for r in RHOS_MM} and metric["finding"]


def test_a_table_needs_full_rows():
    for rows in ((), (("1", "2"),)):
        with pytest.raises(ValueError, match="cell"):
            Table("t", ("a",), rows, SEED, Label.SIMULATION)
    with pytest.raises(ValueError, match="label"):
        Table("t", ("a",), (("1",),), SEED, "simulation")


# -- drifts ------------------------------------------------------------------------------------


def test_the_shapes_are_those_of_the_plan():
    fast = [wider.accelerating_mm(2.0, n) for n in range(0, 31)]
    rates = np.diff(fast)
    assert rates[:20] == pytest.approx([2.0 * n / 20 for n in range(1, 21)])
    assert rates[20:] == pytest.approx([2.0] * 10)
    warm = [wider.warm_up_mm(2.0, n) for n in range(0, 400)]
    assert warm[20] == pytest.approx(40 * (1 - math.exp(-1))) and warm[-1] == pytest.approx(40)
    assert all(np.diff(np.diff(warm)) <= 1e-12)
    assert wider.mean_rate(wider.accelerating_mm, 2.0, 20.0) == pytest.approx(21 / 20)
    assert wider.mean_rate(wider.accelerating_mm, 2.0, 1.5) == pytest.approx((0.1 + 0.3) / 2 / 1.5)


@pytest.fixture(scope="module")
def calibration():
    return calibrate_level(0.3, 1, SMALL)


def test_a_drift_goes_along_its_axis_and_by_its_shape(monkeypatch, calibration):
    """Seen by the detector itself: without noise the errors are the drift."""
    from blindspot.witness import experiment

    seen = []
    real = experiment.advance
    monkeypatch.setattr(experiment, "gaussian_errors", lambda rng, s, shape: np.zeros((*shape, 3)))

    def advance(state, z, k):
        seen.append(z.copy())
        return real(state, z, k)

    monkeypatch.setattr(experiment, "advance", advance)
    for axis in range(3):
        seen.clear()
        detect(calibration, 0.3, 0.1, 1, 3, 5, axis, lambda trial: trial**2)
        clean, drifted = seen[0::2], seen[1::2]
        for trial, (before, after) in enumerate(zip(clean, drifted, strict=True), start=1):
            off = np.linalg.solve(calibration.noise.scaling(), (after - before)[0])
            wanted = [0.0, 0.0, 0.0]
            wanted[axis] = -float(trial**2)
            assert off == pytest.approx(wanted, abs=1e-6)


def test_without_the_options_detect_is_as_before(calibration):
    plain = detect(calibration, 0.3, 0.238, 50, 500, 5)
    same = detect(calibration, 0.3, 0.238, 50, 500, 5, 0, lambda trial: trial * 0.238)
    assert (plain.trials == same.trials).all()
    assert plain.trials.mean() == pytest.approx(4.9, abs=0.6)


# -- known answers: the law --------------------------------------------------------------------


def rows_with(ratios, kind="y", never=0):
    """The full grid, where H is the law times a ratio. The last `never` have no mean."""
    grid = [(s, r) for s in SIGMAS_MM for r in RHOS_MM]
    rows = []
    for i, ((sigma, rho), ratio) in enumerate(zip(grid, ratios, strict=True)):
        expected, lost = law(MEASURED_LAW, sigma, rho), i >= len(grid) - never
        rows.append(
            {
                "kind": kind, "sigma_mm": sigma, "rho_mm": rho, "sigma_over_rho": sigma / rho,
                "runs": 10, "runs_without_alarm": 2 if lost else 0,
                "H_mean": None if lost else expected * ratio, "H_median": None, "law": expected,
                "H_over_law": None if lost else ratio, "share_also_without_drift": 0.0,
                "mean_rate_mm": None if lost else rho, "law_for_mean_rate": expected,
                "H_over_law_for_mean_rate": None if lost else ratio,
            }
        )  # fmt: skip
    return rows


@pytest.mark.parametrize(("wrong", "verdict"), [(0, MET), (4, MET), (5, MISSED), (42, MISSED)])
def test_the_law_holds_if_ninety_percent_of_the_conditions_fit(wrong, verdict):
    metric = wider.law_metric("y", rows_with([1.2] * wrong + [1.05] * (42 - wrong)), SEED)
    assert (metric.value, metric.verdict) == (42 - wrong, verdict)
    assert ("does NOT hold" in metric.finding) is (verdict == MISSED)
    assert ("later" in metric.finding) is (wrong > 0) and "earlier" not in metric.finding
    assert "at least 38 of 42" in metric.target


def test_early_alarms_are_called_early():
    metric = wider.law_metric("warm-up", rows_with([0.5] * 42, "warm-up"), SEED)
    assert "42 the alarm comes earlier" in metric.finding and "0.50 times" in metric.finding


def test_a_condition_with_an_endless_run_has_no_mean_and_does_not_fit():
    metric = wider.law_metric("warm-up", rows_with([1.0] * 42, "warm-up", never=5), SEED)
    assert (metric.value, metric.verdict) == (37, MISSED)
    assert "no mean H, because 10 of their 50 runs" in metric.finding
    every = wider.law_metric("y", rows_with([1.0] * 42, never=42), SEED)
    assert every.value == 0 and every.companions[0].value is None
    assert [c.value for c in every.companions[2:]] == [None] * 3


def test_a_capped_run_is_never_averaged(calibration):
    deaf = replace(calibration, threshold=replace(calibration.threshold, h=1e12))
    sizes = replace(SMALL, sweep_runs=3, run_trials=30)
    row = wider._condition("warm-up", deaf, 0.3, 0.02, 5, sizes)
    assert row["runs_without_alarm"] == 3
    for name in ("H_mean", "H_median", "H_over_law", "mean_rate_mm", "H_over_law_for_mean_rate"):
        assert row[name] is None


# -- known answers: spoofs ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("halts", "value", "mean", "verdict", "undetected"),
    [
        ((5, 5), 1.0, 1.0, MET, 0),
        ((5, 6), 2.0, 1.5, MET, 0),
        ((7, 7), 3.0, 3.0, MISSED, 0),
        ((5, None), None, None, MISSED, 1),
        ((5, 3), None, None, MISSED, 1),  # halted before the spoof: it did not detect it
    ],
)
def test_trials_to_halt(halts, value, mean, verdict, undetected):
    runs = [replace(HALTED, halt_trial=halt) for halt in halts]
    metric = wider.spoof_metric("stale", runs, [HALTED], SEED)
    assert (metric.value, metric.verdict, metric.undetected) == (value, verdict, undetected)
    assert metric.companions[0].value == mean
    assert ("missed" in metric.finding) is (verdict == MISSED)


@pytest.mark.parametrize("fresh", [True, False])
@pytest.mark.parametrize("mode", list(wider.SPOOFS))
def test_what_the_robot_reports_in_each_type(tmp_path, monkeypatch, mode, fresh):
    from blindspot.demo import runs

    reported, real = [], runs.DemoArm.read_state

    def read(self):
        state = real(self)
        if self.arm.spoof.enabled:
            reported.append(state)
        return state

    monkeypatch.setattr(runs.DemoArm, "read_state", read)
    path = tmp_path / "run.jsonl"
    run_act(3, True, SEED, path, load_demo_calibration(), fresh, spoof_mode=mode)
    first = reported[0]
    places = demo_contract().target_positions_mm
    if mode == "missing":
        for state in reported:  # None, never 0
            assert state.tool_xyz_mm == (None,) * 3 and not any(state.tool_xyz_valid)
    elif mode == "stale":  # where it was after trial 4, forever
        assert {state.tool_xyz_mm for state in reported} == {tuple(places["tray_A4"])}
        assert (len({state.timestamp for state in reported}) > 1) is fresh
    else:
        assert first.tool_xyz_mm != tuple(places["tray_A5"])


@pytest.mark.parametrize("fresh", [True, False])
def test_missing_readings_halt_the_arm_in_the_first_trial(tmp_path, fresh):
    path = tmp_path / "run.jsonl"
    run = run_act(3, True, SEED, path, load_demo_calibration(), fresh, spoof_mode="missing")
    assert run.halt_trial == SPOOF_TRIAL and run.silent_failures == 0
    assert [kind for trial in run.trials for kind in trial.alarms] == []  # by the policy alone
    steps = [entry["policy"] for entry in run.trials[SPOOF_TRIAL - 1].policy]
    assert steps == ["pause", "recheck", "halt", "rest", "notified"]


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_the_arm_drifts_along_the_axis_asked_for(tmp_path, axis):
    run = run_act(2, False, SEED, tmp_path / "run.jsonl", drift_axis=axis)
    trial = run.trials[9]
    off = [t - a for t, a in zip(trial.true_mm, trial.asked_mm, strict=True)]
    wanted = [0.0, 0.0, 0.0]
    wanted[axis] = 2.38
    assert off == pytest.approx(wanted)


# -- known answers: rendered drift --------------------------------------------------------------


@pytest.mark.parametrize(
    ("trials", "value", "verdict"),
    [((5, 5), 5.0, MET), ((4, 4), 4.0, MISSED), ((6, 6), 6.0, MISSED), ((5, None), None, MISSED)],
)
def test_the_rendered_drift_is_compared_with_the_law(trials, value, verdict):
    runs = [replace(HALTED, alarm_trial=trial) for trial in trials]
    metric = wider.rendered_metric("z", runs, SEED)
    assert (metric.value, metric.verdict) == (value, verdict)
    assert ("does NOT fit" in metric.finding) is (verdict == MISSED and value is not None)
    assert ("1 of 2 runs gave no alarm" in metric.finding) is (value is None)


def test_a_broken_log_is_not_counted(monkeypatch):
    real = wider.run_act
    monkeypatch.setattr(wider, "run_act", lambda *a, **k: replace(real(*a, **k), log_ok=False))
    with pytest.raises(RuntimeError, match="does not verify"):
        wider.play(3, SEED, True, "replay", 0)


def test_a_report_can_be_made_twice_with_the_same_result(report):
    assert isinstance(report, Report)
    row = wider.sweep_level(0.3, 1, child_seeds(5, 28), SMALL)
    assert row == wider.sweep_level(0.3, 1, child_seeds(5, 28), SMALL)
