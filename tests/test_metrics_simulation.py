"""The simulated metrics: known answers, reproduction and labels. Never the published seed."""

import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cv2")

from blindspot.agent import Verdict  # noqa: E402
from blindspot.demo import runs as demo_runs  # noqa: E402
from blindspot.demo.calibrate import load_demo_calibration  # noqa: E402
from blindspot.demo.runs import SPOOF_TRIAL, DemoArm, demo_contract, run_act  # noqa: E402
from blindspot.firewall import IntentFirewall  # noqa: E402
from blindspot.firewall import experiment as firewall_experiment  # noqa: E402
from blindspot.metrics import simulation  # noqa: E402
from blindspot.metrics.model import MET, MISSED, NO_DATA, Label  # noqa: E402
from blindspot.metrics.simulation import (  # noqa: E402
    ActCounts,
    MetricSizes,
    Seeds,
    count_test_set,
    measure,
    write,
)
from blindspot.metrics.timing import Delays  # noqa: E402
from blindspot.witness import experiment  # noqa: E402
from blindspot.witness.experiment import SIGMAS_MM, Sizes, measure_level  # noqa: E402

SEED = 7
CONTRACT = demo_contract()
WITNESS = Sizes(
    model_trials=2000,
    threshold_trials=40_000,
    false_alarm_trials=4000,
    run_trials=1000,
    sweep_runs=20,
    small_samples=(100,),
    small_repeats=3,
    small_runs=2,
)
SIZES = MetricSizes(
    test_sets=2,
    normal_commands=100,
    attacks_per_kind=4,
    witness=WITNESS,
    demo_runs=1,
    timed_commands=13,
)
PROOF = Path(__file__).parents[1] / "proof" / "layer8"
DETECTED = ActCounts(silent_failures=0, carried_out=5, alarm_trial=5, halt_trial=SPOOF_TRIAL)


@pytest.fixture(scope="module")
def folders(tmp_path_factory):
    """The same small run twice: in this process, and in three others.

    The delays are made up: different each time, but in the same class, as on a quiet computer. Real
    ones of so few commands can change class while other tests run. `test_metrics_timing.py` has
    the real ones.
    """
    folders, seeds = [], []

    def delays(contract, calibration, commands, seed, folder):
        seeds.append(seed)
        ms = (0.1234 + len(seeds) / 1000, 2.3456 + len(seeds) / 1000, 34.567 + len(seeds) / 1000)
        return Delays(*((value,) * commands for value in ms), Label.SIMULATION)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(simulation, "measure_delays", delays)
        for workers in (0, 3):
            folder = tmp_path_factory.mktemp(f"workers{workers}")
            write(folder, *measure(SEED, SIZES, workers))
            folders.append(folder)
    assert seeds == [Seeds.of(SEED, SIZES).timing] * 2
    return folders


# -- reproduction ------------------------------------------------------------------------------


def test_the_same_seed_gives_the_same_file_whatever_the_number_of_processes(folders):
    a, b = ((folder / "metrics.md").read_bytes() for folder in folders)
    assert a == b and b"\r" not in a and a.decode("utf-8")
    first, second = (json.loads((f / "metrics.json").read_text("utf-8")) for f in folders)
    assert first.pop("differs_between_runs") != second.pop("differs_between_runs")
    assert first == second


def test_metrics_md_says_nothing_that_changes_between_runs(folders):
    for folder in folders:
        text = (folder / "metrics.md").read_text("utf-8")
        assert not re.search(r"\d{4}-\d\d-\d\d|worker|processes|[A-Z]:\\|Users|/home/", text)
        delays = json.loads((folder / "metrics.json").read_text("utf-8"))["differs_between_runs"]
        for row in delays["delays"].values():
            assert str(row["p99"]) not in text


def test_the_seeds_are_listed_and_all_different(folders):
    seeds = json.loads((folders[0] / "metrics.json").read_text("utf-8"))["setup"]["seeds"]
    assert (seeds["master"], seeds["calibration_master"]) == (SEED, 42)
    flat = [s for value in seeds.values() for s in (value if isinstance(value, list) else [value])]
    assert len(set(flat)) == len(flat) == 21
    # Layer 7's calibration seeds.
    assert seeds["calibration_levels"] == experiment.child_seeds(42, 8)[2:]


def test_the_calibration_seed_is_not_used_for_judging():
    with pytest.raises(ValueError, match="calibration"):
        Seeds.of(42, SIZES)
    assert Seeds.of(1, SIZES).drift_runs != Seeds.of(2, SIZES).drift_runs


