"""Labels, verdicts, missing data and the result files."""

import json
import os
from dataclasses import replace

import pytest

pytest.importorskip("cv2")

from fake_piper import FakeClock, FakePiper  # noqa: E402

from blindspot.drivers import PiperBackend, SimBackend, piper_backend  # noqa: E402
from blindspot.metrics import model  # noqa: E402
from blindspot.metrics.model import (  # noqa: E402
    CLASS_MS,
    MET,
    MISSED,
    NO_DATA,
    NO_TARGET,
    PER_TRIAL,
    SHARE,
    Companion,
    Label,
    Metric,
    Report,
    judge,
    label_of,
    publish,
)
from blindspot.witness.camera import OpenCvCamera, SimCamera  # noqa: E402
from blindspot.witness.markers import SIM_LENS  # noqa: E402

GOOD = {
    "key": "k",
    "name": "Rate",
    "definition": "what it is",
    "value": 0.5,
    "unit": SHARE,
    "target": "at least 40%",
    "verdict": MET,
    "sample_size": 10,
    "sample": "10 things",
    "seed": 3,
    "label": Label.SIMULATION,
}


# -- where a value comes from ----------------------------------------------------------------


def test_only_the_real_sdk_is_a_real_arm(monkeypatch):
    class Changed(PiperBackend):
        pass

    fake = FakePiper(FakeClock())
    assert label_of(PiperBackend()) is Label.REAL_ARM
    for other in (
        PiperBackend(sdk_factory=lambda name: fake),
        Changed(),
        SimBackend(),
        None,
        "real arm",
    ):
        assert label_of(other) is Label.SIMULATION
    # A fake put in the place of the real factory does not count as real either.
    monkeypatch.setattr(piper_backend, "_default_sdk_factory", lambda name: fake)
    assert label_of(PiperBackend()) is Label.SIMULATION


def test_a_real_arm_with_a_simulated_camera_is_not_a_real_measurement():
    arm = PiperBackend()
    assert label_of(arm, OpenCvCamera(0, SIM_LENS)) is Label.REAL_ARM
    assert label_of(arm, SimCamera(lambda: (0.0, 0.0, 0.0))) is Label.SIMULATION
    fake = OpenCvCamera(0, SIM_LENS, capture_factory=lambda index: None)
    assert label_of(arm, fake) is Label.SIMULATION


def test_a_label_is_required():
    values = {name: value for name, value in GOOD.items() if name != "label"}
    with pytest.raises(TypeError, match="label"):
        Metric(**values)
    with pytest.raises(TypeError, match="label"):
        Companion("a", 1.0, SHARE, 1, "1 thing", 3)


@pytest.mark.parametrize("label", ["simulation", "real arm", "hardware", "", None])
def test_only_the_two_labels_are_accepted(label):
    with pytest.raises(ValueError, match="label"):
        Metric(**{**GOOD, "label": label})
    with pytest.raises(ValueError, match="label"):
        Companion("a", 1.0, SHARE, 1, "1 thing", 3, label)


# -- values ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "wrong",
    [
        {"value": float("nan")},
        {"value": float("inf")},
        {"value": True},
        {"value": (0.1, 0.2)},
        {"value": None},  # met without a value
        {"value": None, "verdict": NO_TARGET},
        {"verdict": NO_DATA},
        {"verdict": "passed"},
        {"sample_size": 0},
        {"sample_size": None},
        {"sample_size": -1},
        {"seed": None},
        {"definition": " "},
        {"target": ""},
        {"unit": "furlongs"},
        {"undetected": 1},  # a run without detection, and yet a value
        {"undetected": 1, "value": None},  # and yet met
        {"undetected": 11, "value": None, "verdict": MISSED},
    ],
)
def test_a_metric_that_does_not_make_sense_is_refused(wrong):
    Metric(**GOOD)
    with pytest.raises(ValueError):
        Metric(**{**GOOD, **wrong})


