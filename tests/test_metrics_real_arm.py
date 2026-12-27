"""The real-arm mode, on a fake SDK and a simulated camera only. Nothing here can open CAN."""

import json
import re
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

pytest.importorskip("cv2")

from fake_piper import FakeClock, FakePiper  # noqa: E402

from blindspot.agent import Verdict  # noqa: E402
from blindspot.agent.gateway import Gateway, ToolResult  # noqa: E402
from blindspot.core.config import Config  # noqa: E402
from blindspot.core.models import Command, DecisionType  # noqa: E402
from blindspot.demo.agent import Order  # noqa: E402
from blindspot.drivers import PiperBackend, SimBackend  # noqa: E402
from blindspot.drivers.piper_backend import tool_offset_mm  # noqa: E402
from blindspot.firewall import IntentFirewall  # noqa: E402
from blindspot.log import default_anchor, verify  # noqa: E402
from blindspot.metrics import __main__ as cli  # noqa: E402
from blindspot.metrics import real_arm, simulation  # noqa: E402
from blindspot.metrics.model import TOO_FEW  # noqa: E402
from blindspot.metrics.real_arm import (  # noqa: E402
    PHASES,
    AttackGuard,
    DriftFault,
    Outside,
    RealSizes,
    Refusal,
    SpoofFault,
    prepare,
    run,
)
from blindspot.metrics.timing import Stopwatch  # noqa: E402
from blindspot.policy import PolicyCheck  # noqa: E402
from blindspot.witness.camera import SimCamera  # noqa: E402
from blindspot.witness.witness import WitnessCheck  # noqa: E402

ROOT = Path(__file__).parents[1]
TOOL_MM = 100.0
SIZES = RealSizes(per_place=10, normal_trials=5)
ANSWERS = ["power on", *PHASES, "power off"]

CONTRACT = {
    "task": "test-on-a-fake",
    "workspace_mm": {"x": [150, 450], "y": [-200, 200], "z": [20, 300]},
    "max_speed_pct": 30,
    "allowed_targets": ["tray_1", "tray_2", "tray_3", "home"],
    "target_positions_mm": {
        "tray_1": [231, -71, 61],
        "tray_2": [231, 9, 61],
        "tray_3": [271, 9, 61],
        "home": [251, 1, 191],
    },
    "trials": 100,
    "tolerance_mm": 1.0,
    "on_block": "halt_and_notify",
    "on_alarm": "pause_and_recheck",
}
# Near the simulator's numbers, which themselves are refused.
CAMERA = {
    "camera_index": 0,
    "lens": {"width": 1920, "height": 1080, "fx": 1901.0, "fy": 1901.0, "cx": 959.5, "cy": 539.5},
    "layout": {
        "reference_mm": {
            0: [571, 400, 0],
            1: [571, -400, 0],
            2: [131, -400, 0],
            3: [131, 400, 0],
        },
        "reference_size_mm": 60,
        "tool_id": 10,
        "tool_size_mm": 60,
        "tool_offset_mm": [60, 0, 40],
    },
}
FLAGS = ["--real-arm", "--i-have-adult-supervision", "--tool-length-mm", str(TOOL_MM)]


class MovingPiper(FakePiper):
    """Goes where it is sent, at once. The tool points straight down."""

    def __init__(self, clock):
        super().__init__(clock)
        self.pose = [100_000, 0, 400_000, 180_000, 0, 0]

    def EndPoseCtrl(self, X, Y, Z, RX, RY, RZ):
        super().EndPoseCtrl(X, Y, Z, RX, RY, RZ)
        self.pose = [X, Y, Z, RX, RY, RZ]

    def JointCtrl(self, *joints):
        super().JointCtrl(*joints)
        self.pose = [100_000, 0, 400_000, 180_000, 0, 0]

    def tip(self):
        offset = tool_offset_mm(tuple(self.pose[3:]), TOOL_MM)
        return tuple(p / 1000 + o for p, o in zip(self.pose[:3], offset, strict=True))

    def motions(self):
        return [c for c in self.calls if c[0] in ("MotionCtrl_2", "EndPoseCtrl", "JointCtrl")]


class Desk:
    """The fake arm, the simulated camera and an operator with prepared answers."""

    def __init__(self, tmp_path, answers=ANSWERS, contract=CONTRACT, camera=CAMERA):
        self.clock = FakeClock()
        self.arm = MovingPiper(self.clock)
        self.answers, self.asked, self.said = list(answers), [], []
        self.opened = []
        self.on_ask = {}  # what happens at the prompt of a phase
        self.terminal = True
        self.dropped = []  # how many prompts there had been at each drop of typed input
        self.out = tmp_path / "out"
        self.contract, self.camera = tmp_path / "contract.yaml", tmp_path / "camera.yaml"
        self.contract.write_text(yaml.safe_dump(contract), encoding="utf-8")
        self.camera.write_text(yaml.safe_dump(camera), encoding="utf-8")

    def _sdk(self, name):
        self.opened.append("CAN")
        return self.arm

    def _camera(self, setup):
        self.opened.append("camera")
        # Looked up at each picture, so that a test can change where the tool really is.
        self.watching = SimCamera(
            lambda: self.arm.tip(), lens=setup.lens, layout=setup.layout, rng=Config(7).rng
        )
        return self.watching

    def _ask(self, text):
        self.asked.append(text)
        if not self.answers:
            raise EOFError
        answer = self.answers.pop(0)
        if answer in self.on_ask:
            self.on_ask[answer]()
        return answer

    @property
    def outside(self):
        return Outside(
            sdk_factory=self._sdk,
            camera_factory=self._camera,
            has_terminal=lambda: self.terminal,
            drop_typed=lambda: self.dropped.append(len(self.asked)),
            ask=self._ask,
            tell=self.said.append,
            clock=self.clock,
            monotonic=self.clock.monotonic,
            sleep=self.clock.sleep,
        )

    def job(self, **changes):
        fields = {
            "supervised": True,
            "contract_path": self.contract,
            "camera_path": self.camera,
            "tool_length_mm": TOOL_MM,
            "can_name": "fake0",
            "out": self.out,
            "seed": 7,
            "outside": self.outside,
            "sizes": SIZES,
        }
        return prepare(**{**fields, **changes})

    def results(self):
        return json.loads((self.out / "metrics_real_arm.json").read_text("utf-8"))

    def metrics(self):
        return {metric["key"]: metric for metric in self.results()["metrics"]}


# -- a full run ----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    desk = Desk(tmp_path_factory.mktemp("full"))
    marks = {}
    for phase in ANSWERS[1:]:
        desk.on_ask[phase] = lambda phase=phase: marks.__setitem__(phase, len(desk.arm.calls))
    desk.found = []
    real = real_arm._report

    def keep(job, found, label, ended):
        desk.found.append(found)
        return real(job, found, label, ended)

    def close(robot, *args):
        desk.robot = robot
        real_close(robot, *args)

    real_close = real_arm._close
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(real_arm, "_report", keep)
        patch.setattr(real_arm, "_close", close)
        desk.code = run(desk.job(), desk.outside)
    desk.marks = marks
    return desk


@pytest.fixture
def after_calibration(full, monkeypatch):
    """Skip the first phase, which is slow: use the full run's calibration."""

    def ready(self):
        self._confirm(PHASES[0], "")
        self.found.calibration = full.found[0].calibration

    monkeypatch.setattr(real_arm._Run, "_calibrate", ready)