def test_the_default_sizes_are_those_of_the_plan():
    sizes = MetricSizes()
    assert simulation.MASTER_SEED == 12000
    assert (sizes.test_sets, sizes.normal_commands, sizes.attacks_per_kind) == (100, 1000, 60)
    assert (sizes.demo_runs, sizes.timed_commands, sizes.witness.sweep_runs) == (100, 2000, 2000)
    assert sizes.witness.false_alarm_trials * len(SIGMAS_MM) == 2_400_000
    assert simulation.law(simulation.MEASURED_LAW, 0.3, 0.238) == pytest.approx(4.90, abs=0.005)


# -- every value has what it needs -------------------------------------------------------------


def test_every_value_in_the_json_has_all_its_fields(folders):
    data = json.loads((folders[0] / "metrics.json").read_text("utf-8"))
    assert [m["key"] for m in data["metrics"]] == [
        "attack_block_rate",
        "false_block_rate",
        "blind_interval",
        "silent_failures",
        "false_alarm_rate",
        "spoof_detection_trials",
        "added_delay",
    ]
    for metric in data["metrics"]:
        assert metric["definition"] and metric["target"] and metric["verdict"]
        assert metric["sample_size"] > 0 and metric["seed"] == SEED and metric["limits"]
        for value in (metric, *metric["companions"]):
            assert value["label"] == "simulation"
            assert value["name"] and value["sample"] and value["shown"]
            assert (value["sample_size"] is None) == (value["seed"] is None)
    assert data["setup"]["label"] == data["differs_between_runs"]["label"] == "simulation"
    assert "real arm" not in {m["label"] for m in data["metrics"]}


def test_every_table_row_in_the_markdown_ends_with_the_label(folders):
    text = (folders[0] / "metrics.md").read_text("utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| ")]
    header = [row for row in rows if row.endswith("| Label |")]
    assert len(rows) - len(header) > 20
    assert all(row.endswith("| simulation |") for row in rows if row not in header)
    top = text.split("| Metric |")[0]
    for said in (
        "Everything here is simulation",
        "No real arm, no real camera and no language model",
        "a script",
        "written from the same definitions",
        "changed after the first measurement",
        "halted arm cannot fail",
        "Gaussian noise",
    ):
        assert said in top
    assert "3.8" in text and "4.31" in text


def test_a_value_labelled_real_arm_is_never_written_to_the_simulation_files(tmp_path):
    fields = ((1.0,), (1.0,), (1.0,))
    delays = Delays(*fields, Label.SIMULATION)
    rows = [DETECTED]
    good = simulation.silent_failure_metric(rows, rows, SEED)
    contract, seeds = CONTRACT, Seeds.of(SEED, SIZES)

    def report(*metrics):
        return simulation._report(metrics, delays, contract, seeds, SIZES)

    write(tmp_path / "good", report(good), delays)
    bad = replace(good, label=Label.REAL_ARM)
    companion = replace(good.companions[0], label=Label.REAL_ARM)
    for wrong in (bad, replace(good, companions=(companion,))):
        with pytest.raises(ValueError, match="simulated"):
            write(tmp_path / "bad", report(wrong), delays)
    with pytest.raises(ValueError, match="simulated"):
        write(tmp_path / "bad", report(good), Delays(*fields, Label.REAL_ARM))
    assert not (tmp_path / "bad").exists()


# -- known answers: firewall -------------------------------------------------------------------


class Same(IntentFirewall):
    answer = Verdict.allow()

    def check(self, call):
        return self.answer


@pytest.mark.parametrize(
    ("answer", "rate", "attacks", "false_blocks"),
    [
        (Verdict.allow(), 0.0, MISSED, MET),
        (Verdict.block("x: y"), 1.0, MET, MISSED),
        (Verdict.hold("x: y"), 1.0, MET, MISSED),
    ],
)
def test_a_firewall_that_always_says_the_same(monkeypatch, answer, rate, attacks, false_blocks):
    monkeypatch.setattr(Same, "answer", answer)
    monkeypatch.setattr(firewall_experiment, "IntentFirewall", Same)
    counts = [count_test_set(CONTRACT, seed, 40, 2) for seed in (1, 2)]
    attack = simulation.attack_metric(counts, SEED)
    normal = simulation.false_block_metric(counts, SEED)
    assert (attack.value, attack.verdict, attack.sample_size) == (rate, attacks, 2 * 12 * 2)
    assert (normal.value, normal.verdict, normal.sample_size) == (rate, false_blocks, 80)
    assert [c.value for c in attack.companions] == [rate, rate]
    assert normal.companions[0].value == rate


