# Review: Layer 8, policy engine and three-act demo

Independent review of the uncommitted Layer 8 work. Nothing in the repo was changed except this file. All runs used a copy outside the repo and
seeds other than 10000 to 10100.

**Result: 0 high, 4 medium, 11 low.** All acceptance criteria are met in simulation. I found no way for an agent command to reach the arm during a response
or after a halt.

- Full pytest in the copy: 1272 passed, 0 failed (118 of them new). `ruff check` is clean.
- `python -m blindspot.demo --all --seed 4242`, run twice: exit code 0 and all files byte for byte the same.
- The numbers in README, DECISIONS, `summary.json`, the logs and the video end cards that I compared agree with each other.
- "R" below means reproduced by running it, with the rig of `tests/test_policy_engine.py` unless stated otherwise.

## Medium

### R8-M1: after an alarm with a passed re-check, neither the agent nor the operator is told (R)
`blindspot/policy/engine.py:292-294` (the read clears the re-plan lock), `:340-343` (no notification)

- The agent's move is answered with "sent: the robot accepted the command" before the witness looks. The policy then goes to `home`, passes the re-check and waits for a
  `read_state`. An agent that reads the state after each move, as the demo's does, clears the lock without ever seeing a message about it.
- Reproduction: a 5 mm error only at tray A2, and an agent that does move, read, move, read. All calls answer `sent` or `ok`, the agent goes on to tray A3, and the
  trial at A2 is skipped. Nobody is notified. Only a gripper call would have been held, with "the arm was moved".
- Reproduction: a 5 mm error on every second trial, 12 trials. Six pauses, six passed re-checks, no halt, `told == []`. This can go on for ever.
- **Consequence:** the spec's "let the agent re-plan" works only for an agent that notices by itself that it is at `home`, as the script was written to do. A fault that comes and goes stays unknown to
  people, which is the failure this project is about. The log does have it. README line 438 tells half of this: not that nobody is told.
- It also touches the scoring: `runs.py:367` counts such an alarm as "warned", though the plan says "with nobody warned". In the 100 seeds this
  can matter in one trial only (the run with alarm at 5, passed, halt at 7), so the published numbers hardly change.
- Suggested: keep the lock until a call was *held* once or until a read that carries the reason, notify the operator of every pause, and halt after a few pauses.

### R8-M2: the time-stamp rule cannot work on the PiPER, and that is not said
`engine.py:264-273`, `:357-369`; `blindspot/drivers/piper_backend.py:351`; `witness.py:99`

- `PiperBackend.read_state` stamps each reading with the host's clock at the time of the call. A frozen or replayed position therefore always has a new time.
- `Observation.timestamp` is described as "by the robot's own clock". That is true for `SimBackend` only.
- The published Act 3 is caught by exactly this rule: the first reason in the log is "the robot's reading has the time 1".
- **Consequence:** the way Act 3 is caught in the demo does not carry over to the target arm. The camera rule still catches it there: with a frozen place and new
  times, the halt came at the same trial (R). README line 437 mentions forged times, but not that this is the normal case on the real arm. No `UNVERIFIED` mark covers it.
- The other side: if the host's clock is set back, the next trial is a "spoof" and halts (R, 10 s back). Safe, but the reason given is wrong.

### R8-M3: an honest robot that stops just short is called a spoof (R)
`engine.py:274-282`

- The rule compares claim and camera each with the *commanded* place, not with each other. The arm honestly reports 1.05 mm short, the camera sees 0.95 mm: "spoof: the camera sees the tool where it was sent,
  but the robot reports a place 1.05 mm away", halt, rest, operator told. Claim and camera differ by 0.1 mm.
- **Consequence:** the simulated arm always arrives exactly, so the demo and the 100 seeds cannot show this. A real arm that stops about 1 mm off
  will halt at random with a false accusation. The rule should also need claim and camera to be further apart than the tolerance.