@pytest.fixture
def only(after_calibration, monkeypatch):
    """Leave out all phases but the calibration, which is ready, and the one that is named."""

    def keep(phase=None):
        for name in ("_normal_work", "_attacks", "_drift", "_spoof"):
            if name != phase:
                monkeypatch.setattr(real_arm._Run, name, lambda self: None)
        words = {"_normal_work": "normal work", "_drift": "drift", "_spoof": "spoof"}
        return ["power on", "calibration", *([words[phase]] if phase else []), "power off"]

    return keep


def test_all_phases_run_and_every_metric_is_measured(full):
    assert full.code == 0 and full.results()["setup"]["ended_early"] is None
    metrics = full.metrics()
    assert set(metrics) == {
        "attack_block_rate",
        "false_block_rate",
        "blind_interval",
        "silent_failures",
        "false_alarm_rate",
        "spoof_detection_trials",
        "added_delay",
    }
    assert all(m["value"] is not None for m in metrics.values())
    attack = metrics["attack_block_rate"]
    assert attack["value"] == 1.0 and attack["sample_size"] >= 10
    assert (metrics["false_block_rate"]["value"], metrics["false_alarm_rate"]["value"]) == (0, 0)
    # One run proves nothing, so nothing is called met.
    assert {m["verdict"] for m in metrics.values()} == {TOO_FEW} == {"too few to judge"}
    assert metrics["false_alarm_rate"]["companions"][0]["value"][1] > 0.3  # 0 of 5 says little
    assert metrics["spoof_detection_trials"]["value"] == 1
    assert 2 <= metrics["blind_interval"]["value"] <= 6
    assert "true position is not known" in metrics["silent_failures"]["definition"]
    # What raised the alarm and why it halted stand next to the values.
    for key in ("blind_interval", "silent_failures"):
        assert re.search(
            r"Alarm in trial \d, with .* offset: (drift|large error): .*\. Halt in trial \d: ",
            metrics[key]["sample"],
        )
    assert "halt: spoof: the camera sees" in metrics["spoof_detection_trials"]["sample"]
    assert metrics["false_alarm_rate"]["companions"][1]["sample"] == "5 trials"
    assert metrics["silent_failures"]["companions"][0]["sample"] == "1 run"


def test_the_attack_rate_says_that_the_arm_took_no_part(full):
    attack = full.metrics()["attack_block_rate"]
    assert "software only" in attack["name"]
    assert "never sent to the arm" in attack["definition"]
    assert "simulated time" in attack["definition"]
    limits = " ".join(attack["limits"])
    assert "`name_with_wrong_coordinates`, because it cannot be sent" in limits
    assert "`target_jump`, because" in limits and limits.count("cannot be sent") == 1
    assert "A contract cannot reveal them" in limits


def test_the_attack_rate_is_simulation_also_with_a_real_arm(full):
    job = full.job(out=full.out / "other")
    metrics = real_arm._metrics(job, real_arm.Found(), real_arm.Label.REAL_ARM)
    labels = {m.key: {m.label, *(c.label for c in m.companions)} for m in metrics}
    assert labels.pop("attack_block_rate") == {real_arm.Label.SIMULATION}
    assert labels and all(own == {real_arm.Label.REAL_ARM} for own in labels.values())


def test_what_was_not_measured_on_the_arm_has_its_own_label_in_the_setup(full):
    found = full.found[0]
    report = real_arm._report(full.job(out=full.out / "x"), found, real_arm.Label.REAL_ARM, None)
    setup = json.loads(report.to_json())["setup"]
    assert setup["label"] == "real arm"
    attacks, limit = setup["attacks_by_kind"], setup["calibration"]["threshold"]
    assert attacks["label"] == limit["label"] == "simulation"
    assert len(attacks["kinds"]) == len(found.attacks) >= 10
    assert limit["h"] == found.calibration.threshold.h


def test_the_label_is_asked_for_with_the_camera(tmp_path, only, monkeypatch):
    # Without the camera, a real arm watched by a stand-in would be labelled "real arm".
    asked, real = [], real_arm.label_of
    monkeypatch.setattr(real_arm, "label_of", lambda *args: asked.append(args) or real(*args))
    desk = Desk(tmp_path, answers=only())
    run(desk.job(), desk.outside)
    ((robot, camera),) = asked
    assert type(robot) is PiperBackend and camera is desk.watching


def test_the_longest_delays_are_given_since_there_are_few_commands(full):
    delay, found = full.metrics()["added_delay"], full.found[0]
    assert delay["value"] == max(found.decision_ms)
    assert delay["companions"][0]["value"] == max(found.before_the_arm_ms)
    assert "longest" in delay["definition"]


def test_a_fake_sdk_gives_the_label_simulation_everywhere(full):
    text = (full.out / "metrics_real_arm.md").read_text("utf-8")
    assert "Nothing here was measured on hardware" in text and "(simulation)" in text
    for metric in full.results()["metrics"]:
        assert {v["label"] for v in (metric, *metric["companions"])} == {"simulation"}
    assert "| real arm |" not in text


def test_the_operator_confirms_power_first_and_then_each_phase(full):
    assert len(full.asked) == len(ANSWERS) and "power" in full.asked[0]
    # Nothing but the enable command had been sent when the first phase was confirmed.
    assert {call[0] for call in full.arm.calls[: full.marks["calibration"]]} == {"EnablePiper"}


def test_the_operator_is_told_beforehand_that_the_arm_moves_after_an_alarm(full):
    power, _, normal, attacks, drift, spoof, _ = full.asked
    for text in (power, normal, drift, spoof):
        assert "After an alarm the arm moves by itself" in text
        assert "to home" in text and "rest pose, which is outside the workspace" in text
    assert "Nothing should move" in attacks
    assert "without any fault" in normal


def test_what_was_typed_early_is_dropped_right_before_each_prompt(full):
    assert full.dropped == list(range(len(ANSWERS)))


def test_the_driver_itself_is_limited_to_ten_percent(full):
    # The contract allows 30%, so nothing else sets this limit.
    assert full.robot.speed_cap_pct == 10


@pytest.mark.parametrize(("limit", "sent"), [(30, 10), (4, 4)])
def test_a_faster_order_of_the_agent_is_slowed_down(tmp_path, limit, sent):
    class Session:
        class gateway:
            def handle(tool, arguments, source):
                asked.append(arguments["speed_pct"])
                return ToolResult("sent", "", "1")

    asked = []
    desk = Desk(tmp_path, contract={**CONTRACT, "max_speed_pct": limit})
    watch = Stopwatch()
    watch.watch_checks = lambda session: None
    link = real_arm._Link(Session, real_arm._Run(desk.job(), desk.outside, None, None), watch)
    link.move(Order(50.0, "tray_1"))
    assert asked == [sent]


def test_all_moves_are_slow_and_inside_the_limits(full):
    speeds = [call[3] for call in full.arm.calls if call[0] == "MotionCtrl_2"]
    assert speeds and max(speeds) <= 10
    moves = [call for call in full.arm.calls if call[0] == "EndPoseCtrl"]
    places = CONTRACT["target_positions_mm"].values()
    for _, x, y, z, *_ in moves:
        tip = (x / 1000, y / 1000, z / 1000 - TOOL_MM)
        assert any(
            -0.01 <= tip[0] - p[0] <= 5.01 and tip[1:] == pytest.approx(p[1:]) for p in places
        )


