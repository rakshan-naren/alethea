"""The proof script fails when an assertion does, and then leaves no proof behind."""

import importlib.util
import os
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("visual_proof", ROOT / "scripts/visual_proof.py")
vp = importlib.util.module_from_spec(spec)
sys.modules["visual_proof"] = vp  # dataclasses look their module up
spec.loader.exec_module(vp)


@pytest.fixture(scope="module")
def browser():
    try:
        with vp.browser_page([]):
            pass
    except vp.MissingBrowser as exc:
        pytest.skip(str(exc))


@pytest.fixture
def old_proof(tmp_path):
    """A folder with an earlier proof, and files that belong to someone else."""
    shots = [vp.Shot("01_old.png", "old", ("x",))]
    (tmp_path / "PROOF.md").write_text(vp.proof_text(shots, "1"), encoding="utf-8")
    for name in ("01_old.png", "02_mine.png", "notes.txt"):
        (tmp_path / name).write_text("x")
    return tmp_path


def names(folder):
    return sorted(path.name for path in folder.iterdir())


def wrong(p):
    p.visit("/")
    p.equals("selected", "Something else")
    p.shoot("never", "never")


def overview_only(p):
    p.visit("/")
    p.equals("selected", "Simulator")
    p.shoot("overview", "The overview | page")


def test_false_assertion_fails_and_removes_the_old_proof(browser, old_proof, capsys):
    assert vp.run(old_proof, [overview_only, wrong]) == 1
    assert "assertion failed: [selected] is `Something else`" in capsys.readouterr().err
    assert names(old_proof) == ["02_mine.png", "notes.txt"]


def test_expectations_are_not_taken_from_the_dashboard(browser, tmp_path, capsys):
    """A dashboard with other limits than the contract in the repository must fail."""
    other = tmp_path / "other.yaml"
    text = vp.CONTRACT.read_text(encoding="utf-8")
    other.write_text(text.replace("max_speed_pct: 30", "max_speed_pct: 25"), encoding="utf-8")
    assert vp.run(tmp_path / "out", [vp.overview], ["--contract", str(other)]) == 1
    assert "[contract-speed] is `30.0%`" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_success_replaces_the_old_proof(browser, old_proof):
    assert vp.run(old_proof, [overview_only]) == 0
    assert names(old_proof) == ["01_overview.png", "02_mine.png", "PROOF.md", "notes.txt"]
    text = (old_proof / "PROOF.md").read_text(encoding="utf-8")
    assert "[selected] is `Simulator` (found: `Simulator`)" in text
    assert "No real robot arm was used" in text and "mocked SDK" in text
    assert "01_old" not in text


def test_requests_to_other_hosts_are_blocked_and_reported(browser, tmp_path, capsys):
    def outside(p):
        overview_only(p)
        with pytest.raises(Exception, match="ERR_FAILED"):
            p.page.goto("http://blindspot.invalid/")

    assert vp.run(tmp_path, [outside]) == 1
    assert "blindspot.invalid" in capsys.readouterr().err
    assert names(tmp_path) == []


def test_missing_browser_explains_and_removes_the_old_proof(old_proof, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    assert vp.run(old_proof, [overview_only]) == 2
    error = capsys.readouterr().err
    assert 'pip install -e ".[proof]"' in error
    assert "python -m playwright install chromium" in error
    assert names(old_proof) == ["02_mine.png", "notes.txt"]


@pytest.mark.parametrize("when", ["start", "end"])
def test_browser_failure_removes_the_old_proof(old_proof, monkeypatch, capsys, when):
    @contextmanager
    def broken(blocked):
        if when == "start":
            raise RuntimeError("the browser crashed")
        yield None, "1"
        raise RuntimeError("the browser crashed")

    monkeypatch.setattr(vp, "browser_page", broken)
    assert vp.run(old_proof, []) == 1
    assert "the browser crashed" in capsys.readouterr().err
    assert names(old_proof) == ["02_mine.png", "notes.txt"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to delete an open file")
@pytest.mark.parametrize("name", ["01_old.png", "PROOF.md"])
def test_file_open_in_another_program(old_proof, capsys, name):
    with (old_proof / name).open("rb"):
        assert vp.run(old_proof, [overview_only]) == 1
        assert f"{name}" in (error := capsys.readouterr().err)
        assert "open in another program" in error
        text = (old_proof / "PROOF.md").read_text(encoding="utf-8")
        assert "No valid proof" in text and "all passed" not in text
        assert (old_proof / "02_mine.png").exists()
    vp.remove_old(old_proof)  # once it is closed, the next run can clean up
    assert names(old_proof) == ["02_mine.png", "notes.txt"]


def test_proof_file_that_cannot_be_changed_is_called_out(old_proof, monkeypatch, capsys):
    def locked(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "write_text", locked)
    assert vp.run(old_proof, [overview_only]) == 1
    assert "EARLIER run" in capsys.readouterr().err


def test_failed_copy_leaves_no_proof(tmp_path):
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    (work / "01_a.png").write_text("x")
    shots = [vp.Shot("01_a.png", "a", ("x",)), vp.Shot("02_gone.png", "b", ("x",))]
    with pytest.raises(FileNotFoundError):
        vp.publish(work, shots, "text", out)
    assert names(out) == []


def test_a_screenshot_from_someone_else_is_not_overwritten(tmp_path):
    work, out = tmp_path / "work", tmp_path / "out"
    for folder, text in ((work, "new"), (out, "mine")):
        folder.mkdir()
        (folder / "01_a.png").write_text(text)
    with pytest.raises(vp.ProofError, match="was not made by this script"):
        vp.publish(work, [vp.Shot("01_a.png", "a", ("x",))], "text", out)
    assert names(out) == ["01_a.png"] and (out / "01_a.png").read_text() == "mine"


def test_the_proof_extra_installs_what_the_layer_3_tests_need():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    assert "blindspot[piper]" in extras["proof"]
    assert any(need.startswith("piper_sdk") for need in extras["piper"])


def test_the_dev_extra_installs_what_all_tests_the_demo_and_the_metrics_need():
    """Tests whose packages are missing skip, so nothing else would notice."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "blindspot[agent,llm,proof,witness]" in project["optional-dependencies"]["dev"]


def test_a_proof_file_from_someone_else_is_not_deleted(tmp_path):
    (tmp_path / "PROOF.md").write_text("# My own notes")
    with pytest.raises(vp.ProofError, match="not written by this script"):
        vp.remove_old(tmp_path)
    assert names(tmp_path) == ["PROOF.md"]


def test_no_screenshot_without_an_assertion(tmp_path):
    proof = vp.Proof(None, "", tmp_path, None)
    with pytest.raises(vp.ProofError, match="no assertion"):
        proof.shoot("x", "x")
    with pytest.raises(vp.ProofError, match="assertion failed"):
        proof.that("one is two", False, "1")