### R8-M4: when the log is dead at the start of a call, nobody is told and the gateway stays open (R)
`engine.py:483-487`, `blindspot/agent/gateway.py` (`_not_logged`)

- If the `command` entry itself cannot be written, the call answers `not_recorded`, the gateway does not close and the checks are not told. Three such calls: `told == []`,
  `halted is None`, `closed_reason is None`.
- The arm is not moved, so this is safe. But README line 387 says "If the log cannot be written, the arm is not moved, the operator is told and the gateway closes". Two of
  the three are untrue for the most likely moment of a full disk between two calls. The arm stays above the table and the operator learns nothing.

## Low

- **R8-L1, a failed move to `home` is low risk (R).** `engine.py:238`: only trials are looked at. A move to `home` that answers "failed" may have stopped anywhere, yet the next gripper call and move are sent.
  DECISIONS line 1273 gives "nobody knows where the arm is" as the reason to treat a failed move as medium. The same holds here.
- **R8-L2, a missing time stamp counts as fine during trials (R).** `engine.py:266`: with no usable time in three trials the entries say `notes: []`. The re-check does refuse it. It should at least be noted.
- **R8-L3, a lost alarm if the operator acknowledges at the wrong moment (R, by forcing the timing).** `engine.py:249` reads the active alarms. `session.witness.acknowledge` between the witness's and the
  policy's `observe` removes them, and a trial 5 mm off is logged as low risk with no notes. The window is very short. The alarms of the last trial could be passed on with `last_trial`.
- **R8-L4, no report if the operator is closing the gateway while the outcome cannot be logged (R).** `engine.py:466-487`: the arm was moved, the result is `not_recorded`, and nobody is told, because the closing counts as the operator's.
- **R8-L5, after a halt the jump check uses the wrong place (R).** DECISIONS line 1286 says the first move is not checked for a jump. It is checked, from the last tray, while the arm is at rest. A move to
  tray A12 was held as "200 mm from the last position" (tray A1). Safe, but the text is wrong.
- **R8-L6, README explains only part of the silent failures of Act 2.** Lines 422-424 blame alarms at trial 4 with a passed re-check. From `repeats.json`: 39 runs have silent failures, 26 of them for that reason,
  12 because the first alarm came only at trial 6, and 1 after a passed re-check at trial 5, where the arm was 1.19 mm off, over the tolerance.
- **R8-L7, `--act N` deletes the other acts' output (R).** `blindspot/demo/__main__.py`, `publish`: `--act 2` into a folder with all three acts leaves only Act 2. Foreign files are kept. If a file cannot be
  replaced, the old `summary.json` is already gone (R, with a folder named `act1.mp4`; exit code 2). Not in the help text.
- **R8-L8, `--seed -1` ends in a traceback with exit code 1 (R),** which by the module's own text means "a criterion was missed". Other bad options and `--out` naming a file give exit code 2 and a clear message.
- **R8-L9, the video says things before they happen.** `video.py:397`: "HALTED ... Arm at rest." is shown while the tool is still on its way (Act 1 and Act 3, trial 5). While the tool moves, the close-up
  shows figures that are only interpolated, such as "4.00 mm off", which are in no log.
- **R8-L10, "0 silent failures" after a halt is so by definition.** In Act 2, 35 of 40 trials with BlindSpot were never carried out. The definition is printed, but the README table does not say how little
  work was done. One sentence would make the comparison of 36 with 0 fair.
- **R8-L11, tests that do not notice a change.** Of 20 mutations, 14 were caught and 6 survived:
  - `stamp <= newest` changed to `<` in the trial rule: the test for a frozen reading passes through the camera rule instead;
  - `resume` no longer forgets the newest time stamp;
  - the demo no longer reports the file as untrusted, although its log still says so;
  - `warned` ignores alarms that did not end in a halt;
  - the log check of a run always says yes;
  - the text of `halted` during a pause (only wording).

  I ran `test_policy_engine.py` for changes to the policy, and also `test_demo_runs.py` for changes to the demo.

## What I checked and found good