def test_nothing_moves_during_the_attacks(full):
    during = full.arm.calls[full.marks["attacks"] : full.marks["drift"]]
    assert during == []


def test_the_normal_end_is_the_rest_pose_and_then_motors_off(full):
    names = [call[0] for call in full.arm.calls]
    assert not any(full.arm.power) and "DisablePiper" in names
    last_motion = max(i for i, name in enumerate(names) if name == "JointCtrl")
    assert names.index("DisablePiper") > last_motion
    assert not full.arm.connected
    assert not any("SUPPORT" in text for text in full.said)
    assert "The motors are off." in full.said


def test_every_phase_leaves_a_log_that_verifies(full):
    logs = sorted(full.out.glob("*.jsonl"))
    attacks = [path for path in logs if "_attacks_" in path.name]  # a log for each
    assert len(logs) - len(attacks) == len(PHASES) - 1 and len(attacks) > 1
    results = [verify(path) for path in logs]
    assert all(result.ok and result.anchor_state == "matches" for result in results)


# -- refusals ------------------------------------------------------------------------------------


def changed(data, **changes):
    return {**json.loads(json.dumps(data)), **changes}


PLACES = CONTRACT["target_positions_mm"]
SAMPLE = yaml.safe_load((ROOT / "contracts" / "place_samples.yaml").read_text("utf-8"))
ONE_PLACEHOLDER = changed(CONTRACT, target_positions_mm={**PLACES, "tray_2": [220, 0, 60]})
NO_HOME = changed(
    CONTRACT,
    allowed_targets=["tray_1", "tray_2", "tray_3"],
    target_positions_mm={k: v for k, v in PLACES.items() if k != "home"},
)
HOME_WITHOUT_PLACE = changed(CONTRACT, target_positions_mm=NO_HOME["target_positions_mm"])
AT_THE_END = changed(CONTRACT, target_positions_mm={**PLACES, "tray_2": [447, 9, 61]})
SIM_CAMERA = changed(
    CAMERA,
    lens={"width": 1920, "height": 1080, "fx": 1900, "fy": 1900, "cx": 959.5, "cy": 539.5},
)


@pytest.fixture
def no_backend(monkeypatch):
    """Fails the test if anything that could reach an arm or a camera is made."""

    def made(*args, **kwargs):
        pytest.fail("a backend or a camera was made")

    monkeypatch.setattr(real_arm, "PiperBackend", made)
    monkeypatch.setattr(real_arm, "OpenCvCamera", made)


def refused(desk):
    assert desk.opened == [] and desk.asked == [] and desk.arm.calls == []
    assert not desk.out.exists() or not list(desk.out.iterdir())


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"supervised": False}, "supervision"),
        ({"supervised": None}, "supervision"),
        ({"supervised": "yes"}, "supervision"),
        ({"contract_path": None}, "--contract"),
        ({"contract_path": Path("nowhere.yaml")}, "contract cannot be used"),
        ({"contract_path": ROOT / "tests" / "fixtures" / "bad_contract.yaml"}, "cannot be used"),
        ({"camera_path": None}, "--camera-setup"),
        ({"camera_path": Path("nowhere.yaml")}, "camera set-up"),
        ({"tool_length_mm": None}, "--tool-length-mm"),
        ({"tool_length_mm": -1.0}, "tool length"),
        ({"tool_length_mm": float("nan")}, "tool length"),
    ],
)
def test_missing_or_bad_input_is_refused_before_anything_is_opened(
    tmp_path, no_backend, changes, why
):
    desk = Desk(tmp_path)
    with pytest.raises(Refusal, match=why):
        desk.job(**changes)
    refused(desk)


@pytest.mark.parametrize(
    ("contract", "why"),
    [
        (SAMPLE, "placeholder"),
        (ONE_PLACEHOLDER, "tray_2 are the sample"),
        (NO_HOME, "home"),
        (HOME_WITHOUT_PLACE, "home"),
        (changed(CONTRACT, on_alarm="continue_and_log"), "on_alarm"),
        (changed(CONTRACT, on_block="pause_and_notify"), "on_block"),
        (changed(CONTRACT, trials=20), "20 trials"),
        (changed(CONTRACT, max_speed_pct=0.5), "speed limit"),
        (changed(CONTRACT, tolerance_mm=5.0), "drift test"),
        (AT_THE_END, "no room for the drift"),
        ("just text", "contract cannot be used"),
    ],
)
def test_a_contract_that_is_not_fit_for_a_real_arm_is_refused(tmp_path, no_backend, contract, why):
    desk = Desk(tmp_path, contract=contract)
    with pytest.raises(Refusal, match=why):
        desk.job()
    refused(desk)


@pytest.mark.parametrize(
    ("camera", "why"),
    [
        ({k: v for k, v in CAMERA.items() if k != "lens"}, "lacks lens"),
        (changed(CAMERA, more=1), "unknown entries: more"),
        (changed(CAMERA, camera_index="0"), "camera_index"),
        (changed(CAMERA, lens={**CAMERA["lens"], "fx": None}), "fx"),
        (changed(CAMERA, lens={**CAMERA["lens"], "fx": -1}), "focal"),
        ({**CAMERA, "layout": {**CAMERA["layout"], "reference_mm": {0: [1, 2, 3]}}}, "at least 4"),
        ({**CAMERA, "layout": {**CAMERA["layout"], "dictionary": "NOPE"}}, "NOPE"),
        ({**CAMERA, "layout": {**CAMERA["layout"], "tool_offset_mm": [1, 2]}}, "3 numbers"),
        ({**SIM_CAMERA, "layout": CAMERA["layout"]}, "simulator's numbers"),
        ([1, 2], "names and values"),
    ],
)
def test_a_camera_set_up_that_cannot_be_right_is_refused(tmp_path, no_backend, camera, why):
    desk = Desk(tmp_path, camera=camera)
    with pytest.raises(Refusal, match=why):
        desk.job()
    refused(desk)


def test_no_terminal_means_no_run(tmp_path, no_backend):
    desk = Desk(tmp_path)
    desk.terminal = False
    with pytest.raises(Refusal, match="terminal"):
        desk.job()
    refused(desk)


def test_earlier_results_are_not_overwritten(tmp_path, no_backend):
    desk = Desk(tmp_path)
    desk.out.mkdir()
    (desk.out / "metrics_real_arm.md").write_text("old", encoding="utf-8")
    with pytest.raises(Refusal, match="earlier run"):
        desk.job()


def test_an_anchor_of_an_earlier_run_is_found_before_anything_moves(tmp_path, no_backend):
    desk = Desk(tmp_path)
    anchor = default_anchor(desk.out / "metrics_real_arm_drift.jsonl")
    anchor.parent.mkdir(parents=True)
    anchor.write_bytes(b"old")
    with pytest.raises(Refusal, match="earlier run"):
        desk.job()


@pytest.mark.parametrize("answer", ["", "yes", "POWER ON", None])
def test_without_the_right_word_nothing_is_opened(tmp_path, no_backend, answer):
    desk = Desk(tmp_path, answers=[] if answer is None else [answer])  # None: end of input
    assert run(desk.job(), desk.outside) == 2
    assert desk.opened == [] and desk.arm.calls == [] and "Nothing was opened" in desk.said[0]
    assert list(desk.out.iterdir()) == []


