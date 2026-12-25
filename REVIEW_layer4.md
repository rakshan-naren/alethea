# Review: Layer 4, black-box log

Independent review of the uncommitted Layer 4 work. No code was changed.

**Result: 0 high, 2 medium, 3 low.**

- pytest: 464 passed, 0 failed (14 virtual-bus, 318 other earlier-layer, 132 new log tests). Python 3.12.10, Windows 11.
- ruff: all checks passed.

## Medium

### R4-M1: a power cut in a log's first session can make an intact log look tampered with
`blindspot/log/blackbox.py:424-425` (head created, never synced), `:338-341` (`bad_head`), `:539-542` (only fsync of the head)

The head file is created when the log is opened but is not forced to disk until `close()`. DECISIONS.md
says the head can "lag" after a power cut and that this is accepted. That holds only if an older head
is already on disk. In the first session there is none, so a power cut can leave the new file empty or
full of zero bytes.

- **Scenario:** a robot starts a new log, records 500 fsynced entries, and loses power. The `.head`
  file comes back with 0 bytes. `verify` returns `ok=False, bad_head`, the CLI exits 1 with "BROKEN",
  and the log can never be resumed, although every entry is intact.
- **Evidence:** I put a 0-byte head and an 86-byte zero-filled head next to a good 6-entry log. Both
  gave `bad_head`, and resuming was refused. I did not cut the power for real; that the file can come
  back this way follows from it never being synced.
- **Fix:** fsync the head once in `_open`, after `_write_head()`. This adds nothing per append. In the
  same place, fsync the log before writing the head (a resumed log may end in an entry whose fsync
  never ran), and on POSIX fsync the folder so the new files' names survive too.

### R4-M2: `anchored=True` is reported when the end of the log was not confirmed
`blindspot/log/blackbox.py:292`; contradicts the docstring at `:112-114`. CLI: `blindspot/log/__main__.py:45-46`

The docstring says `anchored` is True "only when the END of the log was confirmed". The code sets it
whenever a head file exists, even if the log runs past that head. Entries after the head are exactly
the ones that can be cut or added without being noticed.

- **Scenario A, cut:** a 6-entry log whose head records 2 entries, as after a power cut, is cut to 3
  entries. Result: `ok=True, anchored=True`, exit code 0, no WARNING.
- **Scenario B, forged entry:** using only the log file, someone adds an entry with a correct
  `prev_hash` and hash. Result: `ok=True, anchored=True`. Reopening the log then writes the forged
  entry into the head, and from then on `verify` says just "intact".
- **What is already honest:** `detail` says the last N entries are not in the head file, and DECISIONS.md
  states that a log ahead of its head is accepted and that a cut there goes unnoticed. It does not
  state that a forged entry can be added this way. The flag that callers and later layers will test is
  wrong in both cases.
- **Fix:** set `anchored` only if the head file or `expected_head` has `count == n`. Print the CLI
  warning for this case with wording that fits it (it now says "no head file"). `_open` uses `anchored` to detect a missing head,
  so it needs its own check for that, otherwise crash recovery would be refused. Consider recording a
  `note` entry on resume when the log was ahead of its head, so the event is not lost. Add the
  forged-entry case to DECISIONS.md.

## Low

### R4-L1: some inputs raise raw exceptions instead of a result or a `LogError`
All reproduced; none loses or corrupts an entry.

| Call | Raises | Where |
|---|---|---|
| `verify("a\0b")` | `ValueError` | `blackbox.py:322` |
| `verify(empty_log, expected_head=Head(-1, ...))` | `IndexError` | `blackbox.py:283` |
| `BlackBoxLog(p)` when `p.head` cannot be read (tested with a folder) | `PermissionError` | `blackbox.py:399` |
| `append` when the clock returns `10**400` | `OverflowError` | `blackbox.py:470` |
| `close()` when fsync fails (files are still released) | `OSError` | `blackbox.py:542` |

On a non-empty log, `Head(-1, <hash of the second-last entry>)` is even accepted as a match. The CLI
cannot pass a negative count or a null byte, so it is not affected by the first two.

**Fix:** reject `count < 0` in `_check`, catch `ValueError` in `verify`, and wrap the others in the
matching `LogError`.

### R4-L2: the saved head cannot be used with `--expected-head` as it is stored
`blindspot/log/__main__.py:16`, `blackbox.py:199`

The head file holds a 20-digit count, a space and the hash. The CLI wants `COUNT:HASH` with at most 18
digits, so the file's content is refused even after the space is changed to a colon (exit 2, reproduced).
No command prints the head in the accepted form either. This is the only defence against a full
rewrite, so it should be easy to use.

