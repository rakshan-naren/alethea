# Plan: Layer 4, black-box log

Baseline: Layer 3 committed (`9da461d`), 332 tests passed, ruff clean.

## Files

| File | Change |
|---|---|
| `blindspot/log/blackbox.py` | Canonical serialization, `BlackBoxLog`, `verify`, `to_payload` |
| `blindspot/log/__init__.py`, `__main__.py` | Exports; CLI `python -m blindspot.log verify <path>` |
| `scripts/measure_log_overhead.py` | Append timing (median, p95, max) |
| `tests/test_blackbox_log.py`, `tests/test_log_cli.py` | Tests |

## Design choices

- **Canonical form:** `json.dumps` with sorted keys, no whitespace, UTF-8, NaN and infinity refused.
  Each line on disk must be byte-identical to its canonical form, so whitespace edits and duplicate
  keys are caught too. Only string keys are allowed (JSON would turn `1` into `"1"`). The payload is
  serialized and checked fully before any byte is written.
- **Truncation needs an anchor.** Cutting whole entries off the end leaves a shorter chain that is
  still valid, so the log file alone cannot reveal it. A small sidecar, `<path>.head`, holds the
  entry count and last hash. It is created before the first entry and updated after each append
  (changed while building: overwritten in place and synced on close, see DECISIONS.md).
  - Head ahead of the log: truncated, broken at the first missing index.
  - Log ahead of the head: a crash or power cut before the head caught up; accepted.
  - Head missing on a non-empty log: `verify` says the end is not anchored; resuming is refused.
- **Stated limit:** the hash has no key. Someone who can rewrite the log *and* the head can forge a
  whole new history. `verify(path, expected_head=...)` lets a copy of the last hash kept elsewhere
  catch that. This is documented, not hidden.
- **Failed writes:** cut the file back to its previous size; if that fails, refuse further appends.
- **Writers:** a thread lock, plus an OS lock on `<path>.lock` (released by the OS on a crash). The
  file size is checked before each append, so outside edits are noticed.
- **No automatic repair:** a log that fails verification is evidence. Resuming it is refused.
- **Timestamps:** the log uses its own wall clock (injectable), since simulator timestamps are step
  counts.
- `to_payload` turns `Command`, `Decision` and `RobotState` into plain data and keeps `None`.

## Check order in `verify`

Malformed line, index gap, wrong prev_hash, hash mismatch, then the head comparison. The reported
index is the line position, counted from 0.

## How each criterion is tested

| Criterion | Test |
|---|---|
| Edited payload, deleted, reordered, changed hash, truncated, forged entry | One test each, at first, middle and last positions where that applies, asserting index and reason |
| Truncation | Mid-line, on an entry boundary, and to empty |
| Resume and refusal | Reopen a good log; reopen each kind of broken log |
| Never a half entry | Bad payloads and injected write failures leave the bytes unchanged |
| Overhead under 5 ms | `measure_log_overhead.py`; result reported as measured, even if it misses |