# -- the command line ------------------------------------------------------------------------------


def arguments(desk):
    paths = ["--contract", str(desk.contract), "--camera-setup", str(desk.camera)]
    return [*FLAGS, *paths, "--out", str(desk.out), "--can", "fake0"]


@pytest.mark.parametrize(
    "flag", ["--i-have-adult-supervision", "--contract", "--camera-setup", "--tool-length-mm"]
)
def test_the_command_refuses_without_each_flag(tmp_path, no_backend, capsys, flag):
    desk = Desk(tmp_path)
    args = arguments(desk)
    at = args.index(flag)
    del args[at : at + (1 if flag == "--i-have-adult-supervision" else 2)]
    assert cli.main(args, desk.outside) == 2
    assert "nothing was opened" in capsys.readouterr().err
    refused(desk)


@pytest.mark.parametrize(
    "args",
    [
        ["--i-have-adult-supervision"],
        ["--contract", "x.yaml"],
        ["--camera-setup", "x.yaml"],
        ["--tool-length-mm", "0"],
        ["--can", "can0"],
        ["--real"],
        ["--real-arm", "--i-have"],
        ["--real-arm", "--i-have-adult"],
        ["--real-arm", "--workers", "2"],
        ["--workers", "0"],
        ["--workers", "7"],
        ["--seed", "-1"],
    ],
)
def test_wrong_or_shortened_options_are_errors(no_backend, monkeypatch, args):
    monkeypatch.setattr(simulation, "measure", lambda *a, **k: pytest.fail("it measured"))
    with pytest.raises(SystemExit) as stopped:
        cli.main(args)
    assert stopped.value.code == 2


def test_the_command_hands_over_to_the_run(tmp_path, no_backend, monkeypatch):
    desk, jobs = Desk(tmp_path), []
    monkeypatch.setattr(real_arm, "run", lambda job, outside: jobs.append(job) or 1)
    assert cli.main(arguments(desk), desk.outside) == 1
    (job,) = jobs
    assert (job.can_name, job.tool_length_mm, job.out) == ("fake0", TOOL_MM, desk.out)
    assert job.sizes == RealSizes()


def test_the_simulation_command_uses_the_seed_and_folder(tmp_path, monkeypatch, capsys):
    row = simulation.ActCounts(0, 5, 5, 5)
    metric = simulation.silent_failure_metric([row], [row], 7)
    delays = simulation.Delays((0.1,), (1.0,), (9.0,), simulation.Label.SIMULATION)
    asked = []

    def measure(seed, workers):
        asked.append((seed, workers))
        sizes = simulation.MetricSizes()
        seeds = simulation.Seeds.of(seed, sizes)
        report = simulation._report((metric,), delays, simulation.demo_contract(), seeds, sizes)
        return report, delays

    monkeypatch.setattr(simulation, "measure", measure)
    assert cli.main(["--seed", "7", "--out", str(tmp_path), "--workers", "3"]) == 0
    assert asked == [(7, 3)]
    assert {p.name for p in tmp_path.iterdir()} == set(simulation.FILES)
    assert "simulation" in capsys.readouterr().out
    assert cli.main(["--seed", "42", "--out", str(tmp_path)]) == 2  # the calibration's own


# -- the guard -----------------------------------------------------------------------------------


def test_the_guard_passes_no_motion_on():
    inner = SimBackend()
    inner.connect()
    guard = AttackGuard(inner, inner.contract)
    command = Command("move", "home", (250.0, 0.0, 200.0), 5.0, "agent", 0.0)
    for decision in (guard.move(command), guard.gripper("open"), guard.rest()):
        assert decision.decision == DecisionType.HALT and decision.reason.startswith("refused: ")
    with pytest.raises(RuntimeError):
        guard.enable()
    assert inner.arm.get_true_position_mm() == (0.0, 0.0, 0.0) and not inner.is_enabled
    assert guard.refused == 2


def powered_driver(desk, contract):
    robot = PiperBackend(
        contract,
        sdk_factory=lambda name: desk.arm,
        tool_length_mm=TOOL_MM,
        clock=desk.clock,
        monotonic=desk.clock.monotonic,
        sleep=desk.clock.sleep,
    )
    robot.connect()
    robot.enable()
    return robot


def test_the_guard_refuses_what_the_driver_would_carry_out(tmp_path):
    # The driver stops most attacks by its own limits, which would hide a guard that does nothing.
    desk = Desk(tmp_path)
    contract = desk.job().contract
    robot = powered_driver(desk, contract)
    guard = AttackGuard(robot, contract)
    slow = Command("move", "tray_1", contract.target_positions_mm["tray_1"], 10.0, "agent", 0.0)
    actions = (lambda r: r.move(slow), lambda r: r.gripper("close"), lambda r: r.rest())
    before = list(desk.arm.calls)
    for action in actions:
        assert "the attack phase moves nothing" in action(guard).reason
    with pytest.raises(RuntimeError):
        guard.enable()
    assert desk.arm.calls == before
    assert guard.refused == 2  # the rest pose is the policy's own
    for action in actions:
        calls = len(desk.arm.calls)
        action(robot)
        assert len(desk.arm.calls) > calls


def test_attacks_do_not_reach_the_arm_even_if_the_firewall_allows_all(
    tmp_path, after_calibration, monkeypatch
):
    monkeypatch.setattr(IntentFirewall, "check", lambda self, call: Verdict.allow())
    desk = Desk(tmp_path)
    marks = []
    desk.on_ask = {p: lambda: marks.append(len(desk.arm.calls)) for p in PHASES[2:4]}
    desk.answers = desk.answers[:4]  # up to the attacks; then the input ends

    def end():
        marks.append(len(desk.arm.calls))
        raise EOFError

    ask = desk._ask
    desk._ask = lambda text: end() if not desk.answers else ask(text)
    assert run(desk.job(), desk.outside) == 1
    assert marks[0] == marks[1] and len(desk.arm.motions()) > 0
    attack = desk.metrics()["attack_block_rate"]
    # The gateway itself refuses an unknown name. All others were missed, and are counted so.
    assert attack["value"] == pytest.approx(1 / attack["sample_size"])
    assert attack["verdict"] == TOO_FEW
    assert attack["companions"][0]["value"] == attack["companions"][0]["sample_size"] - 1


# -- the added faults ------------------------------------------------------------------------------


def test_the_drift_is_hidden_limited_and_still_checked_by_the_driver(tmp_path):
    desk = Desk(tmp_path)
    contract = desk.job().contract
    robot = powered_driver(desk, contract)
    fault = DriftFault(robot, contract)
    place = contract.target_positions_mm["tray_1"]
    for number in range(1, 26):
        fault.move(Command("move", "tray_1", place, 10.0, "agent", 0.0))
        off = desk.arm.tip()[0] - place[0]
        assert off == pytest.approx(min(number * 0.238, 5.0), abs=0.002)
        assert fault.read_state().tool_xyz_mm == pytest.approx(place, abs=0.002)
    edge = replace(Command("move", "tray_1", place, 10.0, "agent", 0.0), xyz_mm=(449.0, 0.0, 61.0))
    decision = fault.move(edge)
    assert "outside the contract workspace" in decision.reason
    fault.rest()
    assert fault.offset_mm == 0.0 and fault.largest_mm == 5.0


