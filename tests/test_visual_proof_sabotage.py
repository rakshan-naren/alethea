"""Pages that show something wrong must fail the proof script's steps.

Each case breaks one thing in a dashboard that runs in this process, and runs the
step whose screenshot would have shown it.
"""

import importlib.util
import re
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from blindspot.core.contract import load_contract
from blindspot.core.models import Decision, DecisionType
from blindspot.dashboard import pages
from blindspot.dashboard import session as session_module
from blindspot.dashboard.server import DashboardServer
from blindspot.dashboard.session import Session
from blindspot.dashboard.suite import PARTS, PartResult, SuiteRunner, SuiteState

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location(
    "visual_proof_steps", ROOT / "scripts/visual_proof.py"
)
vp = importlib.util.module_from_spec(spec)
sys.modules["visual_proof_steps"] = vp
spec.loader.exec_module(vp)

CONTRACT = load_contract(vp.CONTRACT)
PASSING = tuple(PartResult(title, files, "PASSED", passed=5) for title, files in PARTS)


@pytest.fixture(scope="module")
def page():
    try:
        with vp.browser_page([]) as (page, _):
            yield page
    except vp.MissingBrowser as exc:
        pytest.skip(str(exc))


class CannedSuite(SuiteRunner):
    parts = PASSING

    def start(self):
        self._state = SuiteState("PASSED", self.parts, 1.0, 0.0)
        return True


@contextmanager
def proof(page, folder, contract=CONTRACT, suite=CannedSuite):
    server = DashboardServer(Session(contract, "contracts/place_samples.yaml"), suite())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield vp.Proof(page, server.url.rstrip("/"), folder, lambda: [5] * len(PARTS))
    finally:
        server.shutdown()
        server.close()


@pytest.mark.parametrize("step", vp.STEPS, ids=lambda step: step.__name__)
def test_honest_pages_pass(page, tmp_path, step):
    with proof(page, tmp_path) as p:
        step(p)
    assert p.shots


# -- another contract than the one in the repository --

TARGETS = CONTRACT.target_positions_mm


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"target_positions_mm": dict.fromkeys(TARGETS, (200.0, 2.0, 30.0))}, "targets"),
        ({"allowed_targets": [*CONTRACT.allowed_targets, "evil_tray"]}, "targets"),
        ({"allowed_targets": CONTRACT.allowed_targets[:-1]}, "targets"),
        ({"task": "WRONG"}, "task"),
        ({"tolerance_mm": 99.0}, "tolerance"),
        ({"max_speed_pct": 80.0}, "contract-speed"),
    ],
)
def test_wrong_contract_is_caught(page, tmp_path, change, named):
    with proof(page, tmp_path, replace(CONTRACT, **change)) as p:
        with pytest.raises(vp.ProofError, match=rf"\[{named}\]"):
            vp.overview(p)


# -- wrong readings --


def edit(monkeypatch, name, change):
    """Pass what a function in `pages` returns through `change`."""
    real = getattr(pages, name)
    monkeypatch.setattr(pages, name, lambda *a, **k: change(real(*a, **k)))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("1.0 deg", "77.0 deg"),
        ("35.0 C", "999.0 C"),
        ("1.5 A", "0.0 A"),
        (
            '0.0 A <span class="chip warn">UNRELIABLE CURRENT</span></td><td>34.0',
            "0.0 A</td><td>34.0",
        ),
        ("1.2 A", '1.2 A <span class="chip warn">UNRELIABLE CURRENT</span>'),
        ("(300.0, 0.0, 160.0) mm", "(0.0, 0.0, 0.0) mm"),
    ],
)
def test_wrong_reading_is_caught(page, tmp_path, monkeypatch, old, new):
    def change(text):
        assert old in text
        return text.replace(old, new, 1)

    edit(monkeypatch, "_state_table", lambda text: change(text) if "deg" in text else text)
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match=r"\[piper-"):
        vp.live_state(p)


# -- wrong commands --


@pytest.mark.parametrize("step", [vp.console_simulator, vp.piper_mocked])
def test_move_to_the_wrong_place_is_caught(page, tmp_path, monkeypatch, step):
    real = session_module.scripted_steps

    def wrong(*args):
        steps = real(*args)
        return {**steps, "valid": replace(steps["valid"], xyz_mm=(400.0, 100.0, 250.0))}

    monkeypatch.setattr(session_module, "scripted_steps", wrong)
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match="contract's coordinates"):
        step(p)