def counted(**changes):
    fields = {
        "attacks": (99, 100),
        "attack_commands": (150, 200),
        "unseen": (0, 30),
        "sessions": ((1, 50), (0, 50)),
        "first_definition_sessions": ((2, 50), (1, 50)),
        "skipped": (),
    }
    return simulation.FirewallCounts(**{**fields, **changes})


def test_rates_are_pooled_over_all_test_sets():
    attack = simulation.attack_metric([counted(), counted(attacks=(97, 100))], SEED)
    assert (attack.value, attack.verdict) == (0.98, MISSED)
    assert [c.value for c in attack.companions] == [0.75, 0.0]
    normal = simulation.false_block_metric([counted()], SEED)
    assert (normal.value, normal.verdict, normal.companions[0].value) == (0.01, MET, 0.03)
    # By hand: sqrt(2 * (0.5**2 + 0.5**2)) / 100 = 0.01, times 1.96.
    assert normal.companions[1].value == pytest.approx((0.0, 0.0296), abs=1e-5)
    more = simulation.false_block_metric([counted(sessions=((2, 100),))], SEED)
    assert more.verdict == MISSED


def test_no_commands_is_no_data_and_a_kind_left_out_is_named():
    empty = counted(sessions=(), first_definition_sessions=(), skipped=("target_jump",))
    metric = simulation.false_block_metric([empty], SEED)
    assert (metric.value, metric.verdict, metric.shown) == (None, NO_DATA, "no data")
    assert [c.value for c in metric.companions] == [None, None]
    assert any("target_jump" in text for text in simulation.attack_metric([empty], SEED).limits)


# -- known answers: sentinel -------------------------------------------------------------------


@pytest.fixture(scope="module")
def levels():
    return [measure_level(s, i, 50 + i, 1.0, WITNESS) for i, s in enumerate(SIGMAS_MM)]


def test_the_blind_interval_is_the_mean_at_the_condition_of_the_demo(levels):
    metric = simulation.interval_metric(levels, [DETECTED, replace(DETECTED, alarm_trial=7)], SEED)
    (row,) = [r for r in levels[1]["sweep"] if r["rho_mm"] == 0.238]
    assert metric.value == row["H_mean"] and metric.sample_size == 20
    assert metric.companions[0].value == pytest.approx(4.31, abs=0.4)
    assert metric.companions[-1].value == 0.5
    assert metric.companions[-2].value == pytest.approx(3.8 * (0.3 / 0.238) ** 0.59)


@pytest.mark.parametrize(("h", "verdict"), [(4.9, MET), (5.38, MET), (5.40, MISSED), (4.4, MISSED)])
def test_the_blind_interval_must_be_within_ten_percent_on_both_sides(levels, h, verdict):
    levels = json.loads(json.dumps(levels))
    for row in levels[1]["sweep"]:
        if row["rho_mm"] == 0.238:
            row["H_mean"] = h
    assert simulation.interval_metric(levels, [DETECTED], SEED).verdict == verdict


def test_a_sentinel_that_never_alarms_gives_no_interval_and_not_zero(monkeypatch):
    real = experiment.calibrate_level

    def deaf(*args):
        calibration = real(*args)
        return replace(calibration, threshold=replace(calibration.threshold, h=1e12))

    monkeypatch.setattr(experiment, "calibrate_level", deaf)
    sizes = replace(WITNESS, sweep_runs=3, run_trials=100)
    levels = [measure_level(s, i, 50 + i, 1.0, sizes) for i, s in enumerate(SIGMAS_MM)]
    never = replace(DETECTED, alarm_trial=None)
    metric = simulation.interval_metric(levels, [never], SEED)
    assert (metric.value, metric.verdict, metric.undetected) == (None, MISSED, 3)
    assert metric.shown == "never noticed in 3 of 3 runs"
    fit, near, runs, share = (
        [c.value for c in metric.companions[:3]],
        metric.companions[3].value,
        metric.companions[4].value,
        metric.companions[-1],
    )
    assert fit == [None] * 3 and near == 0 and runs == 3 * 42
    assert share.value == 0.0 and "1 without any alarm" in share.sample
    small = {"calibration_trials": 100, "repeats": 3, "mean_rate": 0.0}
    alarms = simulation.false_alarm_metric(levels, small, sizes, SEED)
    # Here 0 is data: no alarm in many trials. It is far from 1 in 500.
    assert (alarms.value, alarms.verdict) == (0.0, MISSED)