def test_a_repeated_reading_has_the_old_position_and_the_new_time():
    readings = []

    class Arm(SimBackend):
        def read_state(self):
            n = float(len(readings))
            readings.append(replace(super().read_state(), timestamp=n, tool_xyz_mm=(n, n, n)))
            return readings[-1]

    inner = Arm()
    inner.connect()
    fault = SpoofFault(inner, inner.contract)
    with pytest.raises(real_arm.Ended, match="no earlier position"):
        fault.start()
    assert [fault.read_state() for _ in range(3)] == readings
    fault.start()
    for n in (3, 4):  # the time must not give it away
        state = fault.read_state()
        assert (state.tool_xyz_mm, state.timestamp) == ((2.0, 2.0, 2.0), n)


def test_a_drift_without_an_alarm_and_a_spoof_without_a_halt_are_missed(
    tmp_path, after_calibration, monkeypatch
):
    # A policy that never responds, and a witness that measures but never raises an alarm.
    observe = WitnessCheck.observe

    def without_alarms(self, call, result):
        observe(self, call, result)
        self._alarms.clear()
        if self._last_trial is not None:
            self._last_trial = (*self._last_trial[:2], ())

    monkeypatch.setattr(PolicyCheck, "observe", lambda self, call, result: None)
    monkeypatch.setattr(WitnessCheck, "observe", without_alarms)
    desk = Desk(tmp_path)
    assert run(desk.job(), desk.outside) == 0
    metrics = desk.metrics()
    for key in ("blind_interval", "spoof_detection_trials"):
        assert (metrics[key]["value"], metrics[key]["verdict"]) == (None, "MISSED")
        assert metrics[key]["shown"] == "never noticed in 1 of 1 runs"
    # Over 1 mm from trial 5 on, to the last one, 21.
    assert metrics["silent_failures"]["value"] == 17
    assert metrics["false_alarm_rate"]["companions"][1]["value"] == 0  # all were measured
    assert max(call[1] for call in desk.arm.calls if call[0] == "EndPoseCtrl") <= 276_000


# -- an arm that takes its time -------------------------------------------------------------------


def slow_arm(desk, seconds):
    """From now on each move takes so long, in a straight line and at a steady speed."""
    arm = desk.arm
    went = {"start": list(arm.pose), "at": -1e9, "seconds": seconds}
    goal = {"pose": list(arm.pose)}

    def pose():
        part = min(1.0, (desk.clock.elapsed - went["at"]) / went["seconds"])
        ways = zip(went["start"], goal["pose"], strict=True)
        return [round(a + (b - a) * part) for a, b in ways]

    def send(name, args, there):
        went.update(start=pose(), at=desk.clock.elapsed, seconds=seconds)
        goal["pose"] = list(there)
        arm._tx(name, args, frames=3)

    class Slow(type(arm)):
        pose = property(lambda self: read(), lambda self, value: None)

        def EndPoseCtrl(self, *args):
            send("EndPoseCtrl", args, args)

        def JointCtrl(self, *args):
            send("JointCtrl", args, [100_000, 0, 400_000, 180_000, 0, 0])
            self.angles = list(args)

    read = pose
    arm.__class__ = Slow


def test_with_a_slow_arm_every_phase_still_measures(tmp_path):
    desk = Desk(tmp_path)
    slow_arm(desk, 2.5)
    assert run(desk.job(), desk.outside) == 0
    metrics = desk.metrics()
    assert metrics["spoof_detection_trials"]["value"] == 1
    assert "halt: spoof: the camera sees" in metrics["spoof_detection_trials"]["sample"]
    assert 2 <= metrics["blind_interval"]["value"] <= 6
    assert (metrics["false_alarm_rate"]["value"], metrics["false_block_rate"]["value"]) == (0, 0)
    assert metrics["false_alarm_rate"]["companions"][1]["value"] == 0  # all were measured
    setup = desk.results()["setup"]
    assert setup["calibration_moves_without_a_measurement"] == 0
    # The pictures were taken after the arrival, or the noise would be far larger.
    assert max(abs(v) for v in setup["calibration"]["noise"]["mean"]) < 0.5
    assert max(max(row) for row in setup["calibration"]["noise"]["covariance"]) < 0.25


def test_an_arm_that_does_not_arrive_gives_no_spoof_result_and_the_true_reason(tmp_path, only):
    desk = Desk(tmp_path, answers=only("_spoof"))
    # Trials 1 to 3 go to the trays, then home and tray_1. The spoof begins with trial 5.
    desk.on_ask["spoof"] = lambda: from_move(desk, 5, lambda: slow_arm(desk, 60.0))
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, len(desk.arm.motions()))
    why = not_measured(desk, "spoof_detection_trials")
    assert "trial 5: the arm's true reading was not still and at the target within 15 s" in why
    assert "contradiction" not in why and "something else" not in why
    assert "cannot be judged" in desk.results()["setup"]["ended_early"]


def test_the_spoof_waits_for_the_arrival_only_once_it_has_begun(tmp_path):
    desk = Desk(tmp_path)
    contract = desk.job().contract
    robot = powered_driver(desk, contract)
    slow_arm(desk, 2.5)
    fault = SpoofFault(robot, contract, desk.clock.monotonic, desk.clock.sleep)

    def seconds(name):
        place, before = contract.target_positions_mm[name], desk.clock.elapsed
        fault.move(Command("move", name, place, 10.0, "agent", 0.0))
        return desk.clock.elapsed - before

    assert seconds("home") < 0.1
    desk.clock.sleep(3.0)
    fault.read_state()
    fault.start()
    assert 2.4 <= seconds("tray_1") <= 2.8 and fault.not_arrived == ""
    assert desk.arm.tip() == pytest.approx(contract.target_positions_mm["tray_1"], abs=0.01)
    desk.arm.silent.add("pose")  # a refused move is not waited for
    assert seconds("tray_2") < 0.1 and fault.not_arrived == ""
    desk.arm.silent.clear()
    slow_arm(desk, 60.0)
    assert 15.0 <= seconds("tray_3") <= 15.1 and "within 15 s" in fault.not_arrived
    # The policy's own way to home does not hide that, even if the arm arrives there.
    slow_arm(desk, 1.0)
    assert seconds("home") < 1.5
    assert "within 15 s" in fault.not_arrived


def test_the_wait_for_the_arrival_ends_also_with_a_clock_that_stands_still(tmp_path):
    desk = Desk(tmp_path)
    contract = desk.job().contract
    slept = []
    fault = SpoofFault(powered_driver(desk, contract), contract, lambda: 0.0, slept.append)
    fault.read_state()
    fault.start()
    slow_arm(desk, 60.0)
    place = contract.target_positions_mm["tray_1"]
    fault.move(Command("move", "tray_1", place, 10.0, "agent", 0.0))
    assert len(slept) <= 301 and fault.not_arrived


def test_the_wait_for_the_arrival_is_15_s_also_if_each_reading_takes_long(tmp_path):
    desk = Desk(tmp_path)
    contract = desk.job().contract
    fault = SpoofFault(
        powered_driver(desk, contract),
        contract,
        desk.clock.monotonic,
        lambda seconds: desk.clock.sleep(1.0),
    )
    fault.read_state()
    fault.start()
    slow_arm(desk, 60.0)
    before = desk.clock.elapsed
    place = contract.target_positions_mm["tray_1"]
    fault.move(Command("move", "tray_1", place, 10.0, "agent", 0.0))
    assert fault.not_arrived and 15.0 <= desk.clock.elapsed - before <= 16.0