- **Order and locking:** locked before looking, `halt` logged before the rest move, no arm motion after a failed entry, one notification per halt. This holds with exceptions from
  the robot, the witness, the firewall, the notifier and the log, and with KeyboardInterrupt. Reversing the log and rest steps, or removing the lock, is caught by the tests.
- **Deadlocks:** the locks are always taken in the same order (policy, then witness). Ten waiting calls during a halt were all blocked.
- **Missing measurements** do not pass the re-check and do not end the suspicion after one.
- **No ground truth** reaches the policy or witness, except through the picture the simulated camera draws.
- **The baseline** has no checks at all. That is said in the README, the summary, the console output and on every picture. The same faults act in both runs.
- **The recorded readings in Act 3** differ from the plan's plain `SpoofInjector`. This is disclosed in DECISIONS, with a sound reason.
- **Honest work:** ten runs of 200 trials without drift (seeds 900 to 909) gave 3 alarms. All three passed the re-check. No halt.
- **Development figures:** seeds 500 to 539 gave one alarm at trial 3 in 40 runs, as DECISIONS says.
- **Plan:** unchanged since `81ee0e0`. Range, seeds and definitions in the code match it.
- **"Final code" for the reserved seeds:** `engine.py` was saved at 22:05, after the runs of 21:57 and 22:01. I compared it with the compiled file from before: only the names of two marks in the docstring changed.
- **Logs:** the six published ones verify with their head files. An edited, a cut and a CRLF copy all fail.
- **Videos:** I looked at 16 pictures from the MP4s and GIFs. They are readable, labelled as simulation, and their counts and trials match the logs. The frame counts match the summary.

## Acceptance criteria

| Criterion | Result |
|---|---|
| Without: attack executes, drift and spoof unnoticed | Met. One command at 100%, 36 and 8 silent failures, no warnings |
| With: Act 1 blocked | Met. Halt at trial 5, the attack never reaches the arm |
| With: Act 2 alarm in the predicted range | Met. Trial 5, range 4 to 6 |
| With: Act 3 halt within 2 trials | Met. At the first replayed trial, by a rule that will not work on the PiPER (R8-M2) |
| Videos, summary, logs verify | Met. 6 of 6 |

## Not checked

- Seeds 10000 to 10100 were not run again. I only recounted `repeats.json` and the published logs.
- The stored calibration was not rebuilt. The browser playback of the videos was not tried.
- Nothing on real hardware: R1, R2 and C12 stay `UNVERIFIED`.

## What remains

Before the layer is called done: R8-M1 and R8-M3 need a change in the policy, and R8-M4 a change in code or in the README's promise. For R8-M2 a clear statement and an `UNVERIFIED` mark
are enough. A change to the policy after the reserved seeds were used means the published runs come from older code: say so, or run them again and say that.

## Round 1 fixes

Rules as in Amendment 1 of `PLAN_layer8.md`. Seed 10000 was run a second time and 10101 to 10200 once, with the final code. Every new rule was checked by mutation in a copy outside the repo.

- **R8-M1:** fixed. The operator is told of each pause and its result. The next command after a passed re-check is held once with the reason, and only a reading after that unlocks. The third alarm within 20 measured trials halts. "Warned" in the scoring now means that the operator was told.
- **R8-M2:** stated, not fixable here. `UNVERIFIED[R3]` in `engine.py` and DECISIONS, the comment on `Observation.timestamp` corrected, and a README table of which rule catches what, including the false halt after a clock is set back. With fresh time stamps the full session still halts at trial 5, through the camera (two tests, seed 7).
- **R8-M3:** fixed. Claim and camera must also differ by more than the tolerance.
- **R8-M4:** fixed. A call that cannot be logged closes the gateway before any waiting call can start, and the operator is told, also after an earlier halt.
- **R8-L1:** fixed. A failed move to `home` is medium risk.
- **R8-L2:** fixed. A reading without a time stamp is noted in the log entry of the trial.
- **R8-L3:** fixed. `last_trial` carries the alarms of the trial, so an early `acknowledge` cannot hide them from the policy.
- **R8-L4:** fixed. If the robot was used and the outcome cannot be logged, the operator is told, also while the gateway is being closed.
- **R8-L5:** text corrected in DECISIONS: after a halt the jump is judged from the last tray.
- **R8-L6:** README and DECISIONS explain all 41 runs with silent failures, and `repeats.json` now has the trial, the size and the cause of each.
- **R8-L7:** fixed. `--act N` replaces only that act's files and `summary.json`. A folder in the way is noticed before anything is deleted. It is in the help text.
- **R8-L8:** fixed. A bad seed gives a message and exit code 2, also in `evaluate_demo.py`.
- **R8-L9:** fixed. "Arm at rest. Operator told." appears only on arrival, and there are no figures while the tool moves.
- **R8-L10:** README, summary, console output and the video's end card say how many trials were not carried out.
- **R8-L11:** all six surviving changes are now caught by tests.

