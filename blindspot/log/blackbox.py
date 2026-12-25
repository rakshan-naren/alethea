"""Layer 4 black-box log: an append-only, hash-chained audit log.

Each line of the log file is one JSON entry holding the SHA-256 of the entry
before it, so changing, removing or reordering any past entry breaks the chain
at a position :func:`verify` can name.

Files, for a log at ``run.jsonl``:

- ``run.jsonl``: the entries, one canonical JSON object per line.
- ``run.jsonl.head``: the entry count and last hash. A chain that has lost its
  last entries is still a valid (shorter) chain, so the log file alone cannot
  show that its end was cut off. The head can, for the entries it covers.
- ``run.jsonl.lock``: held by the one process allowed to append.

What this does NOT protect against:

- The hash has no secret key. Someone who can change both the log and its head
  can make any consistent change that verifies, from cutting the last entries to
  a complete new history. To catch that, keep a copy of
  :attr:`BlackBoxLog.head` somewhere they cannot reach and pass it to
  :func:`verify` as ``expected_head``.
- The head is forced to disk on open, on close and every ``HEAD_SYNC_EVERY``
  entries, not on every append. After a power cut it may be up to that many
  entries behind the log (after a program crash, one
  per crash in a row). Entries past the head
  could be cut off, or forged and added, using the log file alone. If any are
  present, ``verify`` reports ``anchored=False`` and how many, and reopening the
  log records that in a ``note``. If *all* of them were cut off, the log matches
  the old head exactly and ``verify`` reports ``anchored=True``: nothing shows
  the loss unless ``expected_head`` is given.
- An emptied log with an emptied (0-byte) head looks like a log whose creation
  was interrupted, and so does an emptied log whose head was deleted. ``verify``
  passes them with ``anchored=False``, but reopening one starts a fresh log with
  no note; again only ``expected_head`` shows that there were entries.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl

EVENT_TYPES = frozenset(
    {"command", "block", "hold", "witness_error", "alarm", "decision", "note"}
)

# prev_hash of entry 0: there is no earlier entry to point at.
GENESIS_HASH = "0" * 64

# Nesting limit. It keeps "can this be re-read?" independent of how deep the
# Python stack happens to be when the log is written or verified.
MAX_DEPTH = 32

# The head is forced to disk every this many entries. That bounds how many
# entries a power cut can leave uncovered, for about 1% more disk syncs.
HEAD_SYNC_EVERY = 100

_INT_LIMIT = 2**63  # integers must fit in 64 bits, so any JSON reader keeps them
_FIELDS = frozenset({"index", "timestamp", "event_type", "payload", "prev_hash", "hash"})
_HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
_HEAD_RE = re.compile(rb"([0-9]{20}) ([0-9a-f]{64})\n\Z")
_READ_ATTEMPTS = 5

# Reasons reported by verify().
HASH_MISMATCH = "hash_mismatch"
WRONG_PREV_HASH = "wrong_prev_hash"
INDEX_GAP = "index_gap"
MALFORMED_LINE = "malformed_line"
TRUNCATED_FILE = "truncated_file"
HEAD_MISMATCH = "head_mismatch"
BAD_HEAD = "bad_head"
NOT_FOUND = "not_found"
UNREADABLE = "unreadable"


class LogError(Exception):
    """Base class for black-box log errors."""


class LogPayloadError(LogError, ValueError):
    """The entry cannot be recorded faithfully. Nothing was written."""


class LogIntegrityError(LogError):
    """The existing log fails verification, or changed underneath the writer."""


class LogWriteError(LogError):
    """Writing failed, or the log is closed or locked by another writer."""


@dataclass(frozen=True)
class Head:
    """How long the log is and the hash of its last entry."""

    count: int
    hash: str


@dataclass(frozen=True)
class LogEntry:
    """One entry as written."""

    index: int
    timestamp: float
    event_type: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of :func:`verify`.

    ``first_broken_index`` is the position in the file, counted from 0.
    ``entries`` is the number of good entries before any break. ``anchored`` is
    True only when a head confirms the very last entry. When it is False with
    ``ok`` True the chain is intact, but the last ``unanchored_entries`` entries
    could have been added, or later ones removed, without breaking it.
    ``unanchored_entries`` and ``head`` (the end of the log) are None if not ok.
    """

    ok: bool
    entries: int
    first_broken_index: int | None
    reason: str | None
    detail: str
    anchored: bool
    unanchored_entries: int | None = None
    head: Head | None = None


