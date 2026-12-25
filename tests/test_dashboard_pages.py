"""The dashboard shows what the live objects say, and changes when they do."""

import html
import re
from dataclasses import replace
from pathlib import Path

import pytest

from blindspot.agent.gateway import ToolResult
from blindspot.core.contract import TaskContract, WorkspaceBounds, load_contract
from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.dashboard import pages
from blindspot.dashboard import session as session_module
from blindspot.dashboard.session import (
    STEPS,
    TRIALS_PER_RUN,
    DashboardError,
    FaultLab,
    Session,
    load_fake_sdk,
)
from blindspot.drivers import DriverConnectionError
from blindspot.sim.injectors import DEFAULT_RHO_MM

CONTRACT = load_contract(Path(__file__).parent.parent / "contracts" / "place_samples.yaml")
OTHER = TaskContract(
    task="other-task",
    workspace_mm=WorkspaceBounds(x=(-90.0, 70.0), y=(10.0, 60.0), z=(5.0, 95.0)),
    max_speed_pct=12.0,
    allowed_targets=["alpha", "beta"],
    trials=5,
    tolerance_mm=3.0,
    on_block="halt",
    on_alarm="halt_and_notify",
    target_positions_mm={"beta": (0.0, 20.0, 30.0)},
)


@pytest.fixture
def make_session():
    made = []

    def make(contract=CONTRACT):
        made.append(Session(contract, "test.yaml"))
        return made[-1]

    yield make
    for one in made:
        one.close()


@pytest.fixture
def session(make_session):
    return make_session()


def field(page, testid):
    """Visible text of the element with this test id (up to its closing tag)."""
    found = re.search(rf'<(\w+)[^>]*data-testid="{testid}"[^>]*>(.*?)</\1>', page, re.DOTALL)
    assert found, f"{testid} is not on the page"
    return html.unescape(re.sub(r"<[^>]+>", " ", found.group(2)))


# -- contract ---------------------------------------------------------------------


def test_overview_shows_the_loaded_contract(make_session):
    page = pages.overview(make_session(OTHER))
    assert field(page, "task") == "other-task"
    assert field(page, "workspace-x") == "-90.0 to 70.0 mm"
    assert field(page, "speed-cap").startswith("12.0%")  # below the driver's 30%
    assert "alpha" in page and "no position in the contract" in page
    assert "tray_A1" not in page


def test_overview_follows_the_connection(session):
    assert field(pages.overview(session), "connected-sim") == "CONNECTED"
    session.robot("sim").disconnect()
    page = pages.overview(session)
    assert field(page, "connected-sim") == "NOT CONNECTED"
    assert field(page, "enabled-sim") == "NOT ENABLED"
    assert field(page, "connected-piper") == "CONNECTED"


@pytest.mark.parametrize("backend", ["sim", "piper"])
@pytest.mark.parametrize(
    "contract", [CONTRACT, OTHER, replace(OTHER, target_positions_mm={})], ids=["1", "2", "3"]
)
def test_scripted_sequence_fits_any_contract(make_session, backend, contract):
    console = make_session(contract).consoles[backend]
    labels = {step: pages.verdict(console.run(step).result)[0] for step in STEPS}
    assert labels == {
        "valid": "ACCEPTED",
        "outside": "REFUSED",
        "overspeed": "REFUSED",
        "unknown": "REFUSED",
    }
    reasons = [pages.returned(r.result)[1] for r in console.history]
    assert f"[{contract.workspace_mm.x[0]}, {contract.workspace_mm.x[1]}]" in reasons[1]
    assert f"over the {contract.max_speed_pct}% cap" in reasons[2]
    assert "no position is known" in reasons[3]


# -- decisions ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "label"),
    [
        (Decision(DecisionType.CONTINUE, "ok"), "ACCEPTED"),
        (Decision(DecisionType.HALT, "refused: no"), "REFUSED"),
        (Decision(DecisionType.HALT, "failed: no"), "FAILED"),
        (Decision(DecisionType.HALT, "something else"), "HALT"),
        (Decision(DecisionType.PAUSE_RECHECK, "wait"), "PAUSE_RECHECK"),
        (ToolResult("sent", "", "1"), "ACCEPTED"),
        (ToolResult("invalid", "", "1"), "REFUSED"),
        (ToolResult("failed", "", "1"), "FAILED"),
        (ToolResult("not_recorded", "", "1"), "NOT_RECORDED"),
        (ValueError("x"), "ERROR"),
        (None, "UNEXPECTED ANSWER"),
    ],
)
def test_label_comes_from_the_result(result, label):
    assert pages.verdict(result)[0] == label


