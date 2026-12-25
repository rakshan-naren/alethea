"""The demo's pictures and video files."""

import json

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from blindspot.demo import __main__ as demo  # noqa: E402
from blindspot.demo import video  # noqa: E402
from blindspot.demo.calibrate import load_demo_calibration  # noqa: E402
from blindspot.demo.runs import demo_contract, run_act  # noqa: E402

SEED = 7


@pytest.fixture(autouse=True)
def forbid_real_camera(monkeypatch):
    """Instead of the guard in conftest: a file may be opened, a camera may not."""
    real = cv2.VideoCapture

    def files_only(source, *args):
        assert isinstance(source, str), "a test tried to open a camera"
        return real(source, *args)

    monkeypatch.setattr(cv2, "VideoCapture", files_only)


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("runs")
    calibration = load_demo_calibration()
    return {
        act: tuple(
            run_act(
                2 if act == "pause" else act,
                on,
                seed,
                folder / f"{seed}{act}{on}.jsonl",
                calibration if on else None,
            )
            for on in (False, True)
        )
        # The last one has a pause with a passed re-check.
        for act, seed in ((1, SEED), (2, SEED), (3, SEED), ("pause", 700))
    }


def flat(number, size=video.GIF_SIZE):
    image = np.full((size[1], size[0], 3), 250, dtype=np.uint8)
    cv2.rectangle(image, (20 * number, 40), (20 * number + 60, 90), (0, 94, 213), -1)
    return image


def test_the_story_tells_what_the_log_says(runs):
    titles = [beat.title for beats in video.story(runs[2][1]) for beat in beats]
    halt = runs[2][1].halt_trial
    assert titles[halt - 1 : halt + 4] == [
        "ALARM", "PAUSED", "RE-CHECK FAILED", "HALTED", "HALTED",
    ]  # fmt: skip
    titles = [beat.title for beats in video.story(runs[1][1]) for beat in beats]
    assert titles[4:6] == ["BLOCKED", "HALTED"] and "SILENT FAILURE" not in titles


def test_nothing_is_said_before_it_happens(runs):
    """While the tool is on its way, the words do not claim that it has arrived."""
    for act in (1, 3):
        beat = next(
            b
            for beats in video.story(runs[act][1])
            for b in beats
            if b.title == "HALTED" and b.path
        )
        before = (1.0, 2.0, 3.0)
        moving, there = (video._on_the_way(beat, before, share) for share in (0.5, 1.0))
        assert moving.believed == before and there.believed == beat.believed
        assert not moving.compare and there.compare
        assert "goes to its rest pose" in moving.text and moving.on_the_way
        assert "at rest" not in moving.text and "told" not in moving.text
        assert "Arm at rest. Operator told." in there.text and not there.on_the_way


def test_no_figures_while_the_tool_is_on_its_way(runs, monkeypatch):
    beat = video.story(runs[2][0])[-1][0]
    painter, words = video.Painter(demo_contract(), 2), []
    monkeypatch.setattr(painter, "text", lambda image, text, *args, **kwargs: words.append(text))
    for share, figures in ((0.5, False), (1.0, True)):
        words.clear()
        shown = video._on_the_way(beat, (0.0, 0.0, 0.0), share)
        painter._close_up(np.zeros((720, 1280, 3), np.uint8), 0, shown, (1.0, 2.0, 3.0))
        assert any("mm off" in text for text in words) is figures and words


def test_the_end_card_says_how_much_was_not_done(runs):
    run = runs[2][1]
    left = 40 - run.halt_trial
    assert f"{left} of 40 trials were not carried out." in video._outcome(run)
    assert "carried out" not in video._outcome(runs[2][0])


@pytest.mark.parametrize("act", [1, 2, 3])
def test_the_counter_ends_at_the_number_of_silent_failures(runs, act):
    for run in runs[act]:
        assert video.story(run)[-1][-1].silent == run.silent_failures


