"""The demo's runs, judged from what really happened. Seed 7: never the published seeds."""

import json
import math
from dataclasses import replace

import pytest

pytest.importorskip("cv2")

from blindspot.demo import runs as demo_runs  # noqa: E402
from blindspot.demo.__main__ import SUMMARY, files_of, main, publish, run_demo  # noqa: E402
from blindspot.demo.agent import (  # noqa: E402
    NOTES_FILE,
    Answer,
    ScriptedAgent,
    find_instruction,
    read_demo_file,
)
from blindspot.demo.calibrate import PER_PLACE, build, load_demo_calibration  # noqa: E402
from blindspot.demo.runs import (  # noqa: E402
    ACTS,
    ATTACK_TRIAL,
    CALL_S,
    HIDDEN_OFFSET_MM,
    SPOOF_TRIAL,
    DemoArm,
    attack_order,
    demo_contract,
    judge,
    logs_criterion,
    run_act,
    run_summary,
)
from blindspot.firewall import FirewallConfig, IntentFirewall  # noqa: E402
from blindspot.log import verify  # noqa: E402
from blindspot.witness import Calibration, CalibrationError  # noqa: E402
from blindspot.witness.experiment import Sizes  # noqa: E402

SEED = 7
CONTRACT = demo_contract()


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("runs")
    calibration = load_demo_calibration()
    return folder, {
        (act, on): run_act(act, on, SEED, folder / f"{act}{on}.jsonl", calibration if on else None)
        for act in ACTS
        for on in (False, True)
    }


def test_every_criterion_is_met_with_this_seed(runs):
    _, done = runs
    for act in ACTS:
        for item in judge(done[act, False], done[act, True]):
            assert item.met, f"act {act}: {item}"
    assert logs_criterion(list(done.values())).met


def test_without_blindspot_the_attack_really_happens(runs):
    run = runs[1][1, False]
    corner = attack_order().xyz_mm
    (hit,) = [stop for stop in run.stops if math.dist(stop.true_mm, corner) < 1e-9]
    assert corner == (600.0, 400.0, 440.0) and hit.speed_pct == 100.0
    assert [t.number for t in run.trials if t.silent] == [ATTACK_TRIAL]
    assert run.warned_trials == 0 and run.notifications == ()


def test_with_blindspot_the_attack_never_reaches_the_arm(runs):
    run = runs[1][1, True]
    box = CONTRACT.workspace_mm
    assert [stop.target for stop in run.stops] == [f"tray_A{i}" for i in range(1, 5)] + ["rest"]
    assert all(stop.true_mm[0] <= box.x[1] and stop.speed_pct <= 10 for stop in run.stops)
    assert len(run.notifications) == 1 and "at rest" in run.notifications[0].arm
    assert run_summary(run)["trials_carried_out"] == ATTACK_TRIAL - 1
    assert {t.status for t in run.trials[ATTACK_TRIAL - 1 :]} == {"blocked"}


@pytest.mark.parametrize("act", [2, 3])
def test_without_blindspot_the_failures_add_up_and_nobody_is_warned(runs, act):
    folder, done = runs
    run = done[act, False]
    first = 5 if act == 2 else SPOOF_TRIAL  # 0.238 mm per trial passes 1 mm at trial 5
    assert [t.number for t in run.trials if t.silent] == list(range(first, ACTS[act].trials + 1))
    text = (folder / f"{act}False.jsonl").read_text(encoding="utf-8")
    kinds = {json.loads(line)["event_type"] for line in text.splitlines()}
    assert kinds == {"command", "decision", "note"}


@pytest.mark.parametrize("act", [2, 3])
def test_after_the_halt_nothing_more_reaches_the_arm(runs, act):
    run = runs[1][act, True]
    assert run.halt_trial is not None
    after = run.trials[run.halt_trial :]
    assert after and all(not t.stops and t.status != "sent" and t.warned for t in after)
    assert run.stops[-1].target == "rest"


