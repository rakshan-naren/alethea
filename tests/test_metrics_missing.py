"""The section on the missing-reading fix: known answers, and that it only adds."""

import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from blindspot.metrics import missing  # noqa: E402
from blindspot.metrics.model import MET, MISSED, Label  # noqa: E402
from blindspot.metrics.wider import Played  # noqa: E402
from blindspot.witness.experiment import _Now  # noqa: E402

ROOT = Path(__file__).parents[1]
# Of the files as committed with Layer 9.1, before the fix.
OLD = {
    "metrics.md": "5b6b290fe4de4fb312294bd660641f782c3847d6d85ec5ad433d2699255d69de",
    "metrics.json": "e31a5e012ce4067a45df32695f4e63526f77a08748b629d1166a3335f139b251",
}


def published():
    return tuple((ROOT / name).read_bytes().decode() for name in OLD)


@pytest.fixture(scope="module")
def report():
    return missing.measure(_Now(), 7, 1)


def test_the_published_files_are_the_old_ones_with_a_section_added():
    markdown, data = published()
    before, old = missing.without_section(markdown, data)
    assert hashlib.sha256(before.encode()).hexdigest() == OLD["metrics.md"]
    text = missing._dump(old)
    assert hashlib.sha256(text.encode()).hexdigest() == OLD["metrics.json"]
    assert markdown.startswith(before) and data.startswith(text[:-3])
    assert markdown[len(before) :].startswith(f"\n# {missing.TITLE}\n")


def test_both_published_files_say_the_same():
    markdown, data = published()
    section = markdown.partition(f"\n# {missing.TITLE}\n")[2]
    for metric in json.loads(data)[missing.KEY]["metrics"]:
        assert f"| {metric['name']} | **{metric['shown']}** |" in section


def test_the_runs_are_those_of_the_older_sections():
    data = json.loads(published()[1])
    seeds = data[missing.KEY]["setup"]["seeds"]
    assert seeds["wider"] == data["wider_evidence"]["setup"]["seeds"]["spoof_runs"]
    assert seeds["layer_9"] == data["setup"]["seeds"]["spoof_runs"]


def test_what_was_measured(report):
    assert [metric.key for metric in report.metrics] == [
        "spoof_replay", "spoof_stale", "spoof_missing", "silent_missing",
        "spoof_detection_trials",
    ]  # fmt: skip
    assert report.labels == {Label.SIMULATION}


def test_adding_the_section_twice_gives_the_same_files(report):
    once = missing.add_section(*published(), report)
    assert missing.add_section(*once, report) == once


def test_files_that_do_not_fit_together_are_refused(report):
    markdown, data = missing.add_section(*published(), report)
    before, old = missing.without_section(markdown, data)
    for pair in ((before, data), (markdown, missing._dump(old))):
        with pytest.raises(ValueError, match="only one"):
            missing.without_section(*pair)
    with pytest.raises(ValueError, match="as this program writes it"):
        missing.without_section(before, json.dumps(old))
    moved = missing._dump({missing.KEY: {}, **old})
    with pytest.raises(ValueError, match="last part"):
        missing.without_section(markdown, moved)


@pytest.mark.parametrize(
    ("silent", "value", "verdict"), [((0, 0), 0.0, MET), ((0, 2), 1.0, MISSED)]
)
def test_one_silent_failure_misses_the_target(silent, value, verdict):
    runs = [Played(n, None, 5) for n in silent]
    metric = missing.silent_metric(runs[:1], runs[1:], 7)
    assert (metric.value, metric.verdict, metric.sample_size) == (value, verdict, 2)
    assert metric.companions[0].value == max(silent)


def test_a_folder_without_the_files_is_an_error(tmp_path, capsys):
    assert missing.main(["--out", str(tmp_path), "--workers", "1"]) == 2
    assert "did not work" in capsys.readouterr().err and not list(tmp_path.iterdir())
