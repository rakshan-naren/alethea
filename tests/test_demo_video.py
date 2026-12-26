"""The demo's pictures and video files."""

import json
from dataclasses import replace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from blindspot.demo import __main__ as demo  # noqa: E402
from blindspot.demo import video  # noqa: E402
from blindspot.demo.calibrate import load_demo_calibration  # noqa: E402
from blindspot.demo.runs import demo_contract, run_act  # noqa: E402

SEED = 7
REPEATS = video.Repeats(100, 12.34, 100)  # as wide as it gets


def written(monkeypatch, *arguments):
    """The captions above the pictures and on the last card, in order, without drawing."""
    captions = []
    monkeypatch.setattr(
        video.Painter, "picture", lambda self, beats, places, caption="": captions.append(caption)
    )
    monkeypatch.setattr(
        video.Painter, "card", lambda self, title, lines, foot, caption="": captions.append(caption)
    )
    list(video.pictures(demo_contract(), *arguments))
    return captions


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
                {"pause": 2, "camera": 3}.get(act, act),
                on,
                seed,
                folder / f"{seed}{act}{on}.jsonl",
                calibration if on else None,
                fresh_stamps=act == "camera",
            )
            for on in (False, True)
        )
        # The last one has a pause with a passed re-check.
        for act, seed in ((1, SEED), (2, SEED), (3, SEED), ("pause", 700), ("camera", SEED))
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


@pytest.mark.parametrize("act", [1, 2, 3, "pause", "camera"])
def test_no_words_are_cut_off(runs, act):
    painter = video.Painter(demo_contract(), runs[act][0].act)
    room = video.SIZE[0] - 16 - video._COLUMNS[3]
    for run in runs[act]:
        for beat in (beat for beats in video.story(run) for beat in beats):
            for text in (beat.text, beat.going or ""):
                lines = painter.wrapped(text, 20, room)
                assert len(lines) <= 4 and all(painter.width(line, 20) <= room for line in lines)
            assert painter.width(beat.title, 23, 700) <= room - 24


@pytest.mark.parametrize("act", [1, 2, 3, "camera"])
def test_length_and_size_of_the_pictures(runs, act):
    count = 0
    for image in video.pictures(demo_contract(), *runs[act], REPEATS, act == "camera"):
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


# -- captions -----------------------------------------------------------------------------------


