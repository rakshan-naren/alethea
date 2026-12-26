import json
import os
import subprocess
import sys
import threading

import pytest

import blindspot.log.blackbox as bb
from blindspot.core.models import Command, Decision, DecisionType, RobotState
from blindspot.log import (
    EVENT_TYPES,
    GENESIS_HASH,
    BlackBoxLog,
    Head,
    LogError,
    LogIntegrityError,
    LogPayloadError,
    LogWriteError,
    to_payload,
    verify,
)

N = 5


def _clock():
    t = [1000.0]

    def tick():
        t[0] += 0.5
        return t[0]

    return tick


@pytest.fixture
def path(tmp_path):
    return tmp_path / "run.jsonl"


@pytest.fixture
def full(path):
    """A closed, valid log of N entries."""
    with BlackBoxLog(path, clock=_clock()) as log:
        for i in range(N):
            log.append("note", {"i": i, "reading": None, "x": 0.1})
    return path


def _lines(path):
    return path.read_bytes().splitlines(keepends=True)


def _put(path, lines):
    path.write_bytes(b"".join(lines))


def _rewrite(line, rehash=False, **changes):
    """Edit a line but keep it canonical, as a careful attacker would."""
    fields = json.loads(line)
    fields.update(changes)
    if rehash:
        fields["hash"] = bb._entry_hash(fields)
    return bb._canonical(fields) + b"\n"


def _assert_broken(path, index, reason):
    result = verify(path)
    assert (result.ok, result.first_broken_index, result.reason) == (False, index, reason)
    assert not result.anchored
    before = path.read_bytes()
    with pytest.raises(LogIntegrityError):  # and it can never be resumed
        BlackBoxLog(path)
    assert path.read_bytes() == before


# -- normal use -----------------------------------------------------------------


def test_good_log_verifies(full):
    result = verify(full)
    assert result.ok and result.anchored
    assert result.entries == N
    assert result.first_broken_index is None and result.reason is None


def test_entry_format(path):
    with BlackBoxLog(path, clock=lambda: 12.5) as log:
        entry = log.append("block", {"b": None, "a": 0.1, "é": [1, True]})
    line = path.read_bytes()
    assert line == (
        '{"event_type":"block","hash":"' + entry.hash + '","index":0,'
        '"payload":{"a":0.1,"b":null,"é":[1,true]},"prev_hash":"' + "0" * 64 + '",'
        '"timestamp":12.5}\n'
    ).encode()
    # Recompute the hash without the module's own helpers.
    import hashlib

    unhashed = line.decode().replace(f'"hash":"{entry.hash}",', "").strip()
    assert hashlib.sha256(unhashed.encode()).hexdigest() == entry.hash
    assert GENESIS_HASH == "0" * 64


def test_chain_links_and_resume(path):
    with BlackBoxLog(path, clock=_clock()) as log:
        first = log.append("command", {})
    with BlackBoxLog(path, clock=_clock()) as log:
        assert log.head == Head(1, first.hash)
        second = log.append("decision", {})
        assert (second.index, second.prev_hash) == (1, first.hash)
        assert log.head == Head(2, second.hash)
    assert verify(path).entries == 2


def test_same_input_gives_same_bytes(tmp_path):
    payload = {"f": 0.1 + 0.2, "neg": -0.0, "big": 1e300, "none": None, "int": 1, "flt": 1.0}
    files = []
    for name, keys in (("a", list(payload)), ("b", list(reversed(payload)))):
        file = tmp_path / name
        with BlackBoxLog(file, clock=lambda: 1) as log:
            log.append("note", {k: payload[k] for k in keys})
        files.append(file.read_bytes())
    assert files[0] == files[1]
    assert b'"f":0.30000000000000004' in files[0] and b'"none":null' in files[0]
    assert verify(tmp_path / "a").ok


