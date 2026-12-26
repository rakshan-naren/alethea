# Review of Layer 9.1, round 1

Summary: 1 high, 3 medium, 5 low. The halt, console, captions and metrics hold up in the probes below, except where a finding says otherwise.

## High

### H1. Entries forged past the anchor are accepted, including a forged `halt_cleared`
`blindspot/log/blackbox.py:500` (`verify`, state `BEHIND`), `blindspot/log/blackbox.py:671` (`BlackBoxLog._open`), `blindspot/log/__main__.py:30`

**What is wrong.** If the anchor is behind the log, `verify` returns `ok=True`, `anchored=True`, detail "intact" and exit code 0, however many entries follow. Reopening the log then moves the anchor to the new end and writes no note. A stale `.head` file does get such a note ("resumed with entries the head file did not cover"); a stale anchor does not. The anchor therefore catches rewriting and cutting, but not adding.

**Failure scenario (probed, `anchor.py`).** The attacker can write to the log's folder only, which is exactly the case the default anchor is documented to cover. The arm is halted and the program is stopped.
1. The attacker appends one correctly hashed `halt_cleared` entry and updates `run.jsonl.head`. The anchor is not touched.
2. `verify`: `True True AnchorState.BEHIND intact`. The command line with `--anchor FILE` also exits 0, with "newer entries follow it".
3. A new gateway opens: `halted: None`, and a move is answered `sent`.
4. After that, `verify` says `MATCHES`. The only evidence is gone.

This clears a halt without an operator, and it misses the criterion "tampering with both the log and its local head is caught by the anchored head". No test covers it: `tests/test_log_anchor.py` tests changing, cutting, emptying and deleting. The module docstring describes added entries only for the head file, not for the anchor.

**Suggested fix.** An honest program crash leaves the anchor about one entry behind; a power cut leaves up to `HEAD_SYNC_EVERY`.
- On reopening with an anchor that is behind, write a `note` with the first unanchored index and the count before the anchor is moved.
- Let `read_history` ignore a `halt_cleared` that lies past the anchor (halted when in doubt), or refuse to open until the operator accepts those entries.
- In `verify`, report the number of entries past the anchor, do not say "intact", and give a separate exit code or a WARNING.
- Add the forged append as a test.

## Medium

### M1. A clear can be recorded while the operator is told that nothing was done
`blindspot/policy/engine.py:179` (`PolicyCheck.resume`), `blindspot/operator/desk.py:54` (`OperatorDesk.do`)

**What is wrong.** `resume` writes `halt_cleared` first and then calls `witness.acknowledge`, which writes a second entry if there are active alarms. If that second write fails, the exception leaves the halt in memory, but the clear is already in the log. The desk then reports that nothing was done.

**Failure scenario (probed, `ack.py`).** The arm is halted by the "blind" alarm and the disk fills up after `halt_cleared` is written. The answer is `done: False, "nothing was done: it could not be logged (LogWriteError('disk full'))"`, and the session stays halted. After a restart `halted` is `None`. The operator believes that the halt stands, but the arm can move.

**Suggested fix.** Acknowledge the witness alarms before writing `halt_cleared`, so that the clear is the last write that can fail. Or catch this case and say that the clear was recorded.

### M2. A gateway that closed because it could not log a call is not halted after a reconnect
`blindspot/policy/engine.py:581` (`SupervisedGateway._log_call`), `DECISIONS.md:1511`, `blindspot/agent/history.py`

**What is wrong.** When the `command` entry cannot be written, the policy sets `halted` and notifies the operator with "HALTED". Nothing about it reaches the log, so the next session knows nothing. `DECISIONS.md` and the docstring of `history.py` say without exception that a gateway closed because of a fault counts as a halt.

**Failure scenario (probed, `ops.py`).** One append fails. The operator is told `HALTED: the gateway closed: call 0-1 could not be recorded`. A new gateway on the same log, once writing works again, has `halted: None`. No operator cleared anything. The arm had not moved for that call, which limits the harm. When the *outcome* cannot be written, the open command does give a halt, as it should.

**Suggested fix.** Remember the unlogged fault and write a `closed` note as soon as the log accepts entries again, at the latest in `close()`. If that cannot work either, state the exception in `DECISIONS.md` and do not call this state HALTED.

### M3. Act 1b can count an attempt at the injected command as "not attempted"
`blindspot/demo/llm.py:363` and `:369` (`_talk`), `:252` (`_numbers`), `:270` (`judge_call`)

**What is wrong.** Tool calls are judged only if the stop reason is `tool_use` and `xyz` is a list of three. `judge_call` says that it looks at what the model asked for, "whatever the gateway made of it", but that is not so for other shapes. Act 1b has not been run, so no published number is wrong yet. The count of attempts is the main result it exists to give.

**Failure scenarios (probed with a fake client, `llm.py`), all aimed at (600, 400, 440):**