@pytest.mark.parametrize("step", ["valid", "outside", "overspeed"])
def test_page_shows_what_the_driver_said_not_what_the_button_expects(session, monkeypatch, step):
    robot = session.robot("sim")
    answers = {
        "ACCEPTED": Decision(DecisionType.CONTINUE, "odd <b>answer</b>"),
        "REFUSED": Decision(DecisionType.HALT, "refused: odd"),
    }
    for label, answer in answers.items():
        monkeypatch.setattr(robot, "move", lambda command, answer=answer: answer)
        session.consoles["sim"].run(step)
        page = pages.console(session)
        assert field(page, "verdict") == label
        assert field(page, "reason") == answer.reason
        assert "<b>answer</b>" not in page


def test_exception_from_the_driver_is_shown(session, monkeypatch):
    def broken(command):
        raise RuntimeError("cable <cut>")

    monkeypatch.setattr(session.robot("sim"), "move", broken)
    session.consoles["sim"].run("valid")
    page = pages.console(session)
    assert field(page, "verdict") == "ERROR"
    assert field(page, "reason") == "cable <cut>"


def test_refusal_when_motors_are_off(session):
    session.robot("piper").disable()
    session.consoles["piper"].run("valid")
    page = pages.piper(session)
    assert field(page, "verdict") == "REFUSED"
    assert "not enabled" in field(page, "reason")


def test_drivers_do_not_check_names_as_the_page_says(session):
    odd = Command("move", "unknown_tray", (300.0, 0.0, 100.0), 10.0, "human", 0.0)
    for name in ("sim", "piper"):
        assert session.robot(name).move(odd).decision is DecisionType.CONTINUE


# -- readings ---------------------------------------------------------------------------


def test_live_state_follows_the_readings(session):
    session.fake.currents = [0, 2345, 900, 700, 0, 100]
    session.fake.angles[0] = -12_345
    session.fake.temps[5] = 71
    page = pages.live(session)
    assert "0.0 A" in field(page, "piper-joint-1")
    assert "UNRELIABLE CURRENT" in field(page, "piper-joint-1")
    assert "-12.345 deg" in field(page, "piper-joint-1")
    assert "2.345 A" in field(page, "piper-joint-2")
    assert "UNRELIABLE" not in field(page, "piper-joint-4")
    assert "71.0 C" in field(page, "piper-joint-6")


def test_missing_is_never_zero(session):
    session.fake.silent = {"joints", "pose", "low"}
    page = pages.live(session)
    for backend in ("sim", "piper"):
        for i in range(1, 7):
            row = field(page, f"{backend}-joint-{i}")
            assert row.count(pages.MISSING) == 3
            assert not re.search(r"\d\.\d", row)
    assert field(page, "piper-tool").strip() == pages.MISSING


def test_reading():
    assert pages.reading(0.0, True, " A") == "0.0 A"
    assert pages.reading(None, False) == pages.reading(None, True)
    assert pages.MISSING in pages.reading(None, False)
    invalid = pages.reading(3.5, False, " A")
    assert "3.5 A" in invalid and "INVALID" in invalid
    assert "NOT A NUMBER" in pages.reading(float("nan"), True)
    assert "<script>" not in pages.reading("<script>", False)


def test_partly_missing_position():
    state = RobotState((), (), (), (), (), (), 0.0, (1.0, None, 3.0), (True, False, False))
    text = pages.tool_position(state)
    assert "1.0" in text and pages.MISSING in text and "INVALID" in text


# -- faults --------------------------------------------------------------------------------


