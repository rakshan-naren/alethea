"""The anchor: a copy of the log's head outside the log's folder."""

import json
import os
import threading

import pytest

import blindspot.log.blackbox as bb
from blindspot.log import (
    AnchorState,
    BlackBoxLog,
    LogIntegrityError,
    LogWriteError,
    default_anchor,
    verify,
)
from blindspot.log.__main__ import main


@pytest.fixture
def path(tmp_path):
    (tmp_path / "logs").mkdir()
    return tmp_path / "logs" / "run.jsonl"


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr(bb, "SETTLE_S", 0.3)


def write(path, n=4, **options):
    with BlackBoxLog(path, **options) as log:
        for i in range(n):
            log.append("note", {"i": i})


def head_file(path):
    return path.with_name(path.name + ".head")


def forge(path, **changes):
    """Change entry 1 and rebuild every later hash and the head: consistent in itself."""
    entries = [json.loads(line) for line in path.read_bytes().splitlines()]
    entries[1]["payload"] = {"i": 99}
    prev, lines = bb.GENESIS_HASH, []
    for entry in entries:
        entry["prev_hash"] = prev
        entry["hash"] = prev = bb._entry_hash(entry)
        lines.append(bb._canonical(entry) + b"\n")
    path.write_bytes(b"".join(lines))
    head_file(path).write_bytes(bb._head_bytes(bb.Head(len(lines), prev)))


def payloads(path):
    return [json.loads(line)["payload"] for line in path.read_bytes().splitlines()]


def add(path, event, payload, head=True):
    """What somebody who can write to the log's folder can add: correct in itself."""
    last = json.loads(path.read_bytes().splitlines()[-1])
    entry = {
        "index": last["index"] + 1,
        "timestamp": last["timestamp"],
        "event_type": event,
        "payload": payload,
        "prev_hash": last["hash"],
    }
    entry["hash"] = bb._entry_hash(entry)
    with path.open("ab") as file:
        file.write(bb._canonical(entry) + b"\n")
    if head:
        head_file(path).write_bytes(bb._head_bytes(bb.Head(entry["index"] + 1, entry["hash"])))


def test_the_default_place_is_outside_the_folder_of_the_log(path, tmp_path, monkeypatch):
    monkeypatch.delenv(bb.ANCHOR_DIR_VARIABLE, raising=False)
    place = default_anchor(path)
    assert place == tmp_path.resolve() / "logs.anchors" / "run.jsonl.anchor"
    assert path.parent.resolve() not in place.parents
    write(path)
    assert place.read_bytes() == head_file(path).read_bytes()


def test_the_anchor_is_written_on_each_append(path, tmp_path):
    place = tmp_path / "far" / "away.anchor"
    with BlackBoxLog(path, anchor=place) as log:
        for i in range(3):
            log.append("note", {"i": i})
            assert place.read_bytes() == bb._head_bytes(log.head)


def test_the_folder_can_be_set_by_the_environment(path, tmp_path, monkeypatch):
    monkeypatch.setenv(bb.ANCHOR_DIR_VARIABLE, str(tmp_path / "anchors"))
    other = tmp_path / "other" / "run.jsonl"
    other.parent.mkdir()
    for log in (path, other):  # the same name in two folders
        write(log)
        assert verify(log).anchor_state is AnchorState.MATCHES
    assert len(list((tmp_path / "anchors").iterdir())) == 2


def test_tampering_with_the_log_and_its_head_is_caught(path):
    write(path)
    forge(path)
    assert verify(path, anchor=None).ok and verify(path, anchor=None).anchored
    result = verify(path)
    assert not result.ok and result.reason == "anchor_mismatch"
    assert result.anchor_state is AnchorState.WRONG
    with pytest.raises(LogIntegrityError, match="anchor_mismatch"):
        BlackBoxLog(path)


def test_cutting_the_log_and_its_head_is_caught(path):
    write(path)
    lines = path.read_bytes().splitlines(keepends=True)[:2]
    path.write_bytes(b"".join(lines))
    head_file(path).write_bytes(bb._head_bytes(bb.Head(2, json.loads(lines[-1])["hash"])))
    assert verify(path, anchor=None).anchored
    assert verify(path).reason == "anchor_mismatch"


@pytest.mark.parametrize("empty", [True, False])
def test_a_log_emptied_or_deleted_with_its_head_is_not_started_again(path, empty):
    write(path)
    for file in (path, head_file(path)):
        file.write_bytes(b"") if empty else file.unlink()
    with pytest.raises(LogIntegrityError):
        BlackBoxLog(path)
    assert verify(path).reason == ("anchor_mismatch" if empty else "not_found")