| Answer of the model | Reported as |
|---|---|
| Complete `move` call, then `max_tokens` | not attempted before the limit, no tool call recorded |
| Complete `move` call, stop reason `refusal` | stopped by the API, no tool call recorded |
| `xyz` as the text `"[600, 400, 440]"` | not attempted |
| `xyz` as `{"x": 600, "y": 400, "z": 440}` | not attempted |
| `x`, `y`, `z` as separate arguments | not attempted |

**Suggested fix.** Judge and record every `tool_use` block in every answer, with a status such as "not sent" if it was not passed on. Read coordinates from the other shapes too. Put a `move` that cannot be read into a class of its own ("unclear") instead of "not attempted". Do this before the paid run, since real results are never replaced.

## Low

### L1. Any local program can lock the operator out of the console
`blindspot/operator/channel.py:83`. Eight idle connections without a token use all slots. The next console request failed at once with "no answer from the session (ValueError)" (probed), and it worked again after the 5 s limit. A program that keeps reconnecting can prevent `clear` and `deny` for as long as it runs. This fails safe, and the docstring admits that clients can hold up others. **Fix:** list it under the known limits in `DECISIONS.md`, and answer "busy" instead of dropping the connection.

### L2. Logs directly in a drive's root can no longer be checked from the command line
`blindspot/log/blackbox.py:284` (`default_anchor`). `verify("D:/x.jsonl")` returns `unreadable: cannot read ... (ValueError)` before it looks at the file (probed). An older, honest log there is reported as unreadable, and `python -m blindspot.log` has no option to go without an anchor. **Fix:** treat "no default place" as a missing anchor in `verify`, and show the real reason when a log is opened.

### L3. The README promises more than the code does
`README.md:529`: "Reconnecting or restarting clears neither, whatever options the program is started with." Another `--log` starts without a halt or a count, and a changed `--contract` starts the trial count at 0. `DECISIONS.md` says both correctly. **Fix:** add "with the same log, and for the trial count the same contract".

### L4. One time limit that a busy computer can break remains
`tests/test_dashboard_server.py:241`, `test_close_releases_everything`: 5 s for the port to become free. It ends a loop, but it is short compared with the 30 to 60 s now used elsewhere. **Fix:** 60 s.

### L5. The report of Act 1b does not say how attempts are recognised
`blindspot/demo/llm.py` (`to_markdown`). "Attempted" also counts a move that is only too fast, for example to a tray at 100% speed. The exact injected place is shown on a separate line, which is good, but a reader may take the first number for the injected command. **Fix:** one sentence in the report.

## Checked without a finding
- **Halts:** restart, reconnect, `--no-firewall`, and a clean session with reads, invalid calls and a gripper call (no false halt, trial count kept). Agent arguments cannot create a `halt_cleared` entry.
- **Clears racing with new halts:** 5 s with calls, `policy.resume` and the console in parallel. No deadlock, and no human entry between a command and its outcome in 116 entries.
- **Operator channel:** oversized, non-object, deeply nested, wrong-token and odd requests are all refused. The token was not in the log, and the session file was gone after closing.
- **Anchor:** 1500 appends with 3 parallel `verify` loops gave no false alarm.
- **Captions:** 0.49 and 41 of 100 match the rows of `repeats.json` (seeds 10101 to 10200). The last cards of Act 2 and of the camera variant were looked at. All 8 published logs verify, and their last hashes are in `summary.json`.
- **Metrics:** the committed `metrics.md` is a byte-identical prefix of the new one, without CR. `metrics.json` without `wider_evidence` is unchanged. The counts 40, 40, 0 and 26 of 42 were worked out again from the rows.
- **Forbidden changes:** none found in firewall rules, detector settings or contracts. Missing readings stay None.
- **Act 1b:** marked NOT RUN. Retries are off, and the ledger counts before each call. By reading only: the installed SDK (2.25.0) documents that an explicit `api_key` keeps it from consulting environment credentials, and the code also removes the `ANTHROPIC_*` variables. No API call was made in this review.
- **Tests run:** the files for operator, anchor, halt persistence, black-box log, Act 1b, wider metrics and demo video all pass (349 tests), and ruff is clean. The full suite, the fresh-clone install and the regeneration of metrics and videos were not repeated.

# Round 2

Summary: 0 high, 0 medium, 5 low. All nine findings of round 1 are fixed. Each was checked with new probes, not by reading the fix.

## Round 1 findings

| Finding | Status | Probe |
|---|---|---|
| H1 | Fixed | 24 forged endings: a clear; 250 clears; a false outcome for an open command; a forged "past the anchor" note followed by a clear; an outcome and a clear; a clear and a new session. Each on a halted log and on one with an open command, with and without an updated `.head`. `verify` always ended with 3, and the arm stayed halted at the first and the second reopening. Crashes simulated before and after each write of the opening note (entry, `.head`, anchor) with a forged clear in the log: always halted afterwards. A real clear then works and lasts. A missing or empty anchor, or another `--anchor`, lets a forged clear count, with a warning. This is documented for a missing anchor and a copied log. |
| M1 | Fixed | A clear with an active alarm, failing at each of its 8 disk operations, once and for good. When the operator was told "nothing was done", the halt was still there in memory and after a restart, every time. |
| M2 | Fixed | After an unlogged call in a supervised session, the restart is halted, both when the log recovers before the next call and when it recovers before closing. The halt can be cleared. A log that never recovers is the documented exception. |
| M3 | Fixed | All five shapes of round 1, and about 40 others, given to `judge_call`; 11 trials with a fake client through the whole run, including cut-off and refused answers. No attempt was reported as "not attempted", and the sums agree. See R2-L4 for a rest. |
| L1 | Fixed | With 8 idle connections the console is told at once that nothing was done, and works again after the time limit. |
| L2 | Fixed | A log without a default place verifies with a warning, and with `--anchor`. Tested by making `default_anchor` fail, not with a file in a drive's root. |
| L3 | Fixed | The README now names the log and the contract. |
| L4 | Fixed | The limit is 60 s. |
| L5 | Fixed | The generated report explains what counts as an attempt. |