@pytest.mark.parametrize("event_type", sorted(EVENT_TYPES))
def test_every_event_type_accepted(path, event_type):
    with BlackBoxLog(path) as log:
        log.append(event_type, {})
    assert verify(path).ok


def test_event_types_match_spec():
    assert EVENT_TYPES == {
        "command", "block", "hold", "witness_error", "alarm", "decision", "note",
        "halt_cleared",  # Layer 9.1
    }


def test_core_models_are_recorded_with_none_kept(path):
    state = RobotState(
        joint_angles_deg=(1.5, None),
        joint_current_a=(0.0, None),
        joint_temp_c=(None, None),
        angles_valid=(True, False),
        current_valid=(False, False),
        temp_valid=(False, False),
        timestamp=3.0,
    )
    command = Command("move", "home", (1.0, 2.0, 3.0), 5.0, "agent", 0.0)
    with BlackBoxLog(path) as log:
        log.append(
            "decision",
            {
                "state": to_payload(state),
                "command": to_payload(command),
                "decision": to_payload(Decision(DecisionType.HALT, "refused: test")),
            },
        )
    payload = json.loads(path.read_bytes())["payload"]
    assert payload["state"]["joint_angles_deg"] == [1.5, None]
    assert payload["state"]["joint_current_a"] == [0.0, None]
    assert payload["state"]["current_valid"] == [False, False]
    assert payload["command"]["xyz_mm"] == [1.0, 2.0, 3.0]
    assert payload["decision"] == {"decision": "HALT", "reason": "refused: test"}


def test_empty_file_and_empty_log(path):
    path.write_bytes(b"")
    result = verify(path)
    assert result.ok and result.entries == 0 and not result.anchored
    BlackBoxLog(path).close()
    result = verify(path)
    assert result.ok and result.entries == 0 and result.anchored
    with BlackBoxLog(path) as log:
        assert log.append("note", {}).index == 0


def test_missing_file_is_not_ok(path):
    result = verify(path)
    assert not result.ok and result.reason == "not_found"
    assert not path.exists()