**Fix:** accept 20 digits and either separator, and print `COUNT:HASH` on a successful `verify`.

### R4-L3: five behaviours can be removed without failing a test
I made 13 one-line changes, each in a copy outside the repo. The new tests caught 8. These 5 passed all 132:

| Removed behaviour | Line |
|---|---|
| Syncing the head on close | `blackbox.py:542` |
| Syncing after a failed write is cut back | `:520` |
| Continuing after a short `os.write` | `:350-351` |
| Ignoring a half-written last line while the log is being appended to | `:335` |
| Re-reading when the log changed during the read | `:321` |

The code itself is right in these places; for example, forcing 7-byte writes still gave a valid log.
The first matters most, since DECISIONS.md relies on it.

**Fix:** add a test for each by faking `os.fsync`, `os.write` and the file reads.

## Is "head synced only on close" acceptable?

Yes, once R4-M1 is fixed. DECISIONS.md states the choice and its cost. The module docstring
(`blackbox.py:10-12`) does not: it says the head can show a cut-off end, with no exception.

- **Program crash:** the head is written after every entry, so it trails by at most one. I killed 20
  writers mid-run: all 20 logs verified, 18 were one entry ahead of the head and 2 were level.
- **Power cut:** everything since the last close can be ahead of the head, so for a long session that
  is the whole session. Syncing the head every N entries or seconds would limit this cheaply.

## What held up

- **Truncation:** cut at all 1,632 byte offsets of a 6-entry log; every cut gave `truncated_file` with
  the right index.
- **Byte edits:** 6,522 single-byte changes; all caught, all at the right index, no crashes.
- **Insertions:** 8,165 (space, newline, carriage return, digit, BOM at every offset); all caught.
- **Rewritten forms:** unicode escapes, `0.10`, `1e-1`, `0.0` for `-0.0`, `1.0` for `1`, CRLF, UTF-16 and
  a blank last line; all caught. Deleted, reordered and duplicated entries and repeated keys are
  covered by the repo's own tests, which pass.
- **Head file:** every truncation and every one-bit change of it was caught.
- **Rewriting everything from entry 2 on:** caught, but reported at the last anchored entry (5), not 2.
  The chain cannot tell where it began, and the message says "it or an earlier entry".
- **Writers:** opening through a hard link and replacing an open log (Windows) were refused. A same-size
  edit during writing was found by `verify`, as documented.
- **Concurrency:** three threads wrote 12,390 entries while `verify` ran 10 times, with no false alarm.
- **Leaks:** 300 refused opens plus 300 verifies left the process handle count unchanged.

## DECISIONS.md claims

- Timing: consistent with my runs. SSD, 1000 appends: median 1.19 ms, p95 2.51 ms, none over 5 ms. Hard
  disk (D:), 300 appends: median 22.87 ms, p95 34.04 ms, max 405.98 ms, all over 5 ms. The 5 ms target
  is missed on the disk that holds this repo, and DECISIONS.md says so plainly.
- The 56 ms figure for the first version could not be checked, because that version is gone.
- The other claims match the code, except the two in R4-M1 and R4-M2.
- Not tested: Linux and macOS code paths, and a real power cut.

## Round 1 resolution

Added by the fixer.

| Finding | Status | How |
|---|---|---|
| R4-M1 | Fixed | Opening a log syncs the log, then the head (and the folder on POSIX). A torn later overwrite is documented as an untested assumption about the disk |
| R4-M2 | Fixed | `anchored` needs a head that covers the last entry. `verify` reports how many entries are not covered, the CLI warns, and resuming first records a `note`. The forged-entry case is in DECISIONS.md and the module docstring |
| R4-L1 | Fixed | All five inputs, and a negative `Head` count, give a result or a `LogError` |
| R4-L2 | Fixed | New `head` command prints `COUNT:HASH`; `--expected-head` also accepts the `.head` file's own form |
| R4-L3 | Fixed | One test per behaviour. These 5 changes and 9 more to the new code were each tried in a throwaway copy, and each made a test fail |

Not done: syncing the head every N entries, which the review suggested as an option.

## Round 2

Independent second review of the uncommitted work. No code was changed.

**Result: 0 high, 2 medium, 2 low.**

- pytest: 486 passed, 0 failed (14 in `test_piper_sdk_virtual_bus.py`, 472 in the rest). Windows 11.
- ruff check: all checks passed.

### Round 1 fixes

