"""The delay per command: what counts as a delay, and what the files say about it."""

from types import SimpleNamespace

import pytest

pytest.importorskip("cv2")

from blindspot.demo.calibrate import load_demo_calibration  # noqa: E402
from blindspot.demo.runs import demo_contract  # noqa: E402
from blindspot.drivers import SimBackend  # noqa: E402
from blindspot.firewall import IntentFirewall  # noqa: E402
from blindspot.log import BlackBoxLog  # noqa: E402
from blindspot.metrics import timing  # noqa: E402
from blindspot.metrics.model import MET, MISSED, NO_DATA, Label  # noqa: E402
from blindspot.metrics.simulation import delay_metric  # noqa: E402
from blindspot.metrics.timing import (  # noqa: E402
    Delays,
    delay_class,
    measure_delays,
    timing_markdown,
)
from blindspot.policy import PolicyCheck  # noqa: E402
from blindspot.witness.camera import SimCamera  # noqa: E402
from blindspot.witness.witness import WitnessCheck  # noqa: E402

COMMANDS = 3


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Time that only passes in `slow` methods, so that a busy computer changes nothing."""
    clock = SimpleNamespace(now=1000.0)
    clock.perf_counter = lambda: clock.now
    monkeypatch.setattr(timing, "time", clock)
    return clock


def slow(monkeypatch, clock, owner, name, seconds=0.02):
    real = getattr(owner, name)

    def wait(*args, **kwargs):
        clock.now += seconds
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, wait)


def timed(tmp_path):
    return measure_delays(demo_contract(), load_demo_calibration(), COMMANDS, 7, tmp_path)


@pytest.mark.parametrize(
    ("ms", "limit"),
    [(0.0001, 1), (0.99, 1), (1.0, 10), (9.99, 10), (10.0, 100), (99.0, 100), (250.0, 1000)],
)
def test_the_classes_are_powers_of_ten(ms, limit):
    assert delay_class(ms) == limit


def test_the_two_longer_delays_are_never_under_1_ms():
    # Their medians are close to 1 ms, and `metrics.md` must not change between runs.
    metric = delay_metric(Delays((0.2,), (0.9,), (1.3,), Label.SIMULATION), 7)
    assert [c.shown for c in metric.companions] == ["under 10 ms", "under 10 ms"]


def test_the_decision_is_the_time_of_all_three_checks(tmp_path, monkeypatch, clock):
    for owner in (IntentFirewall, WitnessCheck, PolicyCheck):
        slow(monkeypatch, clock, owner, "check", 0.05)
    delays = timed(tmp_path)
    assert delays.decision == pytest.approx((150.0,) * COMMANDS)
    assert all(b >= d for b, d in zip(delays.before_the_arm, delays.decision, strict=True))
    metric = delay_metric(delays, 7)
    assert metric.value >= 100 and metric.verdict == MISSED


def test_the_log_counts_before_the_arm_moves_but_not_as_decision(tmp_path, monkeypatch, clock):
    slow(monkeypatch, clock, BlackBoxLog, "append")
    delays = timed(tmp_path)
    assert delays.before_the_arm == pytest.approx((20.0,) * COMMANDS)
    assert min(delays.whole_call) >= 59
    assert delays.decision == (0.0,) * COMMANDS


def test_the_robot_and_the_picture_are_not_counted(tmp_path, monkeypatch, clock):
    slow(monkeypatch, clock, SimBackend, "move", 0.3)
    slow(monkeypatch, clock, SimCamera, "read", 0.1)
    delays = timed(tmp_path)
    assert delays.whole_call == pytest.approx((0.0,) * COMMANDS, abs=1e-6)
    assert delays.label is Label.SIMULATION


@pytest.mark.parametrize(
    ("ms", "value", "verdict"), [(0.2, 1, MET), (4.9, 10, MET), (5.1, 10, MISSED)]
)
def test_the_verdict_is_on_the_exact_time(ms, value, verdict):
    metric = delay_metric(Delays((ms,) * 5, (), (), Label.SIMULATION), 7)
    assert (metric.value, metric.verdict) == (value, verdict)


def test_the_value_is_the_99th_percentile_and_the_others_are_medians():
    # Of 100 commands 3 are slow, so the median and the 95th percentile are not.
    decision = (0.2,) * 97 + (60.0,) * 3
    before, whole = (2.0,) * 97 + (400.0,) * 3, (20.0,) * 97 + (4000.0,) * 3
    metric = delay_metric(Delays(decision, before, whole, Label.SIMULATION), 7)
    assert (metric.shown, metric.verdict) == ("under 100 ms", MISSED)
    assert [c.shown for c in metric.companions] == ["under 10 ms", "under 100 ms"]
    assert all("median" in c.name and c.sample_size == 100 for c in metric.companions)
    assert "decision only" in metric.name


def test_no_commands_is_no_data():
    delays = Delays((), (), (), Label.SIMULATION)
    metric = delay_metric(delays, 7)
    assert (metric.value, metric.verdict) == (None, NO_DATA)
    assert [c.value for c in metric.companions] == [None, None]
    assert "| 0 | no data | no data |" in timing_markdown(delays)


def test_the_timing_file_says_whether_the_second_delay_is_under_five_ms():
    for ms, said in ((4.0, "4.0 ms, under 5 ms"), (6.0, "6.0 ms, NOT under 5 ms")):
        text = timing_markdown(Delays((0.1,), (ms,), (9.0,), Label.SIMULATION))
        assert said in text and "differ from run to run" in text
        rows = [r for r in text.splitlines() if r.startswith("| ") and "Label" not in r]
        assert len(rows) == 3 and all(row.endswith("| simulation |") for row in rows)