# -- serialization ------------------------------------------------------------


def _plain(value: Any, where: str, depth: int = 0) -> Any:
    """Copy ``value`` into plain JSON types, refusing anything that would change."""
    if depth > MAX_DEPTH:
        raise LogPayloadError(f"{where}: nested deeper than {MAX_DEPTH} levels (or circular)")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = str.__str__(value)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise LogPayloadError(f"{where}: text is not valid Unicode") from None
        return text
    if isinstance(value, int):
        if not -_INT_LIMIT <= value < _INT_LIMIT:
            raise LogPayloadError(f"{where}: integer does not fit in 64 bits")
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise LogPayloadError(f"{where}: {float(value)!r} is not a finite number")
        return float(value)
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise LogPayloadError(f"{where}: key {key!a} is not a string")
            result[_plain(key, f"{where} key")] = _plain(item, f"{where}.{key!a}", depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_plain(item, f"{where}[{i}]", depth + 1) for i, item in enumerate(value)]
    raise LogPayloadError(f"{where}: cannot record a {type(value).__name__}")


def _canonical(fields: dict[str, Any]) -> bytes:
    """Sorted keys, no whitespace, UTF-8. Floats use Python's exact shortest repr."""
    return json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _entry_hash(fields: dict[str, Any]) -> str:
    """SHA-256 over every field except ``hash`` itself."""
    return hashlib.sha256(
        _canonical({k: v for k, v in fields.items() if k != "hash"})
    ).hexdigest()


def to_payload(obj: Any) -> Any:
    """Turn dataclasses such as Command, Decision and RobotState into plain data.

    ``None`` stays ``None``: a missing reading is never turned into a number.
    """
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_payload(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Enum):
        return to_payload(obj.value)
    if isinstance(obj, Mapping):  # including read-only ones
        return {key: to_payload(item) for key, item in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_payload(item) for item in obj]
    return obj


# -- head file ----------------------------------------------------------------