def test_other_coordinates_sent_to_the_mock_are_caught(page, tmp_path, monkeypatch):
    """The page asks for the right place, but the driver sends another."""
    with proof(page, tmp_path) as p:
        fake_send = session_module.Console.run

        def run(console, name):
            record = fake_send(console, name)
            if console.fake is not None and record.sdk_calls:
                mode, (kind, x, *rest) = record.sdk_calls
                record = replace(record, sdk_calls=(mode, (kind, x + 1000, *rest)))
                console.history[-1] = record
            return record

        monkeypatch.setattr(session_module.Console, "run", run)
        with pytest.raises(vp.ProofError, match=r"\[sdk-calls\]"):
            vp.piper_mocked(p)


def test_wrong_history_is_caught(page, tmp_path, monkeypatch):
    edit(
        monkeypatch,
        "console_body",
        lambda text: text.replace('"history-row"><td>1</td>', '"history-row"><td>42 WRONG</td>'),
    )
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match="the history lists"):
        vp.console_simulator(p)


def test_fixed_verdict_is_caught(page, tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "verdict", lambda result: ("ACCEPTED", "good"))
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match=r"\[verdict\]"):
        vp.console_simulator(p)


def test_driver_that_accepts_everything_is_caught(page, tmp_path, monkeypatch):
    monkeypatch.setattr(
        session_module.SimBackend, "move", lambda *a: Decision(DecisionType.CONTINUE, "ok")
    )
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError):
        vp.console_simulator(p)


# -- wrong charts and fault readings --


def flat(chart):
    """Both lines flat and the same, right through any gap."""
    return re.sub(r' d="[^"]*"', ' d="M64.0 100.0L1050.0 100.0"', chart)


def joined(chart):
    """No break where readings are missing."""
    return re.sub(r' d="M([^"]*)"', lambda found: f' d="M{found[1].replace("M", "L")}"', chart)


def swapped(chart):
    return (
        chart.replace("line one", "line x")
        .replace("line two", "line one")
        .replace("line x", "line two")
    )


def shifted(chart):
    """The points agree with the line, but not with the axis."""
    return chart.replace('text-anchor="end">2', 'text-anchor="end">3')


@pytest.mark.parametrize(
    ("change", "step"),
    [
        (flat, vp.fault_drift),
        (flat, vp.fault_missing),
        (joined, vp.fault_missing),
        (swapped, vp.fault_replay),
        (shifted, vp.fault_drift),
    ],
)
def test_wrong_chart_is_caught(page, tmp_path, monkeypatch, change, step):
    edit(monkeypatch, "_chart", change)
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match=r"\[chart\]"):
        step(p)


def test_missing_reading_drawn_as_a_number_is_caught(page, tmp_path, monkeypatch):
    real = pages._chart

    def filled(samples, axis):
        last = samples[0].reported
        shown = []
        for sample in samples:
            if sample.reported.tool_xyz_mm[axis] is not None:
                last = sample.reported
            shown.append(replace(sample, reported=last))
        return real(shown, axis)

    monkeypatch.setattr(pages, "_chart", filled)
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match=r"\[chart\]"):
        vp.fault_missing(p)


def test_wrong_drift_rate_is_caught(page, tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "DEFAULT_RHO_MM", 0.5)
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match=r"\[true\]"):
        vp.fault_drift(p)


def test_missing_shown_as_zero_is_caught(page, tmp_path, monkeypatch):
    edit(
        monkeypatch, "tool_position", lambda text: "(0.0, 0.0, 0.0) mm" if "MISS" in text else text
    )
    with proof(page, tmp_path) as p, pytest.raises(vp.ProofError, match=r"\[claimed\]"):
        vp.fault_missing(p)


# -- wrong test results --


@pytest.mark.parametrize(
    "parts",
    [
        PASSING[:-1],
        (replace(PASSING[0], passed=9), replace(PASSING[1], passed=1), PASSING[2]),
        (replace(PASSING[0], failed=1, passed=4), *PASSING[1:]),
    ],
)
def test_wrong_test_counts_are_caught(page, tmp_path, parts):
    class Suite(CannedSuite):
        pass

    Suite.parts = parts
    with proof(page, tmp_path, suite=Suite) as p, pytest.raises(vp.ProofError):
        vp.test_suite(p)
