# Layer 4 report
Verdict: PASS WITH NOTES

Tests: 493 passed, 0 failed. Ruff: clean

Layer 4 adds the "black box": a log file where each entry carries a fingerprint (SHA-256 hash) of itself and of the entry before it. Changing an old entry breaks the chain, and a checker reports where. Both acceptance criteria are met. The notes are that the 5 ms speed target is missed on the hard disk, and that the log has limits described below.

A small companion file, `<log>.head`, stores the number of entries and the last hash. This report calls it the **head file**. It is needed to notice entries cut from the end.

## Acceptance criteria

I ran 27 tampered copies of a 7-entry log through both `verify()` and the command line. All 27 were detected, with the expected first broken index (counted from 0). Reopening each one for writing was refused.

| Criterion | Status | Evidence |
|---|---|---|
| Edited payload | MET | Entries 0, 3 and 6 each reported at that entry. `test_edited_payload` |
| Deleted entry | MET | First, middle and last. The last needs the head file. `test_deleted_entry` |
| Reordered entries | MET | Three swaps, plus one with the entries renumbered to hide it. `test_reordered_entries` |
| Changed hash | MET | Entries 0, 3 and 6. `test_changed_hash` |
| Truncated file | MET | Cut mid-line and between entries, including to empty. Cuts between entries need the head file. `test_truncated_*` |
| Forged entry, valid own hash but wrong `prev_hash` | MET | Three replaced entries and one added at the end. `test_forged_entry_with_own_valid_hash_but_wrong_prev` |
| Append time measured and reported (target under 5 ms) | MET as "measured and reported" | The target itself is met for a typical append on the SSD (C:) and **missed on the hard disk (D:)**. DECISIONS.md and README.md both say so |

| Build item | Status | Evidence |
|---|---|---|
| Entry fields, seven event types, SHA-256 over sorted, compact UTF-8 JSON, fixed first `prev_hash` | MET | I recomputed all 7 hashes with separate code (one entry per event type, with accents, None, -0.0 and 1e22); all matched |
| One entry per line, append-only, forced to disk every time | MET | 250 appends caused 250 disk syncs of the log |
| `append` and `verify` with index and reason | MET | All five reasons in the spec appeared, or are tested (`test_malformed_line_is_reported_not_raised`) |
| Reopening continues the chain; a broken log is refused | MET | Reopened at the right index; 27 of 27 broken logs refused |
| Edge cases: empty file, partial last line, bad payload, floats and None | MET | Five unrecordable values gave a clear error and left the file unchanged. None is stored as `null` |
| Command line `python -m blindspot.log verify <path>` | MET | Exit code 0 for good, 1 for broken, 2 for a missing file |

## Key numbers
Time for one append (419-byte entries). "Median" is the typical value; 95% of appends were faster than "p95".

| Disk | Appends | Median | p95 | Max | Over 5 ms |
|---|---|---|---|---|---|
| C: (SSD), my run 1 | 2000 | 1.07 ms | 2.51 ms | 7.59 ms | 0.10% |
| C: (SSD), my run 2 | 2000 | 1.08 ms | 5.13 ms | 19.70 ms | 5.35% |
| D: (hard disk) | 1000 | 22.83 ms | 34.00 ms | 127.41 ms | 100% |

- **Nothing looks tuned.** The documented hard-disk figure (22.84 ms) matches mine. A plain write-and-sync without BlindSpot took 22.77 ms there and 0.74 ms on the SSD, so nearly all the hard-disk time is the disk itself.
- **The README's SSD range is too narrow.** It gives medians of 1.3 to 2.0 ms and 0.05% to 1.85% of appends over 5 ms. My medians were lower, but one run had 5.35% over 5 ms. The cause of the slower run is unknown.
- Tests: 332 from before this layer and 161 new.

## Things the user must know (max 5 bullets, plain language)
- **Write logs to C:, not D:.** This repo is on the hard disk, where every append takes about 23 ms. Even on the SSD an occasional append exceeds 5 ms, so do not claim "always under 5 ms".
- **The log shows tampering; it does not prevent it.** The hash uses no secret key, so someone who can change both the log and its head file can make a change that passes. I confirmed this. The defence is to save the output of `python -m blindspot.log head <path>` somewhere else and check with `--expected-head`, which caught it.
- **"OK" with a WARNING is not a clean pass.** It means the end of the log is not confirmed: entries may have been added or cut there. The exit code is still 0, so scripts must also check `anchored`.
- **After a power cut, up to 100 of the newest entries could be removed unnoticed,** because the head file is only forced to disk every 100 entries. A saved head catches this only if it was taken after those entries.
- **A broken log cannot be repaired or continued.** This is deliberate, because it is evidence. Keep it and start a new file.

## Deferred / UNVERIFIED
- **Not tested, and DECISIONS.md says so:** the Linux and macOS code (file locking, folder sync), and the assumption that a power cut never leaves a half-written head file. The real arm needs Linux, so run these tests there first.
- **No real power cut was done.** Those cases were only imitated by editing files.
- **Accepted, not fixed:** a power cut while a log is first being created can leave that file name unusable until its files are deleted. No entries can be lost.
- `verify` loads the whole file into memory. Very large logs were not tried.
- The timing script does not include converting a `Command` or `Decision` into plain data.
- README.md's SSD range should be widened to include the 5.35% run.
- The work is uncommitted, and CLAUDE.md still lists Layer 4 as "Not started".

## What the next layer needs
Layer 5 is the tool server through which the AI agent talks to the robot.
- Nothing writes to the log yet. Layer 5 must record every tool call and its outcome.
- Convert objects with `to_payload(...)` before `append`, which refuses anything but plain data.
- Only the seven event types are accepted. There is none for "tool call", so choose from the existing ones. Put the source tag (agent, untrusted_content, human) in the payload.
- Only one writer can have a log open. Share one `BlackBoxLog` object; it is safe across threads.
- Decide what happens if an append fails. Refusing the robot command is the safer choice, since it would otherwise go unrecorded.
- "CONTINUE" from the real driver means "sent", not "arrived". Do not log it as completed.

## After verification
Added by the build session, not the verifier: the README and DECISIONS.md timing figures now include the verifier's runs. No code changed. Tests and ruff were re-run before committing.