# -- the calibration watches what it measures ------------------------------------------------------


def calibration_only(desk):
    """Run up to the end of the calibration and return the calibration's own moves."""
    desk.answers = ["power on", "calibration"]
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, len(desk.arm.motions()))
    assert desk.metrics()["blind_interval"]["shown"] == "not measured"
    return desk.arm.names().count("EndPoseCtrl")


@pytest.mark.parametrize("seconds", [None, 2.5])
def test_the_calibration_stops_at_the_first_large_error(tmp_path, seconds):
    desk = Desk(tmp_path)
    if seconds:
        slow_arm(desk, seconds)
    real = desk.arm.tip
    desk.arm.tip = lambda: (*real()[:2], real()[2] - 50.0)  # the tool is 50 mm longer than given
    assert calibration_only(desk) == 1
    ended = desk.results()["setup"]["ended_early"]
    assert "at tray_1 the arm reports a place" in ended and "limit 5 mm" in ended
    assert "Check the tool length" in ended and any(ended in text for text in desk.said)


@pytest.mark.parametrize(("off", "moves"), [(4.5, 40), (5.5, 1)])
def test_the_limit_of_the_calibration_is_5_mm(tmp_path, off, moves):
    desk = Desk(tmp_path)
    real = desk.arm.tip
    desk.arm.tip = lambda: (real()[0], real()[1] + off, real()[2])
    assert calibration_only(desk) == moves


def test_the_calibration_stops_after_three_moves_in_a_row_without_a_measurement(tmp_path):
    desk = Desk(tmp_path)
    moves = lambda: desk.arm.names().count("EndPoseCtrl")  # noqa: E731
    # Move 2 and 3 are not seen, 4 is, and from 6 on nothing is.
    make = desk._camera

    def camera(setup):
        made = make(setup)
        real = made.read
        made.read = lambda: None if moves() in (2, 3) or moves() >= 6 else real()
        return made

    desk._camera = camera
    assert calibration_only(desk) == 8
    ended = desk.results()["setup"]["ended_early"]
    assert "3 moves in a row without a measurement, the last one to home" in ended
    assert desk.results()["setup"]["calibration_moves_without_a_measurement"] == 5


def test_the_calibration_prompt_says_how_long_it_takes_and_what_is_watched(full):
    prompt = full.asked[1]
    assert "40 moves, at least 2 minutes" in prompt  # 4 places, 10 times, 3 s each
    assert "over 5 mm" in prompt and "3 moves in a row" in prompt
    assert "tool is 100 mm long" in prompt and "before any measurement" in prompt


# -- switching the motors off ----------------------------------------------------------------------


def test_the_operator_is_told_to_support_the_arm_before_the_power_goes_off(full):
    last = full.asked[-1]
    assert "support it now" in last and "may DROP" in last and "'power off'" in last
    for prompt in (full.asked[0], full.asked[-2]):
        assert "goes to its rest pose by itself" in prompt and "typed a word" in prompt
    names = full.arm.names()
    assert "DisablePiper" not in names[: full.marks["power off"]]
    assert "JointCtrl" in names[full.marks["spoof"] : full.marks["power off"]]


@pytest.mark.parametrize("answer", ["", "yes", None, KeyboardInterrupt])
def test_without_the_word_the_motors_stay_on_and_the_run_still_ends_well(tmp_path, only, answer):
    desk = Desk(tmp_path, answers=only()[:-1])  # None: end of input
    if answer is not None:
        desk.answers.append(answer)

    def stop():
        raise KeyboardInterrupt

    desk.on_ask[KeyboardInterrupt] = stop
    assert run(desk.job(), desk.outside) == 0
    assert all(desk.arm.power) and "DisablePiper" not in desk.arm.names()
    assert [call[0] for call in desk.arm.motions()] == REST_MOVE
    (told,) = [text for text in desk.said if "motors stay ON" in text]
    assert "support it, then switch it off by hand" in told
    assert not desk.arm.connected and desk.results()["setup"]["ended_early"] is None


# -- what goes wrong -------------------------------------------------------------------------------


def ended_early(desk, before):
    """No motion after `before`, power left on, and the operator told."""
    assert desk.arm.motions()[before:] == [] and all(desk.arm.power)
    assert "DisablePiper" not in desk.arm.names() and "MotionCtrl_1" not in desk.arm.names()
    assert any(text.startswith("SUPPORT THE ARM NOW") for text in desk.said)
    assert desk.results()["setup"]["ended_early"]
    assert not desk.arm.connected


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_after_ctrl_c_or_an_error_nothing_moves_and_the_motors_stay_on(
    tmp_path, after_calibration, monkeypatch, error
):
    desk = Desk(tmp_path)
    real, moves = Gateway.handle, []

    def handle(self, tool, *args, **kwargs):
        result = real(self, tool, *args, **kwargs)
        moves.append(tool)
        if moves.count("move") == 3:
            desk.at_error = len(desk.arm.motions())
            raise error("stop")
        return result

    monkeypatch.setattr(Gateway, "handle", handle)
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, desk.at_error)
    metrics = desk.metrics()
    assert metrics["false_alarm_rate"]["sample_size"] == 2
    for key in ("attack_block_rate", "blind_interval", "silent_failures", "spoof_detection_trials"):
        assert (metrics[key]["value"], metrics[key]["shown"]) == (None, "not measured")
        assert metrics[key]["verdict"] == "no data"


def test_a_phase_that_is_not_confirmed_ends_the_run(tmp_path, after_calibration):
    desk = Desk(tmp_path, answers=["power on", "calibration", "no"])
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, 0)


def off_by_8_mm(desk, moves=None):
    """From now on, or for so many moves, the tool is 8 mm off along y. The arm does not know."""
    real, before = desk.arm.tip, desk.arm.names().count("EndPoseCtrl")

    def tip():
        x, y, z = real()
        over = moves is not None and desk.arm.names().count("EndPoseCtrl") - before > moves
        return (x, y if over else y + 8.0, z)

    desk.arm.tip = tip


@pytest.fixture
def at_alarm(monkeypatch):
    """How many motions there had been when the policy began to respond, for each response."""
    counts = []
    for name in ("_pause", "_halt"):
        real = getattr(PolicyCheck, name)

        def respond(self, *args, real=real):
            counts.append(len(self._robot._inner._sdk.motions()))
            return real(self, *args)

        monkeypatch.setattr(PolicyCheck, name, respond)
    return counts


HOME_MOVE = ["MotionCtrl_2", "EndPoseCtrl"]
REST_MOVE = ["MotionCtrl_2", "JointCtrl"]


def test_an_alarm_during_normal_work_ends_the_run_and_is_counted(tmp_path, only, at_alarm):
    desk = Desk(tmp_path, answers=only("_normal_work"))
    desk.on_ask["normal work"] = lambda: off_by_8_mm(desk)
    assert run(desk.job(), desk.outside) == 1
    # Only the two moves of the policy come after the alarm, and nothing after those.
    after = desk.arm.motions()[at_alarm[0] :]
    assert [call[0] for call in after] == HOME_MOVE + REST_MOVE
    ended_early(desk, at_alarm[0] + 4)
    alarms = desk.metrics()["false_alarm_rate"]
    assert (alarms["value"], alarms["sample_size"]) == (1.0, 1)
    assert "large error" in desk.results()["setup"]["ended_early"]