def test_fsync_on_every_append(path, monkeypatch):
    with BlackBoxLog(path) as log:
        synced = []
        real = os.fsync
        monkeypatch.setattr(bb.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
        for _ in range(3):
            log.append("note", {})
        assert synced == [log._fd] * 3


# -- tampering ------------------------------------------------------------------


@pytest.mark.parametrize("i", [0, 2, N - 1])
def test_edited_payload(full, i):
    lines = _lines(full)
    lines[i] = _rewrite(lines[i], payload={"i": 99})
    _put(full, lines)
    _assert_broken(full, i, "hash_mismatch")


@pytest.mark.parametrize("change", [{"timestamp": 1.0}, {"event_type": "alarm"}])
def test_edited_other_field(full, change):
    lines = _lines(full)
    lines[2] = _rewrite(lines[2], **change)
    _put(full, lines)
    _assert_broken(full, 2, "hash_mismatch")


@pytest.mark.parametrize("i", [0, 2, N - 1])
def test_changed_hash(full, i):
    lines = _lines(full)
    lines[i] = _rewrite(lines[i], hash="a" * 64)
    _put(full, lines)
    _assert_broken(full, i, "hash_mismatch")


@pytest.mark.parametrize(
    "i, reason", [(0, "index_gap"), (2, "index_gap"), (N - 1, "truncated_file")]
)
def test_deleted_entry(full, i, reason):
    lines = _lines(full)
    del lines[i]
    _put(full, lines)
    _assert_broken(full, i, reason)


@pytest.mark.parametrize("i, j", [(0, 1), (1, 3), (N - 2, N - 1)])
def test_reordered_entries(full, i, j):
    lines = _lines(full)
    lines[i], lines[j] = lines[j], lines[i]
    _put(full, lines)
    _assert_broken(full, i, "index_gap")


def test_reordered_and_renumbered(full):
    lines = _lines(full)
    lines[1], lines[2] = (
        _rewrite(lines[2], rehash=True, index=1),
        _rewrite(lines[1], rehash=True, index=2),
    )
    _put(full, lines)
    _assert_broken(full, 1, "wrong_prev_hash")


def test_duplicated_entry(full):
    lines = _lines(full)
    lines.insert(2, lines[1])
    _put(full, lines)
    _assert_broken(full, 2, "index_gap")


@pytest.mark.parametrize("i", [0, 2, N - 1])
def test_forged_entry_with_own_valid_hash_but_wrong_prev(full, i):
    lines = _lines(full)
    lines[i] = _rewrite(lines[i], rehash=True, payload={"forged": True}, prev_hash="b" * 64)
    _put(full, lines)
    _assert_broken(full, i, "wrong_prev_hash")


def test_edited_and_rehashed_entry_breaks_the_next_link(full):
    # The edited entry is consistent with itself, so the first provable break
    # is the entry after it.
    lines = _lines(full)
    lines[2] = _rewrite(lines[2], rehash=True, payload={"forged": True})
    _put(full, lines)
    _assert_broken(full, 3, "wrong_prev_hash")


def test_last_entry_edited_and_rehashed_is_caught_by_the_head(full):
    lines = _lines(full)
    lines[-1] = _rewrite(lines[-1], rehash=True, payload={"forged": True})
    _put(full, lines)
    _assert_broken(full, N - 1, "head_mismatch")


@pytest.mark.parametrize("keep", [0, 1, N - 1])
def test_truncated_on_an_entry_boundary(full, keep):
    _put(full, _lines(full)[:keep])
    _assert_broken(full, keep, "truncated_file")


@pytest.mark.parametrize("cut", [1, 2, 50])
def test_truncated_part_way_through_a_line(full, cut):
    full.write_bytes(full.read_bytes()[:-cut])
    _assert_broken(full, N - 1, "truncated_file")


def _dup_key(line):
    return line.replace(b'{"event_type"', b'{"event_type":"alarm","event_type"', 1)


@pytest.mark.parametrize(
    "edit",
    [
        lambda line: b"\n",
        lambda line: b"not json\n",
        lambda line: b"\xff\xfe" + line,
        lambda line: b"[1,2]\n",
        lambda line: b"null\n",
        lambda line: line.replace(b":", b": ", 1),
        lambda line: line[:-1] + b"\r\n",
        _dup_key,
        lambda line: _rewrite(line, extra=1),
        lambda line: _rewrite(line, index="2"),
        lambda line: _rewrite(line, index=True),
        lambda line: _rewrite(line, timestamp=None),
        lambda line: _rewrite(line, timestamp=7),
        lambda line: _rewrite(line, event_type="attack"),
        lambda line: _rewrite(line, event_type=["note"]),
        lambda line: _rewrite(line, payload=[]),
        lambda line: _rewrite(line, prev_hash="xyz"),
        lambda line: _rewrite(line, hash=None),
        lambda line: line.replace(b"0.1", b"NaN"),
        lambda line: line.replace(b"0.1", b"1e999"),
        lambda line: line.replace(b"0.1", b"9" * 5000),
        lambda line: line.replace(b"0.1", b"[" * 100_000 + b"]" * 100_000),
        lambda line: line.replace(b"0.1", b"[" * 40 + b"]" * 40),
        lambda line: line.replace(b"0.1", b'"\\ud800"'),
    ],
)
def test_malformed_line_is_reported_not_raised(full, edit):
    lines = _lines(full)
    changed = edit(lines[2])
    assert changed != lines[2]
    lines[2] = changed
    _put(full, lines)
    _assert_broken(full, 2, "malformed_line")


def test_missing_field(full):
    lines = _lines(full)
    fields = json.loads(lines[1])
    del fields["timestamp"]
    lines[1] = bb._canonical(fields) + b"\n"
    _put(full, lines)
    _assert_broken(full, 1, "malformed_line")


# -- the head file --------------------------------------------------------------


def _head_path(path):
    return path.with_name(path.name + ".head")


def test_missing_head_is_reported_and_blocks_resume(full):
    _head_path(full).unlink()
    _put(full, _lines(full)[:3])
    result = verify(full, anchor=None)
    assert result.ok and result.entries == 3
    assert not result.anchored and "not anchored" in result.detail
    with pytest.raises(LogIntegrityError, match="head file is missing"):
        BlackBoxLog(full, anchor=None)


@pytest.mark.parametrize(
    "raw", [b"", b"junk", b"0" * 20 + b" " + b"a" * 64 + b"\n", b"1 " + b"a" * 64 + b"\n"]
)
def test_damaged_head(full, raw):
    _head_path(full).write_bytes(raw)
    _assert_broken(full, None, "bad_head")


def test_log_deleted_but_head_left(full):
    full.unlink()
    assert verify(full).reason == "not_found"
    with pytest.raises(LogIntegrityError, match="log is gone"):
        BlackBoxLog(full)
    assert not full.exists()


def test_head_behind_the_log_is_accepted_and_repaired(full):
    # What a crash or power cut leaves: entries on disk, head not caught up.
    third = json.loads(_lines(full)[2])["hash"]
    _head_path(full).write_bytes(bb._head_bytes(Head(3, third)))
    result = verify(full)
    assert result.ok and result.entries == N and "last 2 entries" in result.detail
    assert not result.anchored and result.unanchored_entries == 2
    with BlackBoxLog(full) as log:
        assert log.head.count == N + 1
    # The gap stays on record after the head has caught up.
    note = json.loads(_lines(full)[N])
    assert note["event_type"] == "note"
    assert note["payload"]["first_unanchored_index"] == 3
    assert note["payload"]["unanchored_entries"] == 2
    result = verify(full)
    assert result.anchored and result.unanchored_entries == 0
    BlackBoxLog(full).close()  # a clean reopen adds nothing
    assert verify(full).entries == N + 1


def test_forged_entry_added_with_the_log_file_alone_is_not_anchored(full):
    # Anyone can compute a valid next entry. Only the head shows it is extra.
    last = json.loads(_lines(full)[-1])
    forged = _rewrite(
        _lines(full)[-1], rehash=True, index=N, prev_hash=last["hash"], payload={"forged": 1}
    )
    _put(full, [*_lines(full), forged])
    result = verify(full)
    assert result.ok and not result.anchored and result.unanchored_entries == 1
    BlackBoxLog(full).close()
    assert json.loads(_lines(full)[-1])["payload"]["first_unanchored_index"] == N


def test_note_is_on_disk_before_the_head_catches_up(full, monkeypatch):
    _head_path(full).write_bytes(bb._head_bytes(Head(0, GENESIS_HASH)))

    def no_head(self):
        raise OSError(5, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(BlackBoxLog, "_write_head", no_head)
        with pytest.raises(LogWriteError):
            BlackBoxLog(full)
    assert "first_unanchored_index" in json.loads(_lines(full)[-1])["payload"]
    assert not verify(full).anchored


def test_expected_head_can_anchor_a_log_ahead_of_its_head(full):
    end = verify(full).head
    _head_path(full).write_bytes(bb._head_bytes(Head(0, GENESIS_HASH)))
    assert verify(full).unanchored_entries == N
    assert verify(full, expected_head=end).anchored


def test_new_head_is_forced_to_disk_on_open(path, monkeypatch):
    # Otherwise a power cut in the first session could leave it empty.
    synced = []
    real = os.fsync

    def fsync(fd):
        synced.append(os.fstat(fd).st_size)
        real(fd)

    monkeypatch.setattr(bb.os, "fsync", fsync)
    log = BlackBoxLog(path)
    head_size = len(bb._head_bytes(log.head))
    assert synced[:2] == [0, head_size]  # the log first, then a complete head
    log.close()


def test_interrupted_creation_is_not_broken_and_can_be_completed(path):
    path.write_bytes(b"")
    _head_path(path).write_bytes(b"")
    result = verify(path)
    assert result.ok and result.entries == 0 and not result.anchored
    assert "interrupted" in result.detail
    # Emptying both files looks the same; only a kept head shows the loss.
    assert verify(path, expected_head=Head(3, "a" * 64)).reason == "truncated_file"
    with BlackBoxLog(path) as log:
        assert log.append("note", {}).index == 0
    assert verify(path).anchored


def test_crash_while_creating_a_log_leaves_a_complete_head(path, monkeypatch):
    def fsync(fd):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(bb.os, "fsync", fsync)
        with pytest.raises(KeyboardInterrupt):
            BlackBoxLog(path)
    assert verify(path).anchored


def test_head_is_forced_to_disk_every_n_entries(path, monkeypatch):
    monkeypatch.setattr(bb, "HEAD_SYNC_EVERY", 3)
    with BlackBoxLog(path) as log:
        head_syncs = []

        def fsync(fd):
            if fd == log._head_fd:
                head_syncs.append(log.head.count)
                assert _head_path(path).read_bytes() == bb._head_bytes(log.head)

        with monkeypatch.context() as patch:
            patch.setattr(bb.os, "fsync", fsync)
            for _ in range(7):
                log.append("note", {})
        assert head_syncs == [3, 6]


def test_failed_periodic_head_sync_is_reported(path, monkeypatch):
    monkeypatch.setattr(bb, "HEAD_SYNC_EVERY", 1)
    log = BlackBoxLog(path)

    def fsync(fd):
        if fd == log._head_fd:
            raise OSError(5, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(bb.os, "fsync", fsync)
        with pytest.raises(LogWriteError, match="was written"):
            log.append("note", {})
    log.close()


def test_known_limit_cut_back_to_an_old_head_needs_expected_head(full):
    # Documented limit: after a power cut the head can be old, and a log cut
    # back to exactly that head looks complete.
    end = verify(full).head
    third = json.loads(_lines(full)[2])["hash"]
    _head_path(full).write_bytes(bb._head_bytes(Head(3, third)))
    _put(full, _lines(full)[:3])
    assert verify(full, anchor=None).anchored
    assert verify(full, expected_head=end).reason == "truncated_file"


@pytest.mark.parametrize("head", [Head(-1, "a" * 64), Head(True, "a" * 64), Head(1, "x")])
def test_invalid_expected_head(full, head):
    result = verify(full, expected_head=head)
    assert not result.ok and result.reason == "bad_head"


def test_negative_expected_head_is_never_a_match(full):
    second_last = json.loads(_lines(full)[-2])["hash"]
    assert not verify(full, expected_head=Head(-1, second_last)).ok


def test_expected_head_catches_a_complete_rewrite(full):
    with BlackBoxLog(full) as log:
        kept = log.head
        log.append("note", {"later": 1})
    assert verify(full, expected_head=kept).ok  # growth is fine

    full.unlink()
    _head_path(full).unlink()
    with BlackBoxLog(full, anchor=None) as log:
        for i in range(N + 1):
            log.append("note", {"fake": i})
    # The documented limit: no key, so without the anchor this passes.
    assert verify(full, anchor=None).ok
    result = verify(full, expected_head=kept)
    assert (result.first_broken_index, result.reason) == (N - 1, "head_mismatch")
    assert verify(full, expected_head=Head(N + 9, "a" * 64)).reason == "truncated_file"


# -- refusing to write ----------------------------------------------------------


def _circular():
    loop = {}
    loop["self"] = loop
    return loop


def _nested(levels):
    value = {}
    for _ in range(levels):
        value = {"a": value}
    return value


@pytest.mark.parametrize(
    "payload",
    [
        {"x": object()},
        {"x": {1, 2}},
        {"x": b"bytes"},
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": [1, {"y": -float("inf")}]},
        {1: "x"},
        {None: "x"},
        {"x": "\ud800"},
        {"\ud800": 1},
        {"x": 2**63},
        {"x": 10**5000},
        {"x": -(2**63) - 1},
        {"x": DecisionType},
        _circular(),
        _nested(100),
        ["not", "a", "dict"],
        None,
        "text",
    ],
)
def test_bad_payload_writes_nothing(path, payload):
    with BlackBoxLog(path) as log:
        log.append("note", {})
        before = path.read_bytes(), _head_path(path).read_bytes()
        with pytest.raises(LogPayloadError):
            log.append("note", payload)
        assert (path.read_bytes(), _head_path(path).read_bytes()) == before
        assert log.append("note", {}).index == 1
    assert verify(path).entries == 2


def test_deepest_accepted_payload_can_be_verified(path):
    levels = next(n for n in range(200) if _refused(path, _nested(n + 1)))
    assert levels > 10
    with BlackBoxLog(path) as log:
        log.append("note", _nested(levels))
    assert verify(path).ok


def _refused(path, payload):
    with BlackBoxLog(path.with_name("probe")) as log:
        try:
            log.append("note", payload)
        except LogPayloadError:
            return True
    return False


def test_extreme_integers_survive(path):
    with BlackBoxLog(path) as log:
        log.append("note", {"hi": 2**63 - 1, "lo": -(2**63)})
    assert verify(path).ok


@pytest.mark.parametrize("event_type", ["", "Command", "attack", None, 1, ["note"]])
def test_unknown_event_type(path, event_type):
    with BlackBoxLog(path) as log:
        with pytest.raises(LogPayloadError):
            log.append(event_type, {})
    assert path.read_bytes() == b""


@pytest.mark.parametrize(
    "now", [float("nan"), float("inf"), None, "1", True, 10**400, pytest.param(10**5000, id="huge")]
)
def test_bad_clock(path, now):
    with BlackBoxLog(path, clock=lambda: now) as log:
        with pytest.raises(LogPayloadError):
            log.append("note", {})
    assert path.read_bytes() == b""


def test_clock_that_raises(path):
    def clock():
        raise RuntimeError("no time source")

    with BlackBoxLog(path, clock=clock) as log:
        with pytest.raises(LogPayloadError, match="clock failed"):
            log.append("note", {})
    assert path.read_bytes() == b""


def test_interrupt_while_updating_counters_cannot_break_the_chain(path):
    class Interrupted(BlackBoxLog):
        armed = False

        def __setattr__(self, name, value):
            if name == "_head" and self.armed:
                self.armed = False
                raise KeyboardInterrupt
            super().__setattr__(name, value)

    with Interrupted(path) as log:
        log.armed = True
        with pytest.raises(KeyboardInterrupt):
            log.append("note", {})
        with pytest.raises(LogIntegrityError):
            log.append("alarm", {})
    result = verify(path)
    assert result.ok and result.entries == 1


def test_closed_log(path):
    log = BlackBoxLog(path)
    log.close()
    log.close()
    with pytest.raises(LogWriteError, match="closed"):
        log.append("note", {})


def test_missing_folder_is_a_clear_error(tmp_path):
    with pytest.raises(LogWriteError):
        BlackBoxLog(tmp_path / "nope" / "run.jsonl")


def test_null_byte_in_path():
    assert verify("a\0b").reason == "unreadable"
    with pytest.raises(LogWriteError):
        BlackBoxLog("a\0b")


def test_unreadable_head_is_a_clear_error(path):
    _head_path(path).mkdir()
    with pytest.raises(LogWriteError):
        BlackBoxLog(path)


def test_failed_sync_on_close_is_reported_and_releases_the_files(path, monkeypatch):
    log = BlackBoxLog(path)
    with monkeypatch.context() as patch:

        def fsync(fd):
            raise OSError(5, "I/O error")

        patch.setattr(bb.os, "fsync", fsync)
        with pytest.raises(LogWriteError, match="head file may not be on disk"):
            log.close()
    BlackBoxLog(path).close()


def test_close_forces_the_head_to_disk(path, monkeypatch):
    log = BlackBoxLog(path)
    synced = []
    monkeypatch.setattr(bb.os, "fsync", synced.append)
    fds = [log._head_fd, log._anchor_fd]
    log.close()
    assert synced == fds


# -- failures while writing -----------------------------------------------------


def _fail_log_write(monkeypatch, log, partial, error):
    real = os.write

    def write(fd, data):
        if fd == log._fd:
            real(fd, bytes(data[:partial]))
            raise error
        return real(fd, data)

    monkeypatch.setattr(bb.os, "write", write)


@pytest.mark.parametrize(
    "error, raised",
    [(OSError(28, "No space left"), LogWriteError), (KeyboardInterrupt(), KeyboardInterrupt)],
)
def test_failed_write_leaves_no_half_entry(path, monkeypatch, error, raised):
    with BlackBoxLog(path) as log:
        log.append("note", {})
        before = path.read_bytes()
        with monkeypatch.context() as patch:
            _fail_log_write(patch, log, 10, error)
            with pytest.raises(raised):
                log.append("note", {"lost": True})
        assert path.read_bytes() == before
        assert log.append("note", {}).index == 1
    assert verify(path).entries == 2


def test_failed_fsync_removes_the_entry(path, monkeypatch):
    with BlackBoxLog(path) as log:
        with monkeypatch.context() as patch:
            calls = []

            def fsync(fd):
                calls.append(fd)
                if len(calls) == 1:
                    raise OSError(5, "I/O error")

            patch.setattr(bb.os, "fsync", fsync)
            with pytest.raises(LogWriteError):
                log.append("note", {})
        assert path.read_bytes() == b""


def test_cut_back_write_is_forced_to_disk(path, monkeypatch):
    with BlackBoxLog(path) as log:
        with monkeypatch.context() as patch:
            _fail_log_write(patch, log, 10, OSError(28, "full"))
            synced = []
            patch.setattr(bb.os, "fsync", lambda fd: synced.append(os.fstat(fd).st_size))
            with pytest.raises(LogWriteError):
                log.append("note", {})
        assert synced == [0]


def test_short_writes_are_continued(path, monkeypatch):
    real = os.write
    monkeypatch.setattr(bb.os, "write", lambda fd, data: real(fd, bytes(data[:7])))
    with BlackBoxLog(path) as log:
        log.append("note", {"text": "x" * 100})
    assert verify(path).anchored


def test_failed_cleanup_blocks_further_appends(path, monkeypatch):
    with BlackBoxLog(path) as log:
        with monkeypatch.context() as patch:
            _fail_log_write(patch, log, 10, OSError(28, "full"))

            def ftruncate(fd, size):
                raise OSError(5, "I/O error")

            patch.setattr(bb.os, "ftruncate", ftruncate)
            with pytest.raises(LogWriteError, match="partial"):
                log.append("note", {})
        with pytest.raises(LogWriteError, match="partial"):
            log.append("note", {})
    _assert_broken(path, 0, "truncated_file")


def test_failed_head_update_is_reported_and_recoverable(path, monkeypatch):
    log = BlackBoxLog(path)
    real = os.write

    def write(fd, data):
        if fd == log._head_fd:
            raise OSError(5, "I/O error")
        return real(fd, data)

    with monkeypatch.context() as patch:
        patch.setattr(bb.os, "write", write)
        with pytest.raises(LogWriteError, match="was written"):
            log.append("note", {})
    with pytest.raises(LogWriteError, match="reopen"):
        log.append("note", {})
    log.close()
    with BlackBoxLog(path) as again:
        # Entry 1 is the automatic note about entry 0.
        assert again.append("note", {}).index == 2
    assert verify(path).entries == 3


# -- several readers and writers ------------------------------------------------


def test_second_writer_refused_until_close(path):
    with BlackBoxLog(path) as log:
        with pytest.raises(LogWriteError, match="already open"):
            BlackBoxLog(path)
        log.append("note", {})  # the first writer is unaffected
    BlackBoxLog(path).close()


def test_second_process_refused(path):
    code = (
        "import sys\nfrom blindspot.log import BlackBoxLog, LogWriteError\n"
        "try:\n    BlackBoxLog(sys.argv[1])\nexcept LogWriteError:\n    sys.exit(7)\n"
    )
    with BlackBoxLog(path):
        assert subprocess.run([sys.executable, "-c", code, str(path)], timeout=60).returncode == 7
    assert subprocess.run([sys.executable, "-c", code, str(path)], timeout=60).returncode == 0


def test_lock_is_released_when_the_writer_dies(path):
    code = (
        "import os, sys\nfrom blindspot.log import BlackBoxLog\n"
        "log = BlackBoxLog(sys.argv[1])\nlog.append('note', {})\nos._exit(3)\n"
    )
    assert subprocess.run([sys.executable, "-c", code, str(path)], timeout=60).returncode == 3
    with BlackBoxLog(path) as log:
        assert log.append("note", {}).index == 1


def test_outside_change_stops_appends(path):
    with BlackBoxLog(path) as log:
        log.append("note", {})
        with open(path, "ab") as other:
            other.write(b"x")
        for expected in (LogIntegrityError, LogWriteError):
            with pytest.raises(expected, match="changed by something else"):
                log.append("note", {})


def test_threads_share_one_log(path):
    with BlackBoxLog(path) as log:
        threads = [
            threading.Thread(target=lambda: [log.append("note", {}) for _ in range(10)])
            for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert verify(path).entries == 40


def test_verify_while_appending(path):
    done = threading.Event()
    with BlackBoxLog(path) as log:

        def write():
            try:
                for _ in range(100):
                    log.append("note", {"text": "x" * 2000})
            finally:
                done.set()

        thread = threading.Thread(target=write)
        thread.start()
        checks = 0
        while not done.is_set() or not checks:
            result = verify(path)
            assert result.ok, result
            checks += 1
        thread.join()
    assert verify(path).entries == 100


def test_line_still_being_written_is_ignored(full, monkeypatch):
    heads = [
        bb._head_bytes(Head(i + 1, json.loads(line)["hash"]))
        for i, line in enumerate(_lines(full))
    ]
    calls = []

    def moving_head(path):  # never the same twice, as if appends never paused
        calls.append(path)
        return heads[len(calls) % 2]

    monkeypatch.setattr(bb, "_read_head", moving_head)
    with open(full, "ab") as other:
        other.write(b'{"event_type":"no')
    result = verify(full)
    assert result.ok and result.entries == N


def test_verify_reads_again_when_the_log_grew_meanwhile(full, monkeypatch):
    lines = _lines(full)
    _put(full, lines[:-1] + [lines[-1][:20]])  # the last line is half written
    old = bb._head_bytes(Head(N - 1, json.loads(lines[-2])["hash"]))
    new = _head_path(full).read_bytes()
    _head_path(full).write_bytes(old)
    real = bb._read_head
    calls = []

    def read_head(path):
        calls.append(path)
        if len(calls) == 2:  # the writer finishes right after the first read
            _put(full, lines)
            _head_path(full).write_bytes(new)
        return real(path)

    monkeypatch.setattr(bb, "_read_head", read_head)
    result = verify(full)
    assert result.anchored and result.entries == N


def test_verify_never_writes(full):
    folder = full.parent
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
    verify(full)
    verify(folder / "other")
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()} == before


def test_errors_share_a_base():
    for error in (LogPayloadError, LogIntegrityError, LogWriteError):
        assert issubclass(error, LogError)