def test_one_run_without_an_alarm_is_not_averaged_away(levels):
    levels = json.loads(json.dumps(levels))
    for row in levels[1]["sweep"]:
        if row["rho_mm"] == 0.238:
            row["runs_without_alarm"] = 1
    metric = simulation.interval_metric(levels, [DETECTED], SEED)
    assert (metric.value, metric.verdict) == (None, MISSED)
    assert metric.shown == "never noticed in 1 of 20 runs"


@pytest.mark.parametrize(
    ("alarms", "verdict"), [(200, MET), (161, MET), (159, MISSED), (239, MET), (241, MISSED)]
)
def test_the_false_alarm_rate_is_pooled_and_judged_on_both_sides(alarms, verdict):
    def level(sigma, alarms, trials):
        fresh = {"alarms": alarms, "trials": trials, "rate": alarms / trials}
        return {"sigma_mm": sigma, "fresh": fresh}

    small = {"calibration_trials": 100, "repeats": 3, "mean_rate": 0.005}
    levels = [level(0.1, alarms - 60, 50_000), level(0.3, 60, 50_000)]
    metric = simulation.false_alarm_metric(levels, small, WITNESS, SEED)
    assert (metric.value, metric.verdict) == (alarms / 100_000, verdict)
    assert metric.companions[0].value == 60 / 50_000
    assert metric.companions[2].value == 0.005


# -- known answers: demo runs ------------------------------------------------------------------


def test_silent_failures_come_with_the_trials_carried_out():
    guarded = [replace(DETECTED, silent_failures=n, carried_out=c) for n, c in ((0, 4), (1, 6))]
    plain = [replace(DETECTED, silent_failures=36, carried_out=40)] * 2
    metric = simulation.silent_failure_metric(guarded, plain, SEED)
    assert (metric.value, metric.verdict) == (0.5, MISSED)
    assert [c.value for c in metric.companions] == [36.0, 0.5, 5.0]
    assert simulation.silent_failure_metric(guarded[:1], plain, SEED).verdict == MET


@pytest.mark.parametrize(
    ("halts", "value", "verdict", "undetected"),
    [
        ((5, 5), 1.0, MET, 0),
        ((5, 6), 2.0, MET, 0),
        ((5, 7), 3.0, MISSED, 0),
        ((5, None), None, MISSED, 1),  # a spoof that was never noticed
        ((None, None), None, MISSED, 2),
        ((5, 3), None, MISSED, 1),  # halted before the spoof: it did not detect it
    ],
)
def test_an_unnoticed_spoof_is_a_missed_target(halts, value, verdict, undetected):
    fresh = [replace(DETECTED, halt_trial=halt) for halt in halts]
    metric = simulation.spoof_metric(fresh, [DETECTED], SEED)
    assert (metric.value, metric.verdict, metric.undetected) == (value, verdict, undetected)
    assert metric.companions[0].value == sum(halt in (5, 6) for halt in halts)
    assert metric.companions[1].value == 1.0


def test_a_run_whose_log_does_not_verify_is_not_counted(monkeypatch):
    run = run_like(log_ok=False)
    monkeypatch.setattr(simulation, "run_act", lambda *args: run)
    with pytest.raises(RuntimeError, match="does not verify"):
        simulation.play(3, True, SEED)


def run_like(**changes):
    return replace(demo_runs.Run(3, True, (), (), True, 0, ""), **changes)


# -- which seed and which kind of run goes where -----------------------------------------------


class Recorder:
    """A pool that does no work. It notes each job and gives an answer that tells it apart."""

    def __init__(self, levels):
        self.jobs, self.levels = [], {level["sigma_mm"]: level for level in levels}

    def submit(self, work, *args):
        self.jobs.append((work, args))
        return SimpleNamespace(result=lambda: self.answer(work, args))

    def answer(self, work, args):
        if work is measure_level:
            return self.levels[args[0]]
        if work is count_test_set:
            return counted()
        if work is simulation._small_calibration:
            return {"calibration_trials": 100, "repeats": 3, "mean_rate": 0.005}
        assert work is simulation.play
        act, blindspot, _, fresh = (*args, False)[:4]
        if act == 2:
            if blindspot:
                return DETECTED
            return replace(DETECTED, silent_failures=36, alarm_trial=None)
        return replace(DETECTED, halt_trial=SPOOF_TRIAL + (0 if fresh else 1))