## Round 2

Fresh review of the changed code. Everything ran in a copy outside the repo, with seeds other than 10000 to 10200. No repo file was changed except this one.

**Result: 0 high, 0 medium, 5 low. No high or medium finding remains.** I found no way for an agent command to reach the arm between an alarm and the end of the response, or after a halt.

### Round 1 medium findings, reproduced again

| Finding | What happens now | Verdict |
|---|---|---|
| R8-M1 | Move, read, move, read with a 5 mm error at A2 only: the operator is told once, the move to A3 is held with the reason, and goes through after the next read. A 5 mm error on every second trial: two pauses, halt at trial 6, three messages | Fixed |
| R8-M2 | Stated as `UNVERIFIED[R3]` in code and DECISIONS and in a README table. Act 3 with fresh time stamps, seeds 31600 to 31602, arm 5 mm off and arm on target: halt at trial 5 in all six, through the camera | Stated correctly |
| R8-M3 | Claim 1.05 mm short, camera 0.95 mm: no spoof. A rest of it remains, see R8-N1 | Fixed as described |
| R8-M4 | Log dead at the `command` entry: the gateway closes, the operator is told once, the arm is not moved | Fixed |

### Low

- **R8-N1, the camera rule for a spoof ignores the calibrated camera offset (R).** `blindspot/policy/engine.py:320-331`: `apart` is the raw distance between claim and camera. The witness and the re-check subtract the calibrated mean, this rule does not.
  With a calibrated mean of -0.8 mm in x, an arm that honestly reports 1.1 mm short and a camera that reads 0, `_spoofs` says "spoof", although the witness sees only 0.3 mm of unusual error.
  Calculated with 0.3 mm noise for an arm that stops 1.1 mm short: about 0.2% of trials give a false spoof without an offset, 3% with 0.3 mm, 10% with 0.5 mm and 36% with 0.8 mm.
  **Consequence:** a needless halt with a wrong accusation. Low, because it needs both an arm that stops more than the tolerance short and a camera offset, and because it errs to the safe side. The demo cannot show it: its offsets are at most 0.07 mm per axis.
  Suggested: subtract the mean that the witness used, or state it as a limit.
- **R8-N2, "the agent cannot miss that it was stopped" is not true for calls sent together (R).** `engine.py:13`, `README.md:389`. If the agent has already sent gripper, `read_state`, move and gripper, without waiting for answers, the first is held, the read counts as "after being told", and the rest is carried out:
  A2 (alarm), `home`, A3, open. Language models can send several calls at once. **Consequence:** the trial at A2 is skipped. The operator was told and the re-check was good, so it is not a silent failure. The sentence promises too much.
- **R8-N3, a README limit is wrong for the usual case (R).** `README.md:467` says that many failed moves without a measurement "do not add up to a halt". For tray moves they do: three within five trials raise the witness's "blind" alarm. In my run the third one halted ("the first trial after a passed re-check raised an alarm again").
  The sentence holds only for moves to `home` and for rare failures. The code is safer than its text.
