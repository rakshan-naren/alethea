import subprocess
import sys

import pytest

from blindspot.log import BlackBoxLog
from blindspot.log.__main__ import main


@pytest.fixture
def log_path(tmp_path):
    path = tmp_path / "run.jsonl"
    with BlackBoxLog(path) as log:
        for i in range(3):
            log.append("note", {"i": i})
    return path


def test_ok(log_path, capsys):
    assert main(["verify", str(log_path)]) == 0
    out = capsys.readouterr().out
    assert "OK: 3 entries" in out and "WARNING" not in out


def test_broken_names_index_and_reason(log_path, capsys):
    log_path.write_bytes(log_path.read_bytes().replace(b'"i":1', b'"i":7'))
    assert main(["verify", str(log_path)]) == 1
    assert "BROKEN at entry 1: hash_mismatch" in capsys.readouterr().out


def test_unanchored_warning(log_path, capsys):
    log_path.with_name("run.jsonl.head").unlink()
    assert main(["verify", str(log_path)]) == 0
    assert "WARNING: the end of the log is not anchored" in capsys.readouterr().out


def test_warning_when_log_is_ahead_of_its_head(log_path, capsys):
    log_path.with_name("run.jsonl.head").write_bytes(b"0" * 20 + b" " + b"0" * 64 + b"\n")
    assert main(["verify", str(log_path)]) == 0
    out = capsys.readouterr().out
    assert "last 3 entries" in out and "WARNING: the end of the log is not anchored" in out


def test_head_output_works_with_expected_head(log_path, capsys):
    assert main(["head", str(log_path)]) == 0
    printed = capsys.readouterr().out.strip()
    assert main(["verify", str(log_path), "--expected-head", printed]) == 0
    stored = log_path.with_name("run.jsonl.head").read_text()  # the file's own form
    assert main(["verify", str(log_path), "--expected-head", stored]) == 0


def test_head_warning_stays_off_stdout(log_path, capsys):
    log_path.with_name("run.jsonl.head").unlink()
    assert main(["head", str(log_path)]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("3:") and len(captured.out.splitlines()) == 1
    assert "WARNING" in captured.err


def test_head_refused_for_a_broken_log(log_path, capsys):
    log_path.write_bytes(log_path.read_bytes().replace(b'"i":1', b'"i":7'))
    assert main(["head", str(log_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "BROKEN at entry 1" in captured.err
    assert main(["head", str(log_path.with_name("nope"))]) == 2


def test_missing_file_and_folder(tmp_path, capsys):
    assert main(["verify", str(tmp_path / "nope")]) == 2
    assert "no log file" in capsys.readouterr().err
    assert main(["verify", str(tmp_path)]) == 2


@pytest.mark.parametrize("args", [[], ["verify"], ["verify", "x", "--expected-head", "bad"]])
def test_usage_errors(args):
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2


def test_expected_head(log_path):
    with BlackBoxLog(log_path) as log:
        head = log.head
    assert main(["verify", str(log_path), "--expected-head", f"{head.count}:{head.hash}"]) == 0
    assert main(["verify", str(log_path), "--expected-head", f"{head.count}:{'a' * 64}"]) == 1


def test_runs_as_a_module(log_path):
    run = subprocess.run(
        [sys.executable, "-m", "blindspot.log", "verify", str(log_path)],
        capture_output=True, text=True, timeout=60,
    )
    assert run.returncode == 0 and run.stdout.startswith("OK: 3 entries")