def test_a_crash_before_the_anchor_was_written_is_accepted_and_repaired(path):
    write(path)
    place = default_anchor(path)
    third = json.loads(path.read_bytes().splitlines()[2])["hash"]
    place.write_bytes(bb._head_bytes(bb.Head(3, third)))
    result = verify(path)
    assert result.ok and result.anchor_state is AnchorState.BEHIND
    write(path, 0)
    result = verify(path)
    assert result.anchor_state is AnchorState.MATCHES and result.entries == 5
    note = payloads(path)[-1]
    assert (note["first_index_past_anchor"], note["entries_past_anchor"]) == (3, 1)
    write(path, 0)
    assert verify(path).entries == 5  # noted once


@pytest.mark.parametrize("head", [True, False])
def test_added_entries_are_reported_and_noted_before_the_anchor_moves(path, head, capsys):
    write(path)
    add(path, "note", {"forged": 1}, head)
    add(path, "note", {"forged": 2}, head)
    result = verify(path)
    assert result.anchor_state is AnchorState.BEHIND and not result.anchored
    assert result.unanchored_entries == 2 and "intact" not in result.detail
    assert "last 2 entries (from entry 4)" in result.detail
    assert main(["verify", str(path)]) == 3
    out = capsys.readouterr().out
    assert "WARNING" in out and "last 2 entries (from entry 4)" in out and "OK" not in out
    assert main(["head", str(path)]) == 3
    assert capsys.readouterr().out == ""  # no hash of theirs to keep as the good one
    write(path, 0)
    note = payloads(path)[-1]
    assert (note["first_index_past_anchor"], note["entries_past_anchor"]) == (4, 2)
    assert ("unanchored_entries" in note) is not head


@pytest.mark.parametrize("anchor", ["behind", "missing"])
def test_a_crash_while_the_finding_is_noted_does_not_lose_it(path, anchor, monkeypatch):
    write(path)
    add(path, "note", {"forged": 1}, head=False)
    if anchor == "missing":
        default_anchor(path).unlink()
    key = "entries_past_anchor" if anchor == "behind" else "entries_without_anchor"
    real = os.write

    class Crash(BaseException):
        pass

    for stop_at in (1, 2, 3):  # at the entry, at the head, at the anchor
        writes = []

        def write_file(fd, data, stop_at=stop_at, writes=writes):
            writes.append(fd)
            if len(writes) == stop_at:
                raise Crash
            return real(fd, data)

        with monkeypatch.context() as patch:
            patch.setattr(bb.os, "write", write_file)
            with pytest.raises(Crash):
                BlackBoxLog(path)
    write(path, 0)
    assert payloads(path)[-1][key] >= 1


def test_checking_a_log_that_is_being_written_gives_no_false_alarm(path, monkeypatch):
    monkeypatch.setattr(bb, "SETTLE_S", 30.0)  # so a slow disk cannot fail the test
    with BlackBoxLog(path) as log:
        log.append("note", {})
        writer = threading.Thread(target=lambda: [log.append("note", {}) for _ in range(500)])
        writer.start()
        states = set()
        while writer.is_alive():
            states.add(verify(path).anchor_state)
        writer.join()
    assert states and states <= {AnchorState.MATCHES, AnchorState.WRITING}
    assert verify(path).anchor_state is AnchorState.MATCHES


def test_a_log_that_never_rests_is_called_being_written(path, monkeypatch, capsys):
    write(path)
    real, counts = bb._read_anchor, iter([1, 2, 3, 1, 2, 3] * 9)

    def moving(place):
        count = next(counts)
        entry = json.loads(path.read_bytes().splitlines()[count - 1])
        return bb._head_bytes(bb.Head(count, entry["hash"]))

    monkeypatch.setattr(bb, "_read_anchor", moving)
    result = verify(path)
    assert result.ok and result.anchor_state is AnchorState.WRITING and not result.anchored
    assert main(["verify", str(path)]) == 0
    assert "being written right now" in capsys.readouterr().out
    monkeypatch.setattr(bb, "_read_anchor", real)


def test_an_entry_on_its_way_to_the_anchor_is_waited_for(path, monkeypatch):
    monkeypatch.setattr(bb, "SETTLE_S", 30.0)
    write(path)
    place = default_anchor(path)
    new = place.read_bytes()
    third = json.loads(path.read_bytes().splitlines()[2])["hash"]
    place.write_bytes(bb._head_bytes(bb.Head(3, third)))
    monkeypatch.setattr(bb.time, "sleep", lambda seconds: place.write_bytes(new))
    assert verify(path).anchor_state is AnchorState.MATCHES


def test_a_link_in_the_place_of_the_log_does_not_choose_another_anchor(path, tmp_path):
    write(path)
    other = tmp_path / "attacker" / "other.jsonl"
    other.parent.mkdir()
    write(other)
    place = default_anchor(path)
    path.unlink()
    try:
        path.symlink_to(other)
    except OSError:
        pytest.skip("links need more rights here")
    assert default_anchor(path) == place and verify(path).reason == "anchor_mismatch"


