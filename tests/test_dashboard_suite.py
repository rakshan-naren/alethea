"""The Tests page counts what pytest reports, and a crash is never "0 failed"."""

import time

import pytest

from blindspot.dashboard import pages
from blindspot.dashboard.session import REPO_ROOT
from blindspot.dashboard.suite import PARTS, PartResult, SuiteRunner, SuiteState, read_report


def run(tmp_path, parts, **kwargs):
    runner = SuiteRunner(parts, tmp_path, **kwargs)
    try:
        assert runner.start()
        deadline = time.monotonic() + 60
        while (state := runner.snapshot()).status == "RUNNING":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        return state
    finally:
        runner.close()


def test_the_listed_files_exist():
    files = [f for _, part in PARTS for f in part]
    assert len(files) == len(set(files)) == 5
    assert all((REPO_ROOT / f).is_file() for f in files)


def test_real_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")  # must not reach the run
    (tmp_path / "test_mixed.py").write_text(
        "import pytest\n"
        "def test_a(): pass\n"
        "def test_b(): pass\n"
        "def test_c(): assert 1 == 2, '<odd> ' + __file__\n"
        "@pytest.mark.skip(reason='not today')\n"
        "def test_d(): pass\n"
        "@pytest.fixture\n"
        "def broken(): raise RuntimeError\n"
        "def test_e(broken): pass\n"
    )
    (tmp_path / "test_crash.py").write_text("import os\ndef test_x(): os._exit(3)\n")
    state = run(tmp_path, (("mixed", ("test_mixed.py",)), ("crash", ("test_crash.py",))))
    mixed, crash = state.parts
    assert (mixed.passed, mixed.failed, mixed.errors, mixed.skipped) == (2, 1, 1, 1)
    assert mixed.status == "FAILED"
    assert crash.status == "DID NOT COMPLETE"
    assert state.status == "DID NOT COMPLETE"
    page = pages.tests(state)
    assert 'data-testid="suite-failed">1<' in page and 'data-testid="suite-total">5<' in page
    assert "exit code 3" in page and "<td>-</td>" in page
    assert "<odd>" not in page and "&lt;odd&gt;" in page


def test_missing_file_and_all_skipped_are_not_a_pass(tmp_path):
    assert run(tmp_path, (("gone", ("test_gone.py",)),)).status == "DID NOT COMPLETE"
    (tmp_path / "test_skip.py").write_text("import pytest\npytest.skip(allow_module_level=True)\n")
    state = run(tmp_path, (("skipped", ("test_skip.py",)),))
    assert state.status != "PASSED"


def test_timeout_and_one_run_at_a_time(tmp_path):
    (tmp_path / "test_slow.py").write_text("import time\ndef test_x(): time.sleep(60)\n")
    parts = (("slow", ("test_slow.py",)),)
    state = run(tmp_path, parts, timeout_s=0.5)
    assert state.status == "DID NOT COMPLETE" and "0.5 s" in state.parts[0].problem

    runner = SuiteRunner(parts, tmp_path)
    assert runner.start()
    assert not runner.start()
    assert "refresh" in pages.tests(runner.snapshot())
    while not runner._processes:
        time.sleep(0.01)
    process = runner._processes[0]
    runner.close()
    assert process.poll() is not None
    assert not runner.start()


@pytest.mark.parametrize("text", [None, "", "<testsuites>", "<testsuites></testsuites>"])
def test_unreadable_or_empty_report(tmp_path, text):
    report = tmp_path / "r.xml"
    if text is not None:
        report.write_text(text)
    result = read_report(PartResult("p", ()), report, 0)
    assert result.status == "DID NOT COMPLETE" and result.problem


def test_page_before_any_run():
    page = pages.tests(SuiteState())
    assert "NOT RUN" in page and "suite-failed" not in page
