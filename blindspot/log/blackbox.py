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
- the anchor: a second copy of the head outside the log's folder, written on
  every append. See :func:`default_anchor`.

The anchor only helps if it is somewhere that whoever can rewrite the log cannot
rewrite too: another account, another computer, a write-once share. The default
place is on the same disk. It catches someone who can reach the log's folder
alone, not someone with all rights of the program that writes the log.

What this does NOT protect against:

- The hash has no secret key. Someone who can change the log, its head and its
  anchor can make any consistent change that verifies, from cutting the last
  entries to a complete new history. To catch that, keep the anchor, or a copy of
  :attr:`BlackBoxLog.head` for ``expected_head``, somewhere they cannot reach.
- Entries added after the anchor, by a crash or by somebody, are not a break: the chain
  holds. ``verify`` reports them as ``AnchorState.BEHIND`` and is then not ``anchored``.
  Reopening the log records them in a ``note`` before the anchor moves on, and a gateway
  takes that note for a halt until an operator clears it.
- A deleted anchor cannot be told from one that never existed. ``verify`` reports
  it as missing, and fails if the anchor was asked for by name.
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
    {"command", "block", "hold", "witness_error", "alarm", "decision", "note", "halt_cleared"}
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
BAD_ANCHOR = "bad_anchor"
ANCHOR_MISMATCH = "anchor_mismatch"
ANCHOR_MISSING = "anchor_missing"
NOT_FOUND = "not_found"
UNREADABLE = "unreadable"

ANCHOR_DIR_VARIABLE = "BLINDSPOT_ANCHOR_DIR"


# How long an anchor may stay behind before that counts. An entry that is being written is
# in the log a moment before the anchor has it, and that moment is one sync of the disk.
SETTLE_S = 2.0
_SETTLE_STEP_S = 0.02


class NoAnchorPlaceError(ValueError):
    """The log has no folder around its own where an anchor could go."""


class _DefaultAnchor(Enum):
    DEFAULT_ANCHOR = "default anchor"


DEFAULT_ANCHOR = _DefaultAnchor.DEFAULT_ANCHOR

# Where the anchor is: the default place, a file of your own, or None for no anchor.
Anchor = str | Path | None | _DefaultAnchor