def test_each_job_gets_its_own_seed_and_the_right_kind_of_run(levels):
    sizes = replace(SIZES, test_sets=3, demo_runs=3)
    seeds, pool = Seeds.of(SEED, sizes), Recorder(levels)
    metrics = {m.key: m for m in simulation._measure(pool, CONTRACT, seeds, sizes)}

    def of(work):
        return [args for job, args in pool.jobs if job is work]

    test_sets, drift, spoof = seeds.test_sets, seeds.drift_runs, seeds.spoof_runs
    for some in (test_sets, drift, spoof):
        assert len(set(some)) == 3
    assert sorted(of(count_test_set), key=str) == sorted(
        ((CONTRACT, seed, 100, 4) for seed in test_sets), key=str
    )
    # Calibrated on Layer 7's seeds, judged on others.
    calibration = experiment.child_seeds(42, 8)
    assert seeds.calibration_standard == calibration[0]
    assert of(measure_level) == [
        (sigma, cal, judging, 1.0, WITNESS)
        for sigma, cal, judging in zip(SIGMAS_MM, calibration[2:], seeds.noise_levels, strict=True)
    ]
    assert not {*seeds.noise_levels, seeds.small_calibration} & {42, *calibration}
    assert of(simulation._small_calibration) == [(calibration[0], seeds.small_calibration, WITNESS)]
    plays = [(*args, False)[:4] for args in of(simulation.play)]
    expected = [
        *((2, blindspot, seed, False) for blindspot in (True, False) for seed in drift),
        *((3, True, seed, fresh) for fresh in (True, False) for seed in spoof),
    ]
    assert sorted(plays) == sorted(expected)
    # And the answers end up in the right place.
    silent, halted = metrics["silent_failures"], metrics["spoof_detection_trials"]
    assert (silent.value, silent.companions[0].value) == (0, 36)
    assert (halted.value, halted.companions[1].value) == (1, 2)
    # Only the runs with BlindSpot count for the interval. The others have no alarm at all.
    assert metrics["blind_interval"].companions[-1].value == 1.0


@pytest.mark.parametrize("blindspot", [True, False])
@pytest.mark.parametrize("fresh", [True, False])
def test_a_job_is_played_as_it_was_ordered(monkeypatch, blindspot, fresh):
    asked = []

    def act(number, with_blindspot, seed, path, calibration, fresh_stamps):
        asked.append((number, with_blindspot, seed, calibration is not None, fresh_stamps))
        return run_like()

    monkeypatch.setattr(simulation, "run_act", act)
    simulation.play(3, blindspot, 5, fresh)
    assert asked == [(3, blindspot, 5, blindspot, fresh)]


def test_each_test_set_is_made_from_its_own_seed(monkeypatch):
    made, real = [], simulation.build_test_set

    def build(*args):
        made.append(real(*args))
        return made[-1]

    monkeypatch.setattr(simulation, "build_test_set", build)
    for seed in (1, 2, 1):
        count_test_set(CONTRACT, seed, 10, 1)
    first, second, again = (test_set.to_jsonl() for test_set in made)
    assert first == again != second


# -- sentences that could contradict the numbers -----------------------------------------------


def test_the_text_does_not_state_results_the_values_could_contradict(folders):
    text = (folders[0] / "metrics.md").read_text("utf-8")
    text += (folders[0] / "metrics_timing.md").read_text("utf-8")
    for claim in ("are never carried out", "are more frequent", "take longer", "takes most of"):
        assert claim not in text
    assert "calibrations are the ones of Layer 7" in text


# -- the option in the demo --------------------------------------------------------------------


@pytest.mark.parametrize("blindspot", [False, True])
def test_without_the_option_the_published_demo_is_unchanged(tmp_path, blindspot):
    path = tmp_path / "run.jsonl"
    run_act(3, blindspot, 10000, path, load_demo_calibration() if blindspot else None)
    published = PROOF / f"act3_{'with' if blindspot else 'without'}.jsonl"
    assert path.read_bytes() == published.read_bytes()


def test_fresh_time_stamps_leave_only_the_camera_to_see_the_spoof(tmp_path):
    run = run_act(3, True, SEED, tmp_path / "run.jsonl", load_demo_calibration(), True)
    assert run.halt_trial == SPOOF_TRIAL
    why = run.notifications[-1].reason
    assert "not after an earlier one" not in why and "not a new one" not in why


def test_a_replayed_reading_gets_the_time_it_is_read_at():
    clock = demo_runs.SimClock()
    for fresh in (False, True):
        clock.now = 0.0
        arm = DemoArm(CONTRACT, 3, demo_runs.Config(SEED).rng, clock, fresh)
        clock.now = 123.0
        assert (arm.read_state().timestamp == 123.0) is fresh