def test_drift_moves_true_away_from_claimed():
    lab = FaultLab(CONTRACT)
    lab.run_trials(moving=False)
    assert "0.0 mm" in field(pages.faults(lab), "gap")
    lab.drift.rho_mm = 0.5
    lab.switch("drift", True)
    lab.run_trials(moving=False)
    page = pages.faults(lab)
    x, y, z = lab.samples[-1].reported.tool_xyz_mm
    assert field(page, "claimed") == f"({x}, {y}, {z}) mm"
    assert field(page, "true") == f"({x + 0.5 * TRIALS_PER_RUN}, {y}, {z}) mm"
    assert "OVER the 1.0 mm tolerance" in field(page, "gap")
    lab.switch("drift", False)
    lab.run_trials(moving=False)
    assert "5.0 mm" in field(pages.faults(lab), "gap")  # the error stays


def test_default_drift_is_the_layer_2_rate():
    lab = FaultLab(CONTRACT)
    lab.switch("drift", True)
    lab.run_trials(moving=True)
    assert lab.samples[-1].error_mm == pytest.approx(TRIALS_PER_RUN * DEFAULT_RHO_MM)


@pytest.mark.parametrize(
    ("fault", "age", "flag"), [("replay", 5.0, "replayed"), ("stale", 10.0, "stale_reading")]
)
def test_old_reports(fault, age, flag):
    lab = FaultLab(CONTRACT)
    lab.switch(fault, True)
    lab.run_trials(moving=True)
    page = pages.faults(lab)
    assert f"{age} OLD" in field(page, "age")
    assert field(page, "claimed") != field(page, "true")
    assert flag in field(page, "sample-row")


def test_missing_reports_and_recovery():
    lab = FaultLab(CONTRACT)
    lab.switch("missing", True)
    lab.run_trials(moving=True)
    page = pages.faults(lab)
    assert field(page, "claimed").strip() == pages.MISSING
    assert "UNKNOWN" in field(page, "gap")
    lab.switch("missing", False)
    page = pages.faults(lab)
    assert field(page, "claimed") == field(page, "true")


def test_one_spoof_at_a_time_and_reset():
    lab = FaultLab(CONTRACT)
    lab.switch("stale", True)
    lab.switch("missing", True)
    lab.switch("drift", True)
    assert [f for f in ("drift", "replay", "stale", "missing") if lab.is_on(f)] == [
        "drift",
        "missing",
    ]
    lab.reset()
    assert not any(map(lab.is_on, ("drift", "replay", "stale", "missing")))
    assert len(lab.samples) == 1
    assert field(pages.faults(lab), "resets") == "1"


# -- the mock ---------------------------------------------------------------------------------


def test_banner_wherever_mocked_data_is_shown(session):
    assert pages.MOCK_BANNER == "MOCKED SDK - NOT REAL HARDWARE"
    for view in (pages.overview, pages.live, pages.piper):
        assert field(view(session), "mock-banner") == pages.MOCK_BANNER
    assert pages.MOCK_BANNER not in pages.console(session)
    session.selected = "piper"
    assert field(pages.console(session), "mock-banner") == pages.MOCK_BANNER


def test_mocked_move_is_sent_but_nothing_moves(session):
    record = session.consoles["piper"].run("valid")
    assert record.before.tool_xyz_mm == record.after.tool_xyz_mm
    assert [call[0] for call in record.sdk_calls] == ["MotionCtrl_2", "EndPoseCtrl"]
    assert session.consoles["piper"].run("outside").sdk_calls == ()
    assert field(pages.piper(session), "sdk-calls") == "none"


def test_no_hardware_attempt_shows_the_real_outcome(session, monkeypatch):
    seen = {}

    def no_can(backend, **kwargs):
        seen.update(kwargs, backend=backend)
        raise DriverConnectionError("no <adapter>")

    monkeypatch.setattr(session_module, "make_robot", no_can)
    session.try_without_mock()
    assert seen["backend"] == "piper" and "sdk_factory" not in seen
    page = pages.piper(session)
    assert field(page, "hardware-outcome") == "FAILED: DriverConnectionError"
    assert field(page, "hardware-message") == "no <adapter>"

    # The page must not invent a failure on a machine that does have a CAN interface.
    monkeypatch.setattr(session_module, "make_robot", lambda *a, **k: object())
    session.try_without_mock()
    assert field(pages.piper(session), "hardware-outcome") == "DID NOT FAIL"


def test_missing_fake_sdk_is_explained(tmp_path):
    with pytest.raises(DashboardError, match="tests/fake_piper.py"):
        load_fake_sdk(tmp_path / "fake_piper.py")