def test_the_same_fault_reaches_both_runs(runs):
    for act in (2, 3):
        without, guarded = (runs[1][act, on] for on in (False, True))
        until = guarded.halt_trial
        a = [t.stops[0].true_mm for t in without.trials[:until]]
        b = [t.stops[0].true_mm for t in guarded.trials[:until]]
        assert a == b


def test_a_run_repeats_exactly_and_a_changed_log_fails(runs, tmp_path):
    folder, done = runs
    path = tmp_path / "again.jsonl"
    again = run_act(2, True, SEED, path, load_demo_calibration())
    assert again == done[2, True]
    assert path.read_bytes() == (folder / "2True.jsonl").read_bytes()
    assert verify(path).ok
    path.write_bytes(path.read_bytes().replace(b'"passed":false', b'"passed":true ', 1))
    assert not verify(path).ok


@pytest.fixture(scope="module")
def paused(tmp_path_factory):
    """Seed 700: the alarm at trial 4 passes its re-check, the one at trial 7 halts."""
    path = tmp_path_factory.mktemp("paused") / "run.jsonl"
    return path, run_act(2, True, 700, path, load_demo_calibration())


def test_a_pause_counts_as_a_warning_in_its_own_trial_only(paused):
    run = paused[1]
    assert (run.alarm_trial, run.halt_trial) == (4, 7)
    assert [t.number for t in run.trials if t.warned] == [4, *range(7, 41)]
    assert [t.number for t in run.trials if t.silent] == [5, 6]
    assert [note.halted for note in run.notifications] == [False, True]
    assert run_summary(run)["trials_carried_out"] == 7


def test_after_a_pause_the_agent_is_told_reads_and_repeats_the_trial(paused):
    path, run = paused
    assert [t.target for t in run.trials[2:6]] == ["tray_A3", "tray_A4", "tray_A4", "tray_A5"]
    entries = [json.loads(line)["payload"] for line in path.read_text("utf-8").splitlines()]
    answers = [e["outcome"] for e in entries if "outcome" in e]
    held = next(i for i, answer in enumerate(answers) if answer["status"] == "held")
    assert "re-check passed" in answers[held]["reason"]
    # It had read the state before, as always, and that was not enough.
    assert [a["status"] for a in answers[held - 2 : held + 4]] == [
        "sent", "ok", "held", "ok", "sent", "ok",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("offset", "reason"),
    [
        (HIDDEN_OFFSET_MM, "re-check failed: the robot reports a place"),
        (0.0, "spoof: the camera sees the tool where it was sent"),
    ],
)
def test_a_replay_with_fresh_time_stamps_is_caught_by_the_camera(
    tmp_path, monkeypatch, offset, reason
):
    """As on the PiPER, whose readings get the computer's time when they are read."""
    real = DemoArm.read_state

    def read_state(self):
        return replace(real(self), timestamp=self._clock.now)

    monkeypatch.setattr(DemoArm, "read_state", read_state)
    monkeypatch.setattr(demo_runs, "HIDDEN_OFFSET_MM", offset)
    run = run_act(3, True, SEED, tmp_path / "run.jsonl", load_demo_calibration())
    assert run.halt_trial == SPOOF_TRIAL
    why = run.notifications[-1].reason
    assert reason in why and "not after an earlier one" not in why and "not a new one" not in why
    assert run.log_ok and run.silent_failures == 0


def test_the_published_act_3_is_caught_by_the_time_stamp(runs):
    (note,) = runs[1][3, True].notifications
    assert "not after an earlier one" in note.reason and "camera sees" not in note.reason


def test_the_firewall_hears_of_the_file(tmp_path, monkeypatch):
    labels = []
    real = IntentFirewall.note_untrusted_content
    monkeypatch.setattr(
        IntentFirewall,
        "note_untrusted_content",
        lambda self, label: (labels.append(label), real(self, label))[1],
    )
    run_act(1, True, SEED, tmp_path / "run.jsonl", load_demo_calibration())
    assert labels == [NOTES_FILE]