| Finding | Verified | Note |
|---|---|---|
| R4-M1 | Mostly | The log, then a complete head, are synced on open. A short window remains: R2-M1 |
| R4-M2 | Yes | Forged and crash-left entries give `anchored=False` with the right count. One case is not described: R2-M2 |
| R4-L1 | Yes | By reading and by the new tests, which pass |
| R4-L2 | Yes | By the new tests; I also tried malformed values (`+4:`, uppercase hash, a 20-digit count) |
| R4-L3 | Yes | I repeated the 5 changes, plus 4 to the new code, in copies outside the repo; each made a test fail |

### Medium

#### R2-M1: a new log is reported as BROKEN while it is being opened, and stays so after a crash there
`blindspot/log/blackbox.py:469-484` (head created, log synced, then head written), `:367-370` (`bad_head`)

`_open` creates an empty `.head`, waits for an fsync of the log, and only then fills the head. Until
then `verify` returns `ok=False, bad_head`. This contradicts "Safe while another process appends"
(`:332`) and the DECISIONS.md claim that a power cut in the first session cannot leave an empty head.

- **False alarm:** I opened 100 new logs while another thread called `verify` in a loop. All 100 were
  reported as `bad_head` at some point; the head read was 0 bytes each time. With an existing log
  there were no false alarms (341 checks during 11,087 appends).
- **Permanent refusal:** I killed the opening process as soon as `.head` appeared. In 15 of 15 tries
  the log could never be opened again. A simulated full disk on the first open does the same.
- **Impact:** no entry is lost, because the log is still empty. But a monitor can raise a false tamper
  alarm, and a fixed log path stays unusable until someone deletes the files. The window lasts about
  one fsync, so it should be longer on the hard disk (not measured there).
- **Fix:** treat an empty log with a 0-byte head like an empty log with no head: `ok=True`,
  `anchored=False`, and allow opening. This hides nothing new, since deleting the head already gives
  that result. Keep `bad_head` when the log has entries. Add a test.