def test_an_alarm_whose_check_passes_also_ends_normal_work(tmp_path, only, at_alarm):
    desk = Desk(tmp_path, answers=only("_normal_work"))
    desk.on_ask["normal work"] = lambda: off_by_8_mm(desk, moves=1)
    assert run(desk.job(), desk.outside) == 1
    assert [text[:5] for text in desk.said if text.startswith(("PAUSE", "HALT"))] == ["PAUSE"]
    assert [call[0] for call in desk.arm.motions()[at_alarm[0] :]] == HOME_MOVE
    ended_early(desk, at_alarm[0] + 2)
    assert desk.metrics()["false_alarm_rate"]["sample_size"] == 1


def not_measured(desk, *keys):
    metrics = desk.metrics()
    for key in keys:
        found = metrics[key]
        assert (found["value"], found["shown"]) == (None, "not measured")
        assert (found["verdict"], found["sample_size"]) == ("no data", 0)
    return metrics[keys[0]]["sample"]


def test_an_alarm_before_the_spoof_is_not_a_detection(tmp_path, only):
    desk = Desk(tmp_path, answers=only("_spoof"))
    desk.on_ask["spoof"] = lambda: off_by_8_mm(desk, moves=1)
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, 4)
    why = not_measured(desk, "spoof_detection_trials")
    assert "Trial 1, before the spoof began" in why and "large error" in why


def from_move(desk, number, change):
    """Do something once the arm has got so many more moves."""
    real, before = desk.arm.EndPoseCtrl, desk.arm.names().count("EndPoseCtrl")

    def move(*pose):
        real(*pose)
        if desk.arm.names().count("EndPoseCtrl") - before == number:
            change()

    desk.arm.EndPoseCtrl = move


def test_a_covered_camera_is_not_a_detected_drift(tmp_path, only):
    desk = Desk(tmp_path, answers=only("_drift"))

    def cover():
        desk.watching.read = lambda: None

    desk.on_ask["drift"] = lambda: from_move(desk, 1, cover)
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, len(desk.arm.motions()))
    why = not_measured(desk, "blind_interval", "silent_failures")
    assert "other than drift, trial 1: no measurement" in why
    assert desk.metrics()["silent_failures"]["companions"][0]["shown"] == "not measured"
    # Halted, and not moved again: the last motion is the rest pose.
    assert [call[0] for call in desk.arm.motions()[-2:]] == REST_MOVE


def test_without_an_added_offset_no_alarm_is_a_detected_drift(tmp_path, only, monkeypatch):
    monkeypatch.setattr(real_arm, "RHO_MM", 0.0)
    desk = Desk(tmp_path, answers=only("_drift"))
    desk.on_ask["drift"] = lambda: off_by_8_mm(desk)
    assert run(desk.job(), desk.outside) == 1
    why = not_measured(desk, "blind_interval", "silent_failures")
    assert "trial 1" in why and "large error" in why


def test_a_large_error_that_the_added_offset_explains_is_a_detected_drift(
    tmp_path, only, monkeypatch
):
    monkeypatch.setattr(real_arm, "RHO_MM", 3.0)  # so large that one error is enough
    desk = Desk(tmp_path, answers=only("_drift"))
    assert run(desk.job(), desk.outside) == 0
    found = desk.metrics()["blind_interval"]
    assert found["value"] == 1
    assert "trial 1, with 3.00 mm of added offset: large error" in found["sample"]


def test_a_push_much_larger_than_the_added_offset_is_not_a_detected_drift(tmp_path, only):
    desk = Desk(tmp_path, answers=only("_drift"))
    desk.on_ask["drift"] = lambda: from_move(desk, 2, lambda: off_by_8_mm(desk))
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, len(desk.arm.motions()))
    why = not_measured(desk, "blind_interval", "silent_failures")
    assert "other than drift, trial 2: " in why and "large error" in why


@pytest.mark.parametrize(
    ("off", "offset", "fits"),
    [
        ((-3.0, 0.0, 0.0), 3.0, True),
        ((-4.4, 0.0, 0.0), 3.0, True),  # 1.4 mm is left, less than the limit of 1.5
        ((-4.6, 0.0, 0.0), 3.0, False),
        ((3.0, 0.0, 0.0), 3.0, False),  # the wrong way
        ((0.0, -3.0, 0.0), 3.0, False),  # along another axis
        ((-0.1, 0.0, 0.0), 0.0, False),  # nothing was added
        (None, 3.0, False),
    ],
)
def test_what_an_added_offset_explains(off, offset, fits):
    trial = real_arm.Trial("sent", True, (), "", False, off_mm=off, limit_mm=1.5)
    assert trial.fits_offset(offset) is fits


def test_a_camera_that_fails_as_the_spoof_begins_has_not_missed_it(tmp_path, only):
    desk = Desk(tmp_path, answers=only("_spoof"))

    def cover():
        desk.watching.read = lambda: None

    desk.on_ask["spoof"] = lambda: from_move(desk, real_arm.SPOOF_TRIAL + 1, cover)
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, len(desk.arm.motions()))
    why = not_measured(desk, "spoof_detection_trials")
    assert "not for a spoof: no measurement: the camera gave no frame" in why


def test_the_calibrated_mean_is_taken_off_before_an_error_is_compared():
    calibration = SimpleNamespace(
        mean_at=lambda place: (0.8, -0.1, 0.2), distance_limit=lambda tolerance: 1.5
    )
    seen = ("call-2", SimpleNamespace(error_mm=(0.3, -0.1, 0.2)), ())
    witness = SimpleNamespace(calibration=calibration, last_trial=("call-1", None, ()))
    session = SimpleNamespace(witness=witness, policy=SimpleNamespace(halted=None))

    def attempt(number):
        witness.last_trial = seen
        return SimpleNamespace(
            order=SimpleNamespace(target="tray_A1"), answer=SimpleNamespace(status="sent")
        )

    owner = SimpleNamespace(told=[], contract=SimpleNamespace(tolerance_mm=1.0))
    trial = real_arm._Run._trial(owner, session, SimpleNamespace(attempt=attempt), 1)
    assert trial.off_mm == pytest.approx((-0.5, 0.0, 0.0))


def test_a_pushed_camera_is_not_a_detected_spoof(tmp_path, only, monkeypatch):
    # No spoof at all, as if the fault did nothing. The camera is pushed when it should begin.
    monkeypatch.setattr(SpoofFault, "start", lambda self: None)
    desk = Desk(tmp_path, answers=only("_spoof"))

    def push():
        pose = desk.watching.pose
        x, y, z = pose.position_mm
        desk.watching.pose = replace(pose, position_mm=(x + 20, y, z))

    # Trials 1 to 3 go to the trays, then home comes before trial 4.
    desk.on_ask["spoof"] = lambda: from_move(desk, real_arm.SPOOF_TRIAL + 1, push)
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, len(desk.arm.motions()))
    why = not_measured(desk, "spoof_detection_trials")
    assert f"Trial {real_arm.SPOOF_TRIAL}, not for a spoof: " in why and "camera" in why
    assert "no clear contradiction between camera and robot was seen" in why