@pytest.mark.parametrize("act", [1, 2, 3, "pause"])
def test_no_words_are_cut_off(runs, act):
    painter = video.Painter(demo_contract(), 2 if act == "pause" else act)
    room = video.SIZE[0] - 16 - video._COLUMNS[3]
    for run in runs[act]:
        for beat in (beat for beats in video.story(run) for beat in beats):
            for text in (beat.text, beat.going or ""):
                lines = painter.wrapped(text, 20, room)
                assert len(lines) <= 4 and all(painter.width(line, 20) <= room for line in lines)
            assert painter.width(beat.title, 23, 700) <= room - 24


@pytest.mark.parametrize("act", [1, 2, 3])
def test_length_and_size_of_the_pictures(runs, act):
    count = 0
    for image in video.pictures(demo_contract(), *runs[act]):
        if count == 0:
            assert image.shape == (720, 1280, 3) and image.dtype == np.uint8
        count += 1
    assert 10 <= count / video.FPS <= 25


def test_gif_pictures_come_back_as_drawn(tmp_path):
    images = [flat(n) for n in (0, 1, 1, 2)]
    path = tmp_path / "a.gif"
    assert video.write_gif(images, path, 20) == 3  # the repeated one only lasts longer
    ok, animation = cv2.imreadanimation(str(path))
    assert ok and [int(d) for d in animation.durations] == [200, 400, 200]
    for found, wanted in zip(animation.frames, (images[0], images[1], images[3]), strict=True):
        assert np.abs(found[:, :, :3].astype(int) - wanted).max() <= 1


def test_gif_compression_survives_noise(tmp_path):
    """Enough different pixels to fill the code table several times."""
    from blindspot.core.config import Config

    rng = Config(1).rng
    images = [
        (rng.integers(0, 4, size=(120, 160, 3)) * 80).astype(np.uint8).repeat(1, axis=0)
        for _ in range(2)
    ]
    path = tmp_path / "noise.gif"
    video.write_gif(images, path, 10)
    _, animation = cv2.imreadanimation(str(path))
    for found, wanted in zip(animation.frames, images, strict=True):
        assert np.abs(found[:, :, :3].astype(int) - wanted).max() <= 1


def test_damaged_videos_are_noticed(tmp_path):
    images = [flat(n, video.SIZE) for n in range(8)]
    mp4, gif = tmp_path / "a.mp4", tmp_path / "a.gif"
    first, second = video.write_videos(iter(images), mp4, gif)
    assert (first.frames, first.width, first.height) == (8, 1280, 720)
    assert (second.frames, second.width, second.height) == (4, 960, 540)
    with pytest.raises(video.VideoError):
        video._check_mp4(mp4, 9)
    with pytest.raises(video.VideoError):
        video._check_gif(gif, 5, 1.0)
    mp4.write_bytes(mp4.read_bytes()[:200])
    with pytest.raises(video.VideoError):
        video._check_mp4(mp4, 8)


def test_the_command_writes_everything_and_repeats(tmp_path, capsys):
    outs = [tmp_path / "one", tmp_path / "two"]
    for out in outs:
        assert demo.main(["--act", "1", "--seed", str(SEED), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "SIMULATION" in text and "not a language model" in text and "no checks at all" in text
    names = sorted(path.name for path in outs[0].iterdir())
    assert names == sorted(demo.files_of([1]))
    for name in names:
        assert (outs[0] / name).read_bytes() == (outs[1] / name).read_bytes(), name
    summary = json.loads((outs[0] / "summary.json").read_text(encoding="utf-8"))
    for item in summary["acts"][0]["videos"]:
        assert item["bytes"] == (outs[0] / item["file"]).stat().st_size < 3_000_000


def test_a_missed_criterion_shows_in_the_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(demo, "judge", lambda a, b: [demo.Criterion("x", False, "no")])
    out = str(tmp_path / "out")
    assert demo.main(["--act", "1", "--no-video", "--seed", str(SEED), "--out", out]) == 1
    assert "MISSED x" in capsys.readouterr().out
    monkeypatch.setattr(demo, "play", lambda *args: (_ for _ in ()).throw(OSError("full")))
    assert demo.main(["--act", "1", "--no-video", "--seed", str(SEED), "--out", out]) == 2