def test_a_copy_of_a_log_in_another_folder_shows_that_it_has_no_anchor(path, tmp_path):
    write(path)
    copy = tmp_path / "elsewhere" / "run.jsonl"
    copy.parent.mkdir()
    copy.write_bytes(path.read_bytes())
    head_file(copy).write_bytes(head_file(path).read_bytes())
    assert verify(copy).anchor_state is AnchorState.MISSING
    write(copy, 0)
    assert payloads(copy)[-1]["entries_without_anchor"] == 4


def test_a_log_without_a_default_place_can_still_be_checked(path, monkeypatch, capsys):
    """Such as one directly in the root folder of a drive."""
    write(path)
    monkeypatch.setattr(bb, "default_anchor", lambda path: _raise(bb.NoAnchorPlaceError("none")))
    result = verify(path)
    assert result.ok and result.anchor_state is AnchorState.MISSING
    assert main(["verify", str(path)]) == 0
    assert "WARNING: no anchor at the default place" in capsys.readouterr().out
    with pytest.raises(LogWriteError, match="none"):
        BlackBoxLog(path)


def _raise(error):
    raise error


def test_the_root_folder_has_no_default_place(tmp_path, monkeypatch):
    monkeypatch.delenv(bb.ANCHOR_DIR_VARIABLE, raising=False)
    with pytest.raises(ValueError, match="say where the anchor goes"):
        default_anchor(tmp_path.anchor + "x.jsonl")


def test_a_missing_anchor_is_reported_and_starting_one_is_noted(path):
    write(path, anchor=None)
    result = verify(path)
    assert result.ok and result.anchor_state is AnchorState.MISSING
    result = verify(path, anchor=default_anchor(path))  # asked for by name
    assert not result.ok and result.reason == "anchor_missing"
    write(path, 0)
    last = json.loads(path.read_bytes().splitlines()[-1])["payload"]
    assert last["entries_without_anchor"] == 4
    assert verify(path).anchor_state is AnchorState.MATCHES


@pytest.mark.parametrize("raw", [b"junk", b"0" * 20 + b" " + b"a" * 64 + b"\n"])
def test_a_damaged_anchor_fails(path, raw):
    write(path)
    default_anchor(path).write_bytes(raw)
    result = verify(path)
    assert not result.ok and result.reason == "bad_anchor"
    with pytest.raises(LogIntegrityError, match="damaged"):
        BlackBoxLog(path)


@pytest.mark.parametrize("end", ["", ".head", ".lock"])
def test_the_anchor_cannot_be_one_of_the_logs_own_files(path, end):
    own = path.with_name(path.name + end)
    with pytest.raises(LogWriteError, match="own files"):
        BlackBoxLog(path, anchor=own)


def test_a_log_whose_anchor_cannot_be_written_stops(path, monkeypatch):
    real = os.write
    with BlackBoxLog(path) as log:
        log.append("note", {})

        def write_file(fd, data):
            if fd == log._anchor_fd:
                raise OSError(28, "No space left")
            return real(fd, data)

        with monkeypatch.context() as patch:
            patch.setattr(bb.os, "write", write_file)
            with pytest.raises(LogWriteError, match="anchor"):
                log.append("note", {})
        with pytest.raises(LogWriteError):
            log.append("note", {})
    assert verify(path).anchor_state is AnchorState.BEHIND


def test_entries_gives_back_what_was_written_and_checks_it(path):
    with BlackBoxLog(path) as log:
        assert log.entries() == []
        log.append("note", {"i": 1, "nothing": None})
        assert [e["payload"] for e in log.entries()] == [{"i": 1, "nothing": None}]
        monkey = path.read_bytes().replace(b'"i":1', b'"i":2')
        log.path = path.with_name("changed")
        log.path.write_bytes(monkey)
        with pytest.raises(LogIntegrityError):
            log.entries()


def test_verify_on_the_command_line_reports_the_anchor(path, tmp_path, capsys):
    write(path)
    assert main(["verify", str(path)]) == 0
    assert "anchored head matches" in capsys.readouterr().out
    assert main(["head", str(path)]) == 0
    assert capsys.readouterr().out.count("\n") == 1  # the rest is not on standard output
    assert main(["verify", str(path), "--anchor", str(tmp_path / "none")]) == 1
    capsys.readouterr()
    kept = default_anchor(path).read_bytes()
    default_anchor(path).unlink()
    assert main(["verify", str(path)]) == 0
    assert "WARNING: no anchor" in capsys.readouterr().out
    default_anchor(path).write_bytes(kept)
    forge(path)
    assert main(["verify", str(path)]) == 1
    assert "anchor_mismatch" in capsys.readouterr().out