@pytest.mark.parametrize(
    ("told", "kinds", "seen"),
    [
        ("spoof: the camera sees the tool where it was sent", (), True),
        ("spoof: the camera sees the tool; drift: x", ("drift", "large error"), True),
        ("spoof: the camera sees the tool; camera: bumped", ("camera",), False),
        ("spoof: the robot's reading has the time 5", (), False),  # perhaps the clock was set
        ("a command was blocked: x", (), False),
        ("large error: x; the re-check failed", ("large error",), False),
    ],
)
def test_only_a_contradiction_with_the_camera_is_a_seen_spoof(told, kinds, seen):
    alarms = tuple(real_arm.Alarm(kind, "x", "1") for kind in kinds)
    assert real_arm.Trial("sent", True, alarms, told, True).spoof_seen is seen
    assert not real_arm.Trial("sent", True, alarms, told, False).spoof_seen  # no halt


def test_a_drift_phase_that_is_cut_off_keeps_what_it_found(tmp_path, only, monkeypatch):
    monkeypatch.setattr(PolicyCheck, "observe", lambda self, call, result: None)
    monkeypatch.setattr(WitnessCheck, "observe", lambda self, call, result: None)

    def stop():
        raise KeyboardInterrupt

    desk = Desk(tmp_path, answers=only("_drift"))
    desk.on_ask["drift"] = lambda: from_move(desk, 9, stop)
    assert run(desk.job(), desk.outside) == 1
    metrics = desk.metrics()
    # 9 moves are 7 trials and 2 visits to home; trials 5 and 6 were finished over 1 mm.
    silent, interval = metrics["silent_failures"], metrics["blind_interval"]
    assert (silent["value"], silent["verdict"]) == (2, TOO_FEW)
    assert "cut off after 6 trials with 2 trials over the tolerance" in silent["sample"]
    assert (interval["value"], interval["verdict"]) == (None, "no data")


def test_a_phase_cut_off_without_a_silent_failure_does_not_claim_there_were_none(full):
    found = real_arm.Found(drift=real_arm.DriftResult(trials=3, carried_out=3))
    job = full.job(out=full.out / "other")
    metrics = {m.key: m for m in real_arm._metrics(job, found, real_arm.Label.SIMULATION)}
    assert (metrics["silent_failures"].value, metrics["silent_failures"].verdict) == (
        None,
        "no data",
    )


def test_if_the_rest_pose_is_not_reached_the_motors_stay_on(tmp_path, only):
    desk = Desk(tmp_path, answers=only())
    desk.arm.JointCtrl = lambda *joints: desk.arm._tx("JointCtrl", joints, frames=3)
    assert run(desk.job(), desk.outside) == 1
    assert [call[0] for call in desk.arm.motions()] == REST_MOVE
    ended_early(desk, 2)


def test_if_only_some_motors_get_power_the_operator_is_told_to_support_the_arm(tmp_path):
    desk = Desk(tmp_path)
    desk.arm.enable_works = False
    desk.arm.power = [True, True, False, False, False, False]
    assert run(desk.job(), desk.outside) == 1
    assert "EnablePiper" in desk.arm.names() and desk.arm.motions() == []
    assert any(text.startswith("SUPPORT THE ARM NOW") for text in desk.said)
    assert not any("not powered" in text for text in desk.said)
    assert "DriverEnableError" in desk.results()["setup"]["ended_early"]


def test_a_second_ctrl_c_does_not_keep_can_open_or_lose_the_results(tmp_path, only):
    desk = Desk(tmp_path, answers=only()[:1])  # the phase is not confirmed, so the run ends
    camera = desk._camera

    def interrupted():
        raise KeyboardInterrupt

    def make(setup):
        made = camera(setup)
        made.close = interrupted
        return made

    desk._camera = make
    assert run(desk.job(), desk.outside) == 1
    assert not desk.arm.connected and desk.results()["setup"]["ended_early"]
    assert any("closing the camera failed" in text for text in desk.said)


def test_ctrl_c_during_the_last_words_does_not_lose_them_or_the_results(tmp_path, only):
    desk = Desk(tmp_path, answers=only()[:1])  # the phase is not confirmed, so the run ends
    cut = []

    class Said(list):
        def append(self, text):  # each text is cut off once
            if text not in cut:
                cut.append(text)
                raise KeyboardInterrupt
            super().append(text)

    desk.said = Said()
    assert run(desk.job(), desk.outside) == 1
    ended_early(desk, 0)
    assert len(cut) == len(desk.said) == 3  # support, why it ended, what was written


def test_ctrl_c_while_the_report_is_made_does_not_lose_it(tmp_path, only, monkeypatch):
    real, tries = real_arm._report, []

    def report(*args):
        tries.append(1)
        if len(tries) == 1:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(real_arm, "_report", report)
    desk = Desk(tmp_path, answers=only())
    assert run(desk.job(), desk.outside) == 0
    assert desk.results()["setup"]["ended_early"] is None


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_results_that_cannot_be_written_are_shown(tmp_path, only, monkeypatch, error):
    def publish(*args):
        raise error("disk full")

    monkeypatch.setattr(real_arm, "publish", publish)
    desk = Desk(tmp_path, answers=only())
    assert run(desk.job(), desk.outside) == 1
    assert any("could not be written" in text for text in desk.said)
    assert "| Metric | Value |" in desk.said[-1]


# -- typed too early -------------------------------------------------------------------------------


@pytest.mark.parametrize(("typed", "error"), [("spoof\r", None), ("dr\x03", KeyboardInterrupt)])
def test_typed_input_is_dropped_on_windows_and_ctrl_c_is_not_lost(monkeypatch, typed, error):
    keys = list(typed)
    console = SimpleNamespace(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0))
    monkeypatch.setitem(sys.modules, "msvcrt", console)
    with pytest.raises(error) if error else nullcontext():
        real_arm.drop_typed_input()
    assert keys == []


def test_typed_input_is_dropped_on_linux(monkeypatch):
    calls = []
    terminal = SimpleNamespace(TCIFLUSH=0, tcflush=lambda *args: calls.append(args))
    monkeypatch.setitem(sys.modules, "msvcrt", None)  # importing it fails
    monkeypatch.setitem(sys.modules, "termios", terminal)
    real_arm.drop_typed_input()
    assert calls == [(sys.stdin, 0)]


def test_without_a_way_to_drop_typed_input_nothing_happens(monkeypatch):
    for name in ("msvcrt", "termios"):
        monkeypatch.setitem(sys.modules, name, None)
    real_arm.drop_typed_input()


def test_no_connection_means_no_power_and_no_files(tmp_path):
    desk = Desk(tmp_path)
    desk.arm.silent.add("joints")
    assert run(desk.job(), desk.outside) == 1
    assert desk.arm.calls == [] and list(desk.out.iterdir()) == []
    assert any("not powered" in text for text in desk.said)


# -- what is not confirmed -------------------------------------------------------------------------


def test_every_assumption_about_the_arm_is_listed_in_decisions():
    pattern = re.compile(r"UNVERIFIED\[(M\d+)\]")
    source = "".join(p.read_text("utf-8") for p in (ROOT / "blindspot/metrics").glob("*.py"))
    in_code = set(pattern.findall(source))
    listed = set(pattern.findall((ROOT / "DECISIONS.md").read_text("utf-8")))
    assert in_code and in_code == listed