def test_missing_data_is_never_shown_as_zero():
    empty = Metric(**{**GOOD, "value": None, "verdict": NO_DATA, "sample_size": 0})
    assert empty.shown == "no data"
    assert Companion("a", None, SHARE, 0, "0 things", 3, Label.SIMULATION).shown == "no data"
    with pytest.raises(ValueError, match="no data"):
        Companion("a", 0.0, SHARE, 0, "0 things", 3, Label.SIMULATION)
    assert Metric(**{**GOOD, "value": 0.0}).shown == "0.00%"


def test_a_run_without_detection_is_a_missed_target_with_a_count():
    found = Metric(**{**GOOD, "value": None, "verdict": MISSED, "undetected": 2})
    assert found.shown == "never noticed in 2 of 10 runs"


def test_judge():
    assert judge(1.0, lambda v: v >= 1) == MET
    assert judge(0.0, lambda v: v >= 1) == MISSED
    assert judge(None, lambda v: True) == NO_DATA
    assert judge(None, lambda v: True, undetected=1) == MISSED
    assert judge(1.0, lambda v: True, undetected=1) == MISSED


@pytest.mark.parametrize(
    ("value", "unit", "shown"),
    [
        (1.0, SHARE, "100.00%"),
        (0.999999, SHARE, "99.9999%"),  # not "100.00%"
        (0.000004, SHARE, "0.0004%"),  # not "0.00%"
        (0.0025, SHARE, "0.25%"),
        (0.002, PER_TRIAL, "0.00200 per trial, 1 in 500"),
        (0.0, PER_TRIAL, "0.00000 per trial"),
        (10.0, CLASS_MS, "under 10 ms"),
    ],
)
def test_how_values_are_shown(value, unit, shown):
    assert Metric(**{**GOOD, "value": value, "unit": unit}).shown == shown


# -- files -------------------------------------------------------------------------------------


def report():
    also = Companion("with | in it", (0.1, 0.2), SHARE, 5, "5 things", 3, Label.SIMULATION)
    metric = Metric(**GOOD, companions=(also,), limits=("one limit",))
    empty = replace(metric, key="k2", value=None, verdict=NO_DATA, sample_size=0)
    return Report("Title", ("a note",), (metric, empty), {"label": "simulation"})


def test_the_two_files_say_the_same():
    data, text = json.loads(report().to_json()), report().to_markdown()
    first, second = data["metrics"]
    assert (first["value"], first["label"], first["companions"][0]["value"]) == (
        0.5,
        "simulation",
        [0.1, 0.2],
    )
    assert second["value"] is None
    assert "| Rate | **50.00%** | at least 40% | met | 10 things | 3 | simulation |" in text
    assert "| with \\| in it | 10.00% to 20.00% | 5 things | 3 | simulation |" in text
    assert "**no data**" in text and "- one limit" in text


def test_a_report_with_the_same_metric_twice_is_refused():
    metric = Metric(**GOOD)
    with pytest.raises(ValueError, match="different keys"):
        Report("Title", (), (metric, metric), {})


FILES = [("a.json", "new a\n"), ("b.md", "new b\n"), ("last.md", "new last\n")]


def old_files(folder):
    for name, _ in FILES:
        (folder / name).write_text("old", encoding="utf-8")


def test_publish_replaces_all_files_with_unix_line_ends(tmp_path):
    old_files(tmp_path)
    publish(tmp_path, FILES)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == {
        name: text.encode() for name, text in FILES
    }


@pytest.mark.parametrize("moves", [0, 1, 2])
def test_a_crash_never_leaves_the_last_file_with_files_of_another_run(tmp_path, monkeypatch, moves):
    old_files(tmp_path)
    done = []

    def crash(source, target):
        if len(done) == moves:
            raise OSError("disk gone")
        done.append(target)
        real(source, target)

    real = os.replace
    monkeypatch.setattr(model.os, "replace", crash)
    with pytest.raises(OSError, match="disk gone"):
        publish(tmp_path, FILES)
    assert not (tmp_path / "last.md").exists()


def test_a_crash_while_writing_leaves_the_old_files(tmp_path):
    old_files(tmp_path)
    with pytest.raises(UnicodeEncodeError):
        publish(tmp_path, [*FILES[:2], ("last.md", "\ud800")])
    assert [(tmp_path / name).read_text("utf-8") for name, _ in FILES] == ["old"] * 3
    assert len(list(tmp_path.iterdir())) == 3