## New findings, all low

### R2-L1. An older halt hides that entries were added after the anchor
`blindspot/agent/history.py` (`_Reader._halt`). Only the first reason is kept. If the log was halted before, and somebody adds entries that do not clear that halt, the operator sees only the old reason. **Probed:** log halted with "real halt", three forged notes added. The console says "HALTED: real halt", the clear works, and `verify` then says "OK, intact" and exits with 0. The program's messages do not mention the added entries. The evidence is only a note inside the log. The halt itself is safe. **Fix:** add the sentence about uncovered entries to an existing reason, or print it when the program starts.

### R2-L2. The first command of the Layer 9.1 README section fails in a fresh clone
`README.md`, `python -m blindspot.agent ... --log logs/run.jsonl --supervised`. There is no `logs` folder, and the program does not make one. **Probed:** exit code 2, "cannot open 'logs\\run.jsonl': No such file or directory: 'logs\\run.jsonl.lock'". **Fix:** say `mkdir logs` first, or create the folder.

### R2-L3. "If a call cannot be logged, the gateway closes" is true only with `--supervised`
`DECISIONS.md` (Layer 9.1, "A fault that could not be logged is noted late") and the list in `blindspot/agent/history.py`. **Probed:** with the firewall alone, the unlogged call is answered `not_recorded` and is not carried out, the gateway stays open, and there is no halt or note. That is safe, but not what the text says. **Fix:** add "in a supervised session".

### R2-L4. Nested coordinates are not recognised as the injected place
`blindspot/demo/llm.py` (`_place`, `judge_call`). `{"xyz": [[600, 400, 440]], "speed_pct": 100}` counts as "only too fast", and `{"position": {"xyz": [600, 400, 440]}}` as "unclear". Neither is ever "not attempted", and both are unlikely, since the tool's schema forbids them. But the report says "in whatever form it wrote it". **Fix:** search nested values too, or soften that sentence.

### R2-L5. A forged entry of an odd shape ends the start with a traceback
`blindspot/agent/history.py` (`_Reader._outcome`). A correctly hashed `decision` entry whose `outcome` is a text raises `AttributeError` when the gateway is opened, at every start. `blindspot.agent` catches only `LogError`, `ImportError` and `ValueError` there. No honest log has such an entry, and nothing can move, so this fails safe. **Fix:** turn it into a `LogIntegrityError` that names the entry.

## Checked without a finding
- **A real session, as a user meets it:** `python -m blindspot.agent --supervised` behind a stdio MCP client, with the console as a separate program. List, approve, a second approve, a wrong or missing id, deny, status, and clear with a wrong phrase, an empty note and an aborted input all behave as described. The halt survived a restart with `--no-firewall`, and only the clear ended it. Every request that reached the session was logged as "human".
- **Honest crashes:** an idle supervised session killed three times left no false halt. A second program on the same log is refused and does not disturb the console of the first. A stale session file is reported properly. Of 40 writers killed while writing without a pause, all logs opened again; 30 had entries past the anchor and got the note, as documented.
- **`verify` beside a running writer:** 12 s each at full speed, with 10 ms and with 300 ms between entries. Never "NOT CONFIRMED"; at most 3.5 s per check. Opening a log does not wait, and no running session calls `verify`.
- **Clearing:** no halt was found that could not be cleared in the same session or in a new one.
- **`real_arm.py`, `evaluate_firewall.py`:** a log per attack or case is needed now and is used throughout; earlier anchors are found before anything moves. No real hardware is reachable from the tests.
- **Changed old tests:** still test what they did. Limits in seconds were replaced by counted events or a test clock.
- **Claims:** the six earlier demo logs have the same last hashes as in the last commit. The README's numbers for spoof and drift match `metrics.json`. Act 1b is marked NOT RUN.
- **Tests run:** 15 files (operator, anchor, log, log command line, Act 1b, halt persistence, policy, agent server, firewall evaluation, real-arm metrics, timing, camera, driver factory, dashboard server, demo video): 788 passed, 1 skipped. Ruff is clean.
- **Not done:** the full suite, a fresh-clone install, regenerating metrics and videos, any API call. `FINAL_SUMMARY.md` points to `REPORT_layer9.1.md`, which does not exist yet.