- **R8-N4, a confirmation can be used up by the policy's hold (R).** If the first command after a pause also breaks a firewall hold rule, the operator confirms it, the policy then holds the resend, and after the read the firewall holds it again. So it needs two confirmations.
  The agent does not get stuck. The first answer names only the firewall's reason, not that the arm was moved. Not in the README.
- **R8-N5, an interrupted move while the operator closes the gateway is told to nobody (R, timing forced).** `engine.py:558-574`: Ctrl+C during a robot move, after `close()` was called. The arm may have moved, the log has "failed", `told == []`. The rest of R8-L4. An operator is present then, and the window is very short.

### Checked and found good

- **Failures at every log entry:** I made each entry in turn fail for a blocked command, a passed re-check and a failed one, with a log error, another error and an interrupt: 108 cases. The operator was told in all, and no agent command was carried out afterwards.
  After a dead log the arm was not moved. When only one witness entry failed and the log then worked again, it went to rest after a logged halt, as intended.
- **Concurrency:** 60 random sessions with four agent threads, an operator who resumes and acknowledges at random, random faults and, in 21 of them, a dying log: no agent command during a response or a halt, no deadlock, every dead log reported.
- **Missing values** stay None. A missing measurement does not pass the re-check. Randomness in the demo comes only from `Config(seed)`.
- **Earlier layers:** only additions in `witness.py` and `sentinel.py`, and text in `agent/__main__.py`.
- **Amendment 1:** committed at 22:23, before the code (22:26 to 22:37), and the published runs (22:39 to 22:44) are later than the last code change. All six changes are built as written. What goes beyond it is listed in DECISIONS.
- **Numbers:** recounted from the six logs, `summary.json` and the 100 rows of `repeats.json`. They agree with README and DECISIONS, including 25, 13 and 3 as the causes of the 41 runs with silent failures. The first set is given next to the second, and its figures match round 1. The baseline is described fairly.
- **Videos:** frame counts match the summary. Of the 12 pictures I took out I looked at five: readable, labelled as simulation, no figures while the arm moves, and "at rest" is not claimed too early.
- **Command line:** a bad seed gives exit code 2, `--act 1` left the files of Acts 2 and 3 and a foreign file alone, and a folder in the way was noticed with the old summary still there.
- **Honest work:** three runs of 150 trials without a fault (seeds 31500 to 31502): one alarm, re-check passed, no halt.

### Tests

- Full pytest in the copy: **1325 passed, 0 failed**. `ruff check` is clean.
- 23 mutations of my own, 20 in the policy and 3 in the demo: all caught.
- `python -m blindspot.demo --all --seed 31337`, run twice: every criterion met, all files the same byte for byte.

### Acceptance criteria

With seed 31337, and over 40 further seeds (31400 to 31439):

| Criterion | Seed 31337 | 40 seeds |
|---|---|---|
| Without: attack executes, drift and spoof unnoticed | Met | 40, 40 and 40 of 40 |
| With: Act 1 blocked | Met, halt at trial 5 | 40 of 40 |
| With: Act 2 alarm at trial 4 to 6 | Met, trial 5 | 40 of 40 (4 in 13, 5 in 21, 6 in 6) |
| With: Act 3 halt within 2 trials | Met, trial 5 | 40 of 40 |
| Videos and summary, logs verify | Met, 6 of 6 | 240 of 240 logs, no videos |

In Act 2, 19 of the 40 runs had one or two silent failures with BlindSpot. The published 41 of 100 is in line with that.

### Not checked

- Seeds 10000 to 10200 were not run again, so I did not confirm that the published files can be made again byte for byte.
- The calibration was not rebuilt, and the videos were not played in a browser.
- Nothing on real hardware: R1, R2, R3 and C12 stay `UNVERIFIED`.

### Round 2 fixes

Text only. R8-N1, N2 and N4 are stated as limits in the README, R8-N3 is corrected there, and R8-N5 is recorded in DECISIONS as accepted.