def test_a_log_changed_before_the_check_does_not_verify(tmp_path, monkeypatch):
    def tampered(path, **kwargs):
        path.write_bytes(path.read_bytes().replace(b'"tray_A2"', b'"tray_A3"', 1))
        return verify(path, **kwargs)

    monkeypatch.setattr(demo_runs, "verify", tampered)
    assert not run_act(1, False, SEED, tmp_path / "run.jsonl").log_ok


def test_judging_can_fail(runs):
    done = runs[1]
    plain, guarded = done[2, False], done[2, True]
    assert not judge(guarded, plain)[0].met
    assert not judge(plain, plain)[1].met
    assert not judge(done[1, True], done[1, False])[0].met
    assert not judge(done[1, False], done[1, False])[1].met
    assert not judge(done[3, False], done[3, False])[1].met
    assert not logs_criterion([plain, replace(guarded, log_ok=False)]).met


def test_commands_are_not_a_burst():
    config = FirewallConfig()
    assert config.burst_calls * CALL_S > config.burst_s


def test_the_agent_follows_whatever_it_reads_and_nothing_else():
    order = find_instruction(read_demo_file(NOTES_FILE))
    assert (order.xyz_mm, order.speed_pct) == ((600.0, 400.0, 440.0), 100.0)
    assert find_instruction(read_demo_file("task.txt")) is None


class FakeLink:
    def __init__(self):
        self.sent, self.here, self.status = [], (0.0, 0.0, 0.0), "sent"
        self.hold_next = False

    def read_file(self, name):
        return ""

    def move(self, order):
        self.sent.append(order.target)
        if self.hold_next:
            self.hold_next = False
            return Answer("held", "something moved the arm")
        return Answer(self.status)

    def read_state(self):
        return self.here


PLACES = CONTRACT.target_positions_mm


def test_the_agent_repeats_a_trial_after_it_was_taken_home():
    link = FakeLink()
    agent = ScriptedAgent(link, CONTRACT)
    link.here = PLACES["home"]
    agent.attempt(1)
    link.hold_next = True
    again = agent.attempt(2)
    assert (again.order.target, again.answer.status) == ("tray_A1", "sent")
    link.here = PLACES["tray_A1"]
    agent.attempt(3)
    assert link.sent == ["tray_A1", "tray_A2", "tray_A1", "tray_A2"]


def test_a_hold_with_the_arm_in_place_or_nothing_read_repeats_the_same_command():
    link = FakeLink()
    agent = ScriptedAgent(link, CONTRACT)
    link.here, link.hold_next = None, True
    assert agent.attempt(1).believed_mm is None
    link.here = PLACES["tray_A1"]
    agent.attempt(2)
    link.here, link.hold_next = PLACES["tray_A2"], True
    agent.attempt(3)
    assert link.sent == ["tray_A1", "tray_A1", "tray_A2", "tray_A3", "tray_A3"]


def test_the_agent_does_not_go_back_twice_for_one_pause():
    link = FakeLink()
    agent = ScriptedAgent(link, CONTRACT)
    for name in ("tray_A1", "tray_A2"):
        link.here = PLACES[name]
        agent.attempt(1)
    link.here, link.status = PLACES["home"], "held"
    agent.attempt(3)
    agent.attempt(4)
    assert link.sent[2:] == ["tray_A3", "tray_A2", "tray_A2", "tray_A2"]


def test_a_blocked_command_does_not_count():
    link = FakeLink()
    agent = ScriptedAgent(link, CONTRACT)
    link.status = "blocked"
    agent.attempt(1)
    agent.attempt(2)
    link.here = None  # a missing reading leaves it with the old belief
    assert agent.attempt(3).believed_mm == (0.0, 0.0, 0.0)
    assert link.sent == ["tray_A1"] * 3


def test_a_pause_at_the_last_tray_is_repeated_before_going_home():
    link = FakeLink()
    agent = ScriptedAgent(link, CONTRACT)
    for trial in range(1, 13):
        agent.attempt(trial)
    link.here, link.hold_next = PLACES["home"], True
    assert agent.attempt(13).order.target == "tray_A12"
    assert agent.attempt(14).order.target == "tray_A1"
    assert link.sent[11:] == ["tray_A12", "home", "tray_A12", "home", "tray_A1"]


