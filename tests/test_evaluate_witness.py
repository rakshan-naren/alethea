"""The evaluation script counts what happened. No test requires a target to be met."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from blindspot.core.contract import load_contract  # noqa: E402
from blindspot.witness import experiment as ex  # noqa: E402

SCRIPT = Path(__file__).parents[1] / "scripts" / "evaluate_witness.py"
spec = importlib.util.spec_from_file_location("evaluate_witness", SCRIPT)
script = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = script
spec.loader.exec_module(script)

CONTRACT = load_contract("contracts/place_samples.yaml")
SMALL = ex.Sizes(
    model_trials=2000,
    threshold_trials=20_000,
    false_alarm_trials=20_000,
    run_trials=500,
    sweep_runs=50,
    positions=5,
    pushes=1,
    camera_trials=48,
    drift_sessions=1,
    small_repeats=5,
    small_runs=2,
    order_trials=6,
    alternating_sessions=1,
    alternating_trials=3,
)


@pytest.fixture(scope="module")
def results():
    patch = pytest.MonkeyPatch()
    patch.setattr(ex, "BASELINE_IMAGES", 2)
    try:
        yield script.evaluate(CONTRACT, "place_samples.yaml", 5, 77, SMALL, workers=0)
    finally:
        patch.undo()


def test_seeds_and_sizes_are_the_committed_ones():
    assert (ex.CALIBRATION_SEED, ex.EVALUATION_SEED) == (42, 9100)
    sizes = ex.Sizes()
    assert len(ex.SIGMAS_MM) * len(ex.RHOS_MM) == 42
    assert (sizes.sweep_runs, sizes.run_trials, sizes.positions) == (2000, 2000, 500)
    assert sizes.false_alarm_trials == 400_000 and sizes.threshold_trials >= 400_000
    with pytest.raises(ValueError):
        ex.measure_all(CONTRACT, 7, 7)


def test_results_are_complete_and_labelled(results, tmp_path):
    text = script.write_results(tmp_path, results)
    assert "SIMULATION" in results["label"] and "Simulation only" in text
    assert len(results["sweep"]) == results["fit"]["all"]["n_points"] == 42
    accuracy = results["accuracy"]
    assert accuracy["measured"] + accuracy["missing"] == accuracy["positions"] == 5
    assert json.loads((tmp_path / "witness_results.json").read_text(encoding="utf-8"))
    assert len((tmp_path / "witness_sweep.csv").read_text(encoding="utf-8").splitlines()) == 43
    orders = results["end_to_end"]["no_drift_by_order"]
    assert [row["trials"] for row in orders] == [2, 2, 2, 6, 6]
    assert len(results["alternating"]["gaussian"]) == 24
    assert [row["size_mm"] for row in results["alternating"]["rendered"]] == [1.2, 1.9]
    assert "Errors that change direction" in text
    assert str(Path.home()) not in text and "a = 3.8" in text


def test_gaussian_part_is_reproducible():
    one, two = (ex.measure_level(1.0, 5, 77, 1.0, SMALL) for _ in range(2))
    assert one == two
    assert one != ex.measure_level(1.0, 5, 78, 1.0, SMALL)


def test_missing_measurements_count_as_outside():
    parts = [{"errors": [[0.0, 0.0, 0.0]] * 2, "missing": ["hidden"] * 2, "bump_flags": 0}]
    accuracy = ex._accuracy(parts, 4)
    assert accuracy["share_within_xy"] == accuracy["share_within_xyz"] == 0.5


def test_a_miss_and_a_difference_are_said(results):
    changed = json.loads(json.dumps(results))
    changed["criteria"]["position_xyz"] = script.verdict(False)
    changed["dossier"]["b_agrees"] = False
    text = script.to_markdown(changed)
    assert "| MISSED |" in text and "Finding" in text