def repeats_file(path, counts, **changes):
    summary = {str(n): counts.count(n) for n in set(counts)}
    data = {
        "runs": len(counts),
        "acts": {"2": {"silent_failures_with": summary}},
        "rows": [{"acts": {"2": {"silent_failures_with": n}}} for n in counts],
        **changes,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_caption_of_act_2_has_the_numbers_of_the_published_repeats(runs, monkeypatch):
    data = json.loads(video.REPEATS_FILE.read_text(encoding="utf-8"))
    counts = [row["acts"]["2"]["silent_failures_with"] for row in data["rows"]]
    mean, with_one = sum(counts) / len(counts), sum(n > 0 for n in counts)
    figures = f"over 100 runs: mean {mean:.2f}, {with_one} of 100 runs had at least one"
    captions = written(monkeypatch, *runs[2], video.load_repeats())
    own = runs[2][1].silent_failures
    words = "1 silent failure" if own == 1 else f"{own} silent failures"
    assert captions[-1] == f"This run: {words}; {figures}."
    shown = [caption for caption in captions if "so far" in caption]
    assert shown and all(caption.endswith(figures) for caption in shown)
    assert shown[0].startswith("With BlindSpot, this run: 0 silent failures so far")
    assert f"this run: {words} so far" in shown[-1]


def test_the_figures_are_worked_out_from_the_runs(tmp_path):
    found = video.load_repeats(repeats_file(tmp_path / "r.json", [0, 2, 1, 0]))
    assert found == video.Repeats(4, 0.75, 2)
    assert found.words == "over 4 runs: mean 0.75, 2 of 4 runs had at least one"


@pytest.mark.parametrize(
    "changes",
    [
        {"rows": []},
        {"runs": 3},
        {"runs": None},
        {"rows": [{"acts": {}}] * 2},
        {"rows": [{"acts": {"2": {"silent_failures_with": None}}}] * 2},
        {"acts": {"2": {"silent_failures_with": {"0": 2}}}},
    ],
)
def test_without_good_repeats_there_is_no_caption(tmp_path, changes):
    with pytest.raises(video.VideoError, match="r.json"):
        video.load_repeats(repeats_file(tmp_path / "r.json", [0, 1], **changes))


@pytest.mark.parametrize("text", [None, "", "mine", "[]", "null"])
def test_a_missing_or_damaged_repeats_file_is_an_error(tmp_path, text, monkeypatch, capsys):
    path = tmp_path / "repeats.json"
    if text is not None:
        path.write_text(text)
    with pytest.raises(video.VideoError, match="scripts/evaluate_demo.py"):
        video.load_repeats(path)
    monkeypatch.setattr(demo, "load_repeats", lambda: video.load_repeats(path))
    out = tmp_path / "out"
    assert demo.main(["--act", "2", "--seed", str(SEED), "--out", str(out)]) == 2
    assert "repeats.json" in capsys.readouterr().err and not out.exists()


def test_a_video_of_act_2_without_figures_is_refused(runs):
    with pytest.raises(video.VideoError):
        next(video.pictures(demo_contract(), *runs[2]))


def test_the_checks_that_fired_come_from_the_log(runs, monkeypatch):
    large, drift = "camera witness (large error)", "camera witness (drift)"
    old, camera = runs[3][1], runs["camera"][1]
    assert video.fired_checks(old) == [video.TIME_RULE, large, drift]
    assert video.fired_checks(camera) == [large, drift, "re-check at home"]
    assert not video.caught_by_camera(old) and video.caught_by_camera(camera)
    assert video.fired_checks(runs[1][1]) == ["intent firewall"]

    for act, by_camera in ((3, False), ("camera", True)):
        captions = written(monkeypatch, *runs[act], None, by_camera)
        assert "Checks that fired" in captions[-1]
        assert ("Caught by camera witness" in captions[-1]) is by_camera
        assert ("time-stamp rule" in captions[-1]) is not by_camera
        assert any("fresh time stamps" in caption for caption in captions) is by_camera


def test_nothing_about_time_stamps_is_in_the_log_of_the_variant(runs):
    """The whole of what the policy wrote, not only the reasons `fired_checks` looks at."""
    for act, mentioned in ((3, True), ("camera", False)):
        text = json.dumps([entry for trial in runs[act][1].trials for entry in trial.policy])
        words = ("has the time", "not a new one", "time stamp")
        assert any(word in text for word in words) is mentioned
    assert runs["camera"][1].trials[4].alarms == ("large error", "drift")


def test_a_catch_by_another_check_is_not_given_to_the_camera(runs):
    run = runs["camera"][1]

    def with_halt(reasons, alarms):
        trials = list(run.trials)
        entry = {"policy": "halt", "reasons": reasons}
        trials[4] = replace(trials[4], policy=(entry,), alarms=alarms)
        return replace(run, trials=tuple(trials))

    drift = "drift: witness errors add up"
    old = "the re-check failed: the robot's reading is not a new one (time 1, earlier 2)"
    assert video.caught_by_camera(with_halt([drift], ("drift",)))
    assert not video.caught_by_camera(with_halt([drift, old], ("drift",)))
    assert not video.caught_by_camera(with_halt(["a command was blocked: x"], ()))
    assert not video.caught_by_camera(with_halt(["witness blind: x"], ("witness blind",)))
    assert video.fired_checks(with_halt(["something new"], ())) == ["something new"]


@pytest.mark.parametrize("act", [2, 3, "pause", "camera"])
def test_no_caption_is_cut_off(runs, act, monkeypatch):
    captions = written(monkeypatch, *runs[act], REPEATS, act == "camera")
    painter = video.Painter(demo_contract(), runs[act][0].act, ", PiPER-realistic")
    for caption in captions[:-1]:
        assert painter.width(caption, video.CAPTION_SIZE, 600) <= video.SIZE[0] - 32, caption
    room = video.SIZE[0] - 220
    lines = painter.wrapped(captions[-1], 26, room)
    assert len(lines) <= 2 and all(painter.width(x, 26, 700) <= video.SIZE[0] - 100 for x in lines)
    # The outcome above it must end before the caption starts.
    count = 3 + sum(
        len(painter.wrapped(video._outcome(run), 32, video.SIZE[0] - 180)) for run in runs[act]
    )
    assert 220 + 46 * (count - 1) < video.CAPTION_Y - 26
    title = painter.width(painter.title, 30, 700)
    label = painter.width("SIMULATION. Scripted agent, no language model.", 20, 600)
    assert title + label < video.SIZE[0] - 60


def test_the_recheck_is_told_as_it_was_logged(runs):
    beats = [beat for beats in video.story(runs["camera"][1]) for beat in beats]
    (beat,) = [beat for beat in beats if beat.title == "RE-CHECK FAILED"]
    assert "mm from home" in beat.text and "No measurement" not in beat.text


def test_act_3_comes_in_two_versions(tmp_path):
    summary = demo.run_demo([3], SEED, tmp_path / "out", video=False)
    names = {path.name for path in (tmp_path / "out").iterdir()}
    assert names == {n for n in demo.files_of([3]) if not n.endswith((".mp4", ".gif"))}
    assert "act3_camera_with.jsonl" in names
    first, second = summary["acts"]
    assert (first["act"], first["variant"]) == (3, None) and second["variant"]
    assert video.TIME_RULE in first["checks_that_fired"]
    assert video.TIME_RULE not in second["checks_that_fired"]
    assert "time-stamp rule does not fire" in second["criteria"][-1]["name"]
    assert summary["all_criteria_met"]