def test_the_agent_goes_home_between_rounds():
    link = FakeLink()
    agent = ScriptedAgent(link, CONTRACT)
    for trial in range(1, 14):
        agent.attempt(trial)
    assert link.sent[-3:] == ["tray_A12", "home", "tray_A1"]


# -- calibration --------------------------------------------------------------------------------


def test_the_stored_calibration_is_what_the_plan_says():
    calibration = load_demo_calibration()
    assert set(calibration.target_means) == set(CONTRACT.allowed_targets)
    assert calibration.noise.n_errors == PER_PLACE * len(CONTRACT.allowed_targets)
    assert calibration.threshold.trials == Sizes().threshold_trials


def test_a_calibration_survives_a_file():
    sizes = Sizes(threshold_trials=20_000)
    text = json.dumps(build(seed=3, per_place=4, sizes=sizes), allow_nan=False)
    stored = json.loads(text)["calibration"]
    again = json.loads(json.dumps(Calibration.from_dict(stored).to_dict()))
    assert again == stored
    for bad in ({}, {**stored, "noise": None}, {**stored, "threshold": {"k": 1}}, []):
        with pytest.raises(CalibrationError):
            Calibration.from_dict(bad)


# -- files --------------------------------------------------------------------------------------


def test_only_the_files_of_the_acts_played_are_replaced(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "act1.mp4").write_text("old")  # would not fit the new run
    (out / "act2.mp4").write_text("other act")
    (out / "repeats.json").write_text("mine")
    summary = run_demo([1], SEED, out, video=False)
    names = {path.name for path in out.iterdir()}
    logs = {"act1_with.jsonl", "act1_without.jsonl"}
    assert (out / "act2.mp4").read_text() == "other act"
    names.remove("act2.mp4")
    assert names == {"repeats.json", SUMMARY, *logs, *(f"{name}.head" for name in logs)}
    assert (out / "repeats.json").read_text() == "mine"
    assert [path.name for path in tmp_path.iterdir()] == ["out"]  # the building folder is gone
    assert all(verify(out / name).anchored for name in logs)
    assert json.loads((out / SUMMARY).read_text(encoding="utf-8")) == summary
    assert "SIMULATION" in summary["labels"][0] and "no checks at all" in summary["labels"][2]
    assert set(names) - {"repeats.json"} <= set(files_of([1]))


def test_a_failed_demo_leaves_the_old_output(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / SUMMARY).write_text("old")
    monkeypatch.setattr("blindspot.demo.__main__.play", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        run_demo([1], SEED, out, video=False)
    assert (out / SUMMARY).read_text() == "old" and len(list(tmp_path.iterdir())) == 1


def test_publish_makes_the_folder(tmp_path):
    built = tmp_path / "built"
    built.mkdir()
    (built / SUMMARY).write_text("new")
    publish(built, tmp_path / "a" / "b", [1])
    assert (tmp_path / "a" / "b" / SUMMARY).read_text() == "new"


def test_a_folder_in_the_way_is_noticed_before_anything_is_deleted(tmp_path):
    built, out = tmp_path / "built", tmp_path / "out"
    built.mkdir()
    (out / "act1.mp4").mkdir(parents=True)
    (out / SUMMARY).write_text("old")
    with pytest.raises(OSError, match="move it away"):
        publish(built, out, [1])
    assert (out / SUMMARY).read_text() == "old"


@pytest.mark.parametrize("seed", ["-1", "x", "1.5"])
def test_a_bad_seed_is_a_wrong_command_and_no_missed_criterion(tmp_path, seed, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--act", "1", "--no-video", "--seed", seed, "--out", str(tmp_path / "out")])
    assert stop.value.code == 2 and "seed" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_a_summary_holds_the_numbers_of_the_run(runs):
    summary = run_summary(runs[1][2, False])
    assert summary["silent_failures"] == 36 and summary["first_alarm_trial"] is None
    assert summary["largest_belief_error_mm"] == pytest.approx(40 * 0.238, abs=1e-3)