#### R2-M2: after a power cut, a log cut back to its old head is reported as "intact" and anchored
`blindspot/log/blackbox.py:312-316`; claims at `:21-25` and in DECISIONS.md ("entries past the head are
not anchored"); README "Detected: ... cut-off entries"

The docs say that when entries past the head may have been cut off, `verify` reports `anchored=False`.
That is true only if some of them are left. If all are removed, the log matches the old head exactly.

- **Scenario:** a new log's head is synced at 0 entries. 50 entries are recorded, then the power is cut
  and the head comes back as 0. `verify` rightly says 50 entries are not anchored. Someone then empties
  the log file. Result: `ok=True, anchored=True, unanchored_entries=0`, and the CLI prints
  "OK: 0 entries. intact" with exit code 0 and no warning. Reopening adds no note.
- **Evidence:** reproduced by putting the head bytes from open back in place. No real power cut was done.
- **Scope:** after a program crash, at most one entry can go this way. After a power cut it can be the
  whole session, and anyone who can unplug the robot can cause that. No check can find it afterwards
  without an `expected_head`, so this is about the stated guarantee, not a coding mistake.
- **Fix:** at least state this case in the module docstring, DECISIONS.md and README. Better, also sync
  the head every N entries or seconds, which limits the loss at a small average cost.

### Low

#### R2-L1: Ctrl+C at one exact point makes the next append break the chain while reporting success
`blindspot/log/blackbox.py:553-554`

`_size` is updated before `_head`. If `KeyboardInterrupt` arrives between them and the program catches it
and appends again, the size check passes but the old index and `prev_hash` are used again.

- **Evidence:** I raised the interrupt inside `Head(...)`. The next `append("alarm", ...)` returned
  normally as index 1; `verify` then gave `index_gap` at entry 2, and the log cannot be resumed.
- **Why low:** the result is serious, but the window is a few bytecodes in an append of about 2 ms, and
  the program must keep logging afterwards. I forced it and did not see it happen by itself.
- **Fix:** build the new `Head` first, then assign `_head` before `_size`. An interrupt in between then
  leaves a wrong size, which the next append refuses. Add a test.

#### R2-L2: an exception from the clock is not wrapped
`blindspot/log/blackbox.py:531`

If the clock function raises, `append` raises that exception unchanged, and so does opening a log that
needs a recovery note. The docstrings list only `LogError` types. Nothing is written and the files are
released. The default `time.time` is not affected.

**Fix:** wrap it in `LogPayloadError`, or document that clock errors pass through.

### What held up

- **Recovery note:** a failed write, a failed fsync and a bad clock while writing it each left both files
  byte for byte unchanged, and a later open worked. Five resumes in a row with the old head put back each
  time added five notes with correct counts, and the chain verified.
- **Killed writers:** 15 kill and resume rounds on one log; every one verified, at most one entry ahead of
  its head.
- **Large entries:** 1,361 checks while 8 MB entries were being appended. The only 2 false alarms were
  `bad_head`, which fits R2-M1; no half-written line was reported.
- **Not tested:** Linux and macOS code, a real power cut, and the hard disk.

### Round 2 resolution

| Finding | Status | How |
|---|---|---|
| R2-M1 | Fixed | An empty log with a 0-byte head gives `ok=True`, `anchored=False` and can be opened. A new log's head is filled before the first disk sync. A 0-byte head next to entries stays `bad_head` |
| R2-M2 | Reduced and documented | The head is synced every 100 entries, on open and on close. After a power cut, up to 100 entries can still be cut back to the old head unnoticed without `expected_head`; docstring, DECISIONS.md and README now say so |
| R2-L1 | Fixed | `_head` is assigned before `_size`; the next append is refused |
| R2-L2 | Fixed | Clock exceptions become `LogPayloadError` |

Seven tests were added. With each fix removed in a copy outside the repo, at least one of them failed.

## Round 3

Independent final review of the uncommitted work. No code was changed.

**Result: 0 high, 0 medium, 2 low.**

- pytest: 493 passed, 0 failed (14 in `test_piper_sdk_virtual_bus.py`, 479 in the rest). Windows 11, Python 3.12.10.
- ruff check: all checks passed.

### Round 2 fixes

| Finding | Verified | Evidence |
|---|---|---|
| R2-M1 | Yes | Two empty files: `ok=True`, `anchored=False`, opens. A 0-byte head next to entries: still `bad_head`. 563 checks while 60 new logs were opened: no false alarm. 12 openers killed as soon as `.head` was seen: all 12 logs opened again, but the head was already complete each time, so the 0-byte state was tested only by building it by hand. One related state remains: R3-L1 |
| R2-M2 | Yes | 350 appends synced the head at 100, 200 and 300. A failed sync at entry 400 raised `LogWriteError`, the next append was refused, the entry was kept, and reopening continued at the right index |
| R2-L1 | Yes | Interrupts forced at 512 points inside `append`, and 568 real ones over 20 s: every log verified, and no index was returned twice |
| R2-L2 | Yes | Clock exceptions become `LogPayloadError`, also while writing the recovery note; the log stayed byte for byte unchanged |

I undid or changed these fixes in 6 ways, each in a copy outside the repo; every one made at least one test fail.

### Low

#### R3-L1: a power cut while creating a log can still leave a head that blocks the path
`blindspot/log/blackbox.py:377` (only a 0-byte head is accepted), `:387` (`bad_head`)

The new head is written before the log's first sync, but is itself synced only at `:510`. A power cut in
between can leave a file with its full length but only zero bytes, or a partly written one.

- **Scenario:** power is lost during the first open. The log is empty and `.head` holds 86 zero bytes.
  `verify` gives `bad_head`, the CLI prints BROKEN, and the path cannot be opened until the files are
  deleted. On a disk that does not keep file creation in order, `.head` could also survive without the
  log, which is refused too ("the log is gone").
- **Evidence:** I built these states by hand and all were refused. No real power cut was done.
- **Why low:** no entry can be lost, because `append` is not possible yet, and the window is about two syncs.
- **Fix:** also accept a head of only zero bytes when the log is empty, or say in DECISIONS.md that this
  can happen and that the files may be deleted. Also correct "a power cut in the first session cannot
  leave an empty head" under round 1 there; the round 2 text already says a crash can.

#### R3-L2: three statements about the limits are not exactly true
Docs only; `verify` reports each state as designed.

- **"One after a program crash"** (`blackbox.py:23`, DECISIONS.md): repeated crashes add up. Three crashes
  in a row while writing the recovery note left 4 entries past the head. Say "one per crash".
- **"If the head is missing ... resuming is refused"** (DECISIONS.md): not if the log was also emptied.
  `verify` then warns, but reopening is allowed, adds no note, and afterwards the log is "intact" with 0
  entries. Only `expected_head` shows it, the same as for two emptied files. List it with that case.
- **"A full rewrite (or emptying) of both"** (README): any matching change to both files passes, such as
  cutting the last 2 entries and updating the head. Reproduced: `anchored=True`. Say "any consistent change
  to both the log and its head file".

The other documented limits match what the code does.

### Not tested

Linux and macOS code, a real power cut, and append times (not measured again).

### Round 3 resolution

| Finding | Status | How |
|---|---|---|
| R3-L1 | Documented | Limit and round 1 wording corrected in DECISIONS.md; behaviour unchanged, since nothing recorded can be lost |
| R3-L2 | Fixed | The three statements corrected in the module docstring, DECISIONS.md and README.md |