def _side_path(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _head_bytes(head: Head) -> bytes:
    return f"{head.count:020d} {head.hash}\n".encode("ascii")


def _read_head(path: Path) -> bytes | None:
    try:
        return _side_path(path, ".head").read_bytes()
    except FileNotFoundError:
        return None


def _parse_head(raw: bytes) -> Head | None:
    match = _HEAD_RE.match(raw)
    if match is None:
        return None
    head = Head(count=int(match[1]), hash=match[2].decode("ascii"))
    if head.count == 0 and head.hash != GENESIS_HASH:
        return None
    return head


def _valid_head(head: Head) -> bool:
    return (
        type(head.count) is int
        and head.count >= 0
        and isinstance(head.hash, str)
        and _HASH_RE.match(head.hash) is not None
    )


# -- verification -------------------------------------------------------------


def _parse_line(line: bytes) -> tuple[dict[str, Any] | None, str]:
    """Return (fields, "") for a well-formed line, else (None, why not)."""
    try:
        fields = json.loads(line.decode("utf-8"))
        if not isinstance(fields, dict):
            return None, "not a JSON object"
        if fields.keys() != _FIELDS:
            return None, "wrong set of fields"
        if type(fields["index"]) is not int:
            return None, "index is not an integer"
        if type(fields["timestamp"]) is not float:
            return None, "timestamp is not a decimal number"
        if not isinstance(fields["event_type"], str) or fields["event_type"] not in EVENT_TYPES:
            return None, "unknown event_type"
        if not isinstance(fields["payload"], dict):
            return None, "payload is not an object"
        for name in ("prev_hash", "hash"):
            if not isinstance(fields[name], str) or not _HASH_RE.match(fields[name]):
                return None, f"{name} is not a SHA-256 value"
        _plain(fields, "entry")
        if _canonical(fields) != line:
            return None, "not in the form the log writes (spacing, key order or repeated keys)"
    except LogPayloadError as exc:
        return None, str(exc)
    except (ValueError, RecursionError) as exc:
        return None, f"not readable as JSON ({type(exc).__name__})"
    return fields, ""


def _check(data: bytes, head: Head | None, expected_head: Head | None) -> VerifyResult:
    hashes: list[str] = []

    def broken(index: int | None, reason: str, detail: str) -> VerifyResult:
        return VerifyResult(False, len(hashes), index, reason, detail, anchored=False)

    lines = data.split(b"\n")
    tail = lines.pop()  # empty when the file ends with a newline, as it should
    prev = GENESIS_HASH
    for i, line in enumerate(lines):
        fields, why = _parse_line(line)
        if fields is None:
            return broken(i, MALFORMED_LINE, f"entry {i}: {why}")
        if fields["index"] != i:
            return broken(i, INDEX_GAP, f"position {i} holds an entry numbered {fields['index']}")
        if fields["prev_hash"] != prev:
            return broken(i, WRONG_PREV_HASH, f"entry {i} does not follow the entry before it")
        if fields["hash"] != _entry_hash(fields):
            return broken(i, HASH_MISMATCH, f"entry {i} does not match its own hash")
        prev = fields["hash"]
        hashes.append(prev)
    n = len(hashes)
    if tail:
        return broken(n, TRUNCATED_FILE, f"entry {n} is cut off part way")

    for name, anchor in (("head file", head), ("expected head", expected_head)):
        if anchor is None:
            continue
        if anchor.count > n:
            return broken(
                n, TRUNCATED_FILE, f"the {name} records {anchor.count} entries, found {n}"
            )
        at_anchor = hashes[anchor.count - 1] if anchor.count else GENESIS_HASH
        if at_anchor != anchor.hash:
            index = max(anchor.count - 1, 0)
            return broken(
                index,
                HEAD_MISMATCH,
                f"entry {index} is not the one the {name} records; it or an earlier entry "
                "was replaced",
            )
    counts = [anchor.count for anchor in (head, expected_head) if anchor is not None]
    covered = max(counts, default=0)
    anchored = bool(counts) and covered == n
    if anchored:
        detail = "intact"
    elif head is None:
        detail = (
            "the chain is intact, but the head file is missing, so the end is not anchored: "
            f"{n - covered} of {n} entries are not covered"
        )
    else:
        # A crash, a power cut or an append in progress leaves this state too.
        detail = (
            f"the chain is intact, but the end is not anchored: the last {n - covered} "
            f"entries (from entry {covered}) are not covered by a head"
        )
    return VerifyResult(True, n, None, None, detail, anchored, n - covered, Head(n, prev))


def verify(path: str | Path, expected_head: Head | None = None) -> VerifyResult:
    """Check a log file without changing it. Safe while another process appends.

    Args:
        path: the log file. Its ``.head`` file is used if it is there.
        expected_head: a head copied from this log earlier and kept elsewhere.
            The log may have grown since, but must still contain that entry.
    """
    path = Path(path)

    def failed(reason: str, detail: str) -> VerifyResult:
        return VerifyResult(False, 0, None, reason, detail, anchored=False)

    if expected_head is not None and not _valid_head(expected_head):
        return failed(BAD_HEAD, "the expected head is not a count and a SHA-256 value")
    head_raw: bytes | None = None
    data = b""
    settled = False
    try:
        for _ in range(_READ_ATTEMPTS):
            head_raw = _read_head(path)
            data = path.read_bytes()
            # An unchanged head and size mean nobody appended between the reads.
            settled = _read_head(path) == head_raw and path.stat().st_size == len(data)
            if settled:
                break
    except FileNotFoundError:
        return failed(NOT_FOUND, f"no log file at {str(path)!a}")
    except (OSError, ValueError) as exc:  # ValueError: a null byte in the path
        return failed(UNREADABLE, f"cannot read {str(path)!a} ({type(exc).__name__})")

    if not settled:
        # Being appended to right now: ignore a line that is still being written.
        data = data[: data.rfind(b"\n") + 1]
    head = None if head_raw is None else _parse_head(head_raw)
    result = _check(data, head, expected_head)
    if result.ok and not data and head_raw == b"":
        # Two empty files: a crash while the log was being created. Refusing
        # would make the path unusable although nothing was ever recorded.
        if result.anchored:
            return result
        return dataclasses.replace(
            result,
            detail="the log and its head file are both empty: creating the log was "
            "interrupted, or both were emptied; the end is not anchored",
        )
    if result.ok and head_raw is not None and head is None:
        return VerifyResult(
            False, result.entries, None, BAD_HEAD, "the head file is damaged", anchored=False
        )
    return result


# -- writing ------------------------------------------------------------------


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _lock(fd: int) -> None:
    """Take an exclusive lock or raise OSError. The OS drops it if we crash."""
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _sync_folder(folder: Path) -> None:
    """Make new file names survive a power cut. Windows offers no such call."""
    if os.name == "nt":
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class BlackBoxLog:
    """The single writer for one log file. Thread-safe; use as a context manager.

    Opening an existing log verifies it first and refuses to continue one that
    is broken. There is no repair option: a broken log is evidence, so keep it
    and start a new file. If a crash left entries that the head file does not
    cover, opening the log first appends a ``note`` saying which ones.
    """

    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._clock = clock
        self._mutex = threading.Lock()
        self._fd: int | None = None
        self._head_fd: int | None = None
        self._lock_fd: int | None = None
        self._failure: str | None = None
        self._head = Head(0, GENESIS_HASH)
        self._size = 0
        try:
            self._open()
        except (OSError, ValueError) as exc:
            self._close_files()
            if isinstance(exc, LogError):
                raise
            raise LogWriteError(f"cannot open {str(self.path)!a}: {exc}") from exc
        except BaseException:
            self._close_files()
            raise

    def _open(self) -> None:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        lock_path = _side_path(self.path, ".lock")
        self._lock_fd = os.open(lock_path, flags, 0o644)
        try:
            _lock(self._lock_fd)
        except OSError as exc:
            raise LogWriteError(f"{str(self.path)!a} is already open for writing") from exc

        head_raw = _read_head(self.path)
        if self.path.exists():
            result = verify(self.path)
            if not result.ok:
                raise LogIntegrityError(
                    f"refusing to continue {str(self.path)!a}: {result.reason} at entry "
                    f"{result.first_broken_index}: {result.detail}"
                )
            if result.entries and head_raw is None:
                raise LogIntegrityError(
                    f"refusing to continue {str(self.path)!a}: its head file is missing, so "
                    "entries may have been removed from the end"
                )
        elif head_raw is not None and _parse_head(head_raw) != self._head:
            raise LogIntegrityError(
                f"refusing to start {str(self.path)!a}: its head file exists but the log is gone"
            )

        old_head = None if head_raw is None else _parse_head(head_raw)
        covered = 0 if old_head is None else old_head.count

        self._fd = os.open(self.path, flags | os.O_APPEND, 0o644)
        data = self.path.read_bytes()
        if data:
            last = json.loads(data[data.rfind(b"\n", 0, -1) + 1 :])
            self._head = Head(last["index"] + 1, last["hash"])
        self._size = len(data)
        self._head_fd = os.open(_side_path(self.path, ".head"), flags, 0o644)
        if self._head.count == 0:
            # Covers no entries, so it need not wait for the sync below. This
            # keeps the time a new log has an empty head as short as possible.
            self._write_head()
        # Entries must be on disk before a head that covers them. A crashed
        # writer may have left one it never forced to disk.
        os.fsync(self._fd)
        if self._head.count > covered:
            # Recorded before the head catches up, so a crash here cannot hide it.
            self._record(
                "note",
                {
                    "blackbox": "resumed with entries the head file did not cover",
                    "first_unanchored_index": covered,
                    "unanchored_entries": self._head.count - covered,
                },
            )
        elif self._head.count:
            self._write_head()
        # Without this a power cut could leave a new head file empty.
        os.fsync(self._head_fd)
        _sync_folder(self.path.parent)

    @property
    def head(self) -> Head:
        """Entry count and last hash. Copy it elsewhere to detect a full rewrite."""
        return self._head

    def _write_head(self) -> None:
        # Overwritten in place: it is always the same length and far smaller
        # than a disk sector. Renaming a new file over it fails on Windows while
        # a reader has it open. It is not forced to disk on every append (that
        # would double the cost), only on open, on close and every
        # HEAD_SYNC_EVERY entries. After a power cut it may lag behind the log
        # but is never ahead, because the entry itself is already on disk.
        assert self._head_fd is not None
        os.lseek(self._head_fd, 0, os.SEEK_SET)
        _write_all(self._head_fd, _head_bytes(self._head))

    def append(self, event_type: str, payload: dict[str, Any]) -> LogEntry:
        """Write one entry and return it once it is on disk.

        Raises:
            LogPayloadError: the entry cannot be recorded exactly; nothing written.
            LogWriteError: the log is closed, or the disk write failed.
            LogIntegrityError: something else changed the file.
        """
        if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
            raise LogPayloadError(
                f"event_type must be one of {sorted(EVENT_TYPES)}, got {event_type!a}"
            )
        if not isinstance(payload, dict):
            raise LogPayloadError(f"payload must be a dict, got {type(payload).__name__}")
        # One level is spent on the entry that wraps the payload.
        plain = _plain(payload, "payload", depth=1)

        with self._mutex:
            if self._failure is not None:
                raise LogWriteError(self._failure)
            if self._fd is None:
                raise LogWriteError("the log is closed")
            return self._record(event_type, plain)

    def _record(self, event_type: str, plain: dict[str, Any]) -> LogEntry:
        """Write one checked entry, then the head. The caller holds the lock."""
        try:
            now = self._clock()
        except Exception as exc:
            raise LogPayloadError(f"the clock failed ({type(exc).__name__})") from exc
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            raise LogPayloadError(f"clock returned a {type(now).__name__}, not a number")
        try:
            timestamp = float(now)
        except OverflowError:
            timestamp = math.inf
        if not math.isfinite(timestamp):
            raise LogPayloadError("clock did not return a finite number")
        fields: dict[str, Any] = {
            "index": self._head.count,
            "timestamp": timestamp,
            "event_type": str.__str__(event_type),
            "payload": plain,
            "prev_hash": self._head.hash,
        }
        fields["hash"] = _entry_hash(fields)
        line = _canonical(fields) + b"\n"

        self._check_untouched()
        self._write_line(line)
        # The entry is on disk from here on, whatever happens to the head.
        # _head goes first: if Ctrl+C lands in between, the size no longer matches
        # and the next append is refused instead of reusing this index.
        self._head = Head(fields["index"] + 1, fields["hash"])
        self._size += len(line)
        try:
            self._write_head()
            if self._head.count % HEAD_SYNC_EVERY == 0:
                assert self._head_fd is not None
                os.fsync(self._head_fd)
        except BaseException as exc:
            self._failure = (
                f"entry {fields['index']} was written but the head file was not updated; "
                "reopen the log to continue"
            )
            if isinstance(exc, OSError):
                raise LogWriteError(self._failure) from exc
            raise
        return LogEntry(**fields)

    def _check_untouched(self) -> None:
        assert self._fd is not None
        ours = os.fstat(self._fd)
        same_file = True
        if os.name != "nt":  # Windows does not let an open log be replaced
            try:
                same_file = os.path.samestat(ours, os.stat(self.path))
            except FileNotFoundError:
                same_file = False
        if not same_file or ours.st_size != self._size:
            self._failure = "the log file was changed by something else; refusing to append"
            raise LogIntegrityError(self._failure)

    def _write_line(self, line: bytes) -> None:
        assert self._fd is not None
        try:
            _write_all(self._fd, line)
            os.fsync(self._fd)
        except BaseException as exc:
            try:
                os.ftruncate(self._fd, self._size)
                os.fsync(self._fd)
            except OSError:
                self._failure = "a failed write may have left a partial entry; refusing to append"
            if isinstance(exc, OSError):
                raise LogWriteError(
                    self._failure or f"write failed, nothing was recorded: {exc.strerror}"
                ) from exc
            raise

    def _close_files(self) -> None:
        # The lock goes last, so nobody else can write while files are open.
        for name in ("_fd", "_head_fd", "_lock_fd"):
            fd = getattr(self, name)
            setattr(self, name, None)
            if fd is not None:
                os.close(fd)

    def close(self) -> None:
        """Release the files and the writer lock. Safe to call twice."""
        with self._mutex:
            try:
                if self._head_fd is not None:
                    os.fsync(self._head_fd)
            except OSError as exc:
                raise LogWriteError(
                    f"the log is closed, but its head file may not be on disk: {exc.strerror}"
                ) from exc
            finally:
                self._close_files()

    def __enter__(self) -> BlackBoxLog:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