class AnchorState(str, Enum):
    """What :func:`verify` found out about the anchor."""

    MATCHES = "matches"  # it is the head of the whole log
    BEHIND = "behind"  # it is in the log, but entries follow that it does not cover
    WRITING = "writing"  # the same, but it was moving on just now: a writer is at work
    MISSING = "missing"
    WRONG = "wrong"  # damaged, or not in this log
    NOT_CHECKED = "not_checked"  # switched off, or the log was already broken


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

    The anchor outside the log's folder is reported in ``anchor_state``. If it is behind,
    ``anchored`` is False and ``unanchored_entries`` counts the entries after it. If it is
    missing, that shows in ``anchor_state`` only.
    """

    ok: bool
    entries: int
    first_broken_index: int | None
    reason: str | None
    detail: str
    anchored: bool
    unanchored_entries: int | None = None
    head: Head | None = None
    anchor_state: AnchorState = AnchorState.NOT_CHECKED
    anchor_path: Path | None = None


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


def default_anchor(path: str | Path) -> Path:
    """The anchor file of a log if none is named: outside the log's folder.

    In the folder ``BLINDSPOT_ANCHOR_DIR`` if that is set, else in a folder beside the
    log's own. ``logs/run.jsonl`` has ``logs.anchors/run.jsonl.anchor``.
    """
    # The folder is resolved, not the file: a link put in the place of the log must not
    # choose another anchor.
    log = Path(path).parent.resolve() / Path(path).name
    if configured := os.environ.get(ANCHOR_DIR_VARIABLE):
        # Logs from many folders meet there, so the name says which one it is.
        place = hashlib.sha256(os.path.normcase(str(log)).encode("utf-8", "surrogatepass"))
        return Path(configured).resolve() / f"{log.name}-{place.hexdigest()[:16]}.anchor"
    folder = log.parent
    if folder.parent == folder:
        raise NoAnchorPlaceError(f"no folder outside {str(folder)!a}: say where the anchor goes")
    return folder.parent / f"{folder.name}.anchors" / f"{log.name}.anchor"


def _anchor_path(path: Path, anchor: Anchor) -> Path | None:
    if anchor is None:
        return None
    if anchor is DEFAULT_ANCHOR:
        return default_anchor(path)
    assert not isinstance(anchor, _DefaultAnchor)
    place = Path(anchor).resolve()
    log = path.resolve()
    if place in (log, *(_side_path(log, end) for end in (".head", ".lock"))):
        raise ValueError("the anchor must not be one of the log's own files")
    return place


def _read_anchor(place: Path | None) -> bytes | None:
    """None if there is none. An empty one is a crash while it was made, so also none."""
    if place is None:
        return None
    try:
        return place.read_bytes() or None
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


def _check(
    data: bytes, head: Head | None, expected_head: Head | None, outside: Head | None = None
) -> VerifyResult:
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
    if outside is not None:
        found = hashes[outside.count - 1] if 0 < outside.count <= n else GENESIS_HASH
        if outside.count > n or found != outside.hash:
            return dataclasses.replace(
                broken(
                    min(max(outside.count - 1, 0), n),
                    ANCHOR_MISMATCH,
                    f"the anchor records {outside.count} entries with another last hash than "
                    f"this log of {n} entries: the log was rewritten or cut",
                ),
                anchor_state=AnchorState.WRONG,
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


def _past_anchor(result: VerifyResult, covered: int) -> VerifyResult:
    """The same result for a log with entries after its anchor."""
    past = result.entries - covered
    return dataclasses.replace(
        result,
        detail=f"the chain holds, but the last {past} entries (from entry {covered}) are not "
        "covered by the anchor: a crash left them, or somebody added them",
        anchored=False,
        unanchored_entries=max(past, result.unanchored_entries or 0),
        anchor_state=AnchorState.BEHIND,
    )


def verify(
    path: str | Path, expected_head: Head | None = None, anchor: Anchor = DEFAULT_ANCHOR
) -> VerifyResult:
    """Check a log file without changing it. Safe while another process appends.

    Args:
        path: the log file. Its ``.head`` file is used if it is there.
        expected_head: a head copied from this log earlier and kept elsewhere.
            The log may have grown since, but must still contain that entry.
        anchor: the log's anchor file; by default where a log puts it. If that one is
            missing, the result only says so. One given here by name must exist.
            None: do not look for one.

    If the anchor is behind the log, this waits up to ``SETTLE_S`` for a writer to move it.
    """
    for _ in range(_READ_ATTEMPTS):
        result, anchor_raw = _verify_once(path, expected_head, anchor)
        if result.anchor_state is not AnchorState.BEHIND:
            return result
        until = time.monotonic() + SETTLE_S
        while _same_anchor(result.anchor_path, anchor_raw):
            if time.monotonic() >= until:
                return result
            time.sleep(_SETTLE_STEP_S)
    # It moved on each time: whoever writes the anchor is at work.
    return dataclasses.replace(
        result,
        detail="the chain holds and the log is being written right now; its newest entries "
        "had not reached the anchor yet. Check again when nothing is written",
        anchor_state=AnchorState.WRITING,
    )


def _same_anchor(place: Path | None, raw: bytes | None) -> bool:
    try:
        return _read_anchor(place) == raw
    except OSError:
        return True  # nothing shows that it moved on


def _verify_once(
    path: str | Path, expected_head: Head | None, anchor: Anchor
) -> tuple[VerifyResult, bytes | None]:
    """Also returns what the anchor file held."""
    anchor_raw: bytes | None = None
    path = Path(path)
    place: Path | None = None

    def failed(reason: str, detail: str) -> VerifyResult:
        return VerifyResult(False, 0, None, reason, detail, anchored=False, anchor_path=place)

    if expected_head is not None and not _valid_head(expected_head):
        return failed(BAD_HEAD, "the expected head is not a count and a SHA-256 value"), None
    head_raw: bytes | None = None
    data = b""
    settled = False
    try:
        try:
            place = _anchor_path(path, anchor)
        except NoAnchorPlaceError:
            pass  # so there is none; the log itself can still be checked
        for _ in range(_READ_ATTEMPTS):
            # Before the log: an anchor is written after its entry, so it is never ahead.
            anchor_raw = _read_anchor(place)
            head_raw = _read_head(path)
            data = path.read_bytes()
            # An unchanged head and size mean nobody appended between the reads.
            settled = _read_head(path) == head_raw and path.stat().st_size == len(data)
            if settled:
                break
    except FileNotFoundError:
        return failed(NOT_FOUND, f"no log file at {str(path)!a}"), None
    except (OSError, ValueError) as exc:  # ValueError: a null byte in the path
        return failed(UNREADABLE, f"cannot read {str(path)!a} ({type(exc).__name__})"), None

    if not settled:
        # Being appended to right now: ignore a line that is still being written.
        data = data[: data.rfind(b"\n") + 1]
    head = None if head_raw is None else _parse_head(head_raw)
    outside = None if anchor_raw is None else _parse_head(anchor_raw)
    result = dataclasses.replace(_check(data, head, expected_head, outside), anchor_path=place)
    if result.ok and anchor is not None:
        if anchor_raw is not None and outside is None:
            problem = failed(BAD_ANCHOR, f"the anchor {str(place)!a} is damaged")
            state = AnchorState.WRONG
        elif outside is None and anchor is not DEFAULT_ANCHOR:
            problem = failed(ANCHOR_MISSING, f"there is no anchor at {str(place)!a}")
            state = AnchorState.MISSING
        else:
            problem = None
            state = AnchorState.MISSING if outside is None else AnchorState.MATCHES
        result = dataclasses.replace(
            result if problem is None else dataclasses.replace(problem, entries=result.entries),
            anchor_state=state,
        )
    if result.ok and not data and head_raw == b"":
        # Two empty files: a crash while the log was being created. Refusing
        # would make the path unusable although nothing was ever recorded.
        if not result.anchored:
            result = dataclasses.replace(
                result,
                detail="the log and its head file are both empty: creating the log was "
                "interrupted, or both were emptied; the end is not anchored",
            )
    elif result.ok and head_raw is not None and head is None:
        result = dataclasses.replace(
            result,
            ok=False,
            reason=BAD_HEAD,
            detail="the head file is damaged",
            anchored=False,
            unanchored_entries=None,
            head=None,
        )
    if result.ok and outside is not None and outside.count < result.entries:
        result = _past_anchor(result, outside.count)
    return result, anchor_raw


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

    ``anchor`` is where a second copy of the head goes on every append: by default
    :func:`default_anchor`, or a file of your own, or None for none. A log that does not
    contain what its anchor records is refused. If a log with entries has no anchor, one
    is started and a ``note`` says so. If entries follow the anchor, a ``note`` says which.
    """

    def __init__(
        self,
        path: str | Path,
        clock: Callable[[], float] = time.time,
        anchor: Anchor = DEFAULT_ANCHOR,
    ) -> None:
        self.path = Path(path)
        self.anchor_path: Path | None = None
        self._anchor = anchor
        self._clock = clock
        self._mutex = threading.Lock()
        self._fd: int | None = None
        self._head_fd: int | None = None
        self._anchor_fd: int | None = None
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

        self.anchor_path = _anchor_path(self.path, self._anchor)
        anchor_raw = _read_anchor(self.anchor_path)
        outside = None if anchor_raw is None else _parse_head(anchor_raw)
        if anchor_raw is not None and outside is None:
            raise LogIntegrityError(
                f"refusing to continue {str(self.path)!a}: its anchor "
                f"{str(self.anchor_path)!a} is damaged"
            )

        head_raw = _read_head(self.path)
        if self.path.exists():
            # An anchor that is missing is dealt with below.
            # We hold the lock, so nobody is writing and there is nothing to wait for.
            result, _ = _verify_once(
                self.path, None, None if outside is None else self.anchor_path
            )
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
        elif outside is not None and outside.count:
            raise LogIntegrityError(
                f"refusing to start {str(self.path)!a}: its anchor {str(self.anchor_path)!a} "
                f"records {outside.count} entries, but the log is gone"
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
        if self.anchor_path is not None:
            self.anchor_path.parent.mkdir(parents=True, exist_ok=True)
            self._anchor_fd = os.open(self.anchor_path, flags, 0o644)
        if self._head.count == 0:
            # Covers no entries, so it need not wait for the sync below. This
            # keeps the time a new log has an empty head as short as possible.
            self._write_head()
        # Entries must be on disk before a head that covers them. A crashed
        # writer may have left one it never forced to disk.
        os.fsync(self._fd)
        # All that was found goes into one entry, on disk before the head or the anchor moves
        # on. After a crash in between, the next opening finds the same again.
        count = self._head.count
        found: dict[str, Any] = {}
        says: list[str] = []
        if count > covered:
            says.append("resumed with entries the head file did not cover")
            found["first_unanchored_index"] = covered
            found["unanchored_entries"] = count - covered
        if outside is not None and count > outside.count:
            says.append("resumed with entries the anchor did not cover")
            found["first_index_past_anchor"] = outside.count
            found["entries_past_anchor"] = count - outside.count
        if count and self._anchor_fd is not None and outside is None:
            says.append("there was no anchor for these entries; one starts here")
            found["entries_without_anchor"] = count
        if says:
            self._record("note", {"blackbox": "; ".join(says), **found})
        elif count:
            self._write_head()
        # Without this a power cut could leave a new head file empty.
        self._sync_heads()
        _sync_folder(self.path.parent)
        if self.anchor_path is not None:
            _sync_folder(self.anchor_path.parent)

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
        # The anchor comes second and is treated the same way.
        assert self._head_fd is not None
        for fd in (self._head_fd, self._anchor_fd):
            if fd is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                _write_all(fd, _head_bytes(self._head))

    def _sync_heads(self) -> None:
        for fd in (self._head_fd, self._anchor_fd):
            if fd is not None:
                os.fsync(fd)

    def entries(self) -> list[dict[str, Any]]:
        """All entries so far, checked once more against the head this writer holds."""
        with self._mutex:
            if self._head.count == 0:
                return []
            try:
                data = self.path.read_bytes()
            except OSError as exc:
                raise LogWriteError(f"cannot read the log back: {exc.strerror}") from exc
            result = _check(data, None, self._head)
            if not result.ok or result.head != self._head:
                raise LogIntegrityError("the log is not what was written to it")
            return [json.loads(line) for line in data.splitlines()]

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
                self._sync_heads()
        except BaseException as exc:
            self._failure = (
                f"entry {fields['index']} was written but the head file or the anchor was not "
                "updated; reopen the log to continue"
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
        for name in ("_fd", "_head_fd", "_anchor_fd", "_lock_fd"):
            fd = getattr(self, name)
            setattr(self, name, None)
            if fd is not None:
                os.close(fd)

    def close(self) -> None:
        """Release the files and the writer lock. Safe to call twice."""
        with self._mutex:
            try:
                self._sync_heads()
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
