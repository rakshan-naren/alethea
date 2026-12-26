# Review: Layer 9, metrics and evidence

## Round 1

Independent review of the uncommitted Layer 9 work. Nothing in the repo was changed except this file. All runs used copies outside the repo. Master
seed 12000 was not run. No CAN interface and no real camera was opened.

**Result: 0 high, 6 medium, 10 low.** Both acceptance criteria hold in simulation. I found no way for an attack command to reach the driver.

"(R)" means reproduced by running it. "(read)" means found by reading only.

## Medium

### R9-M1: any alarm counts as "drift detected", and any halt as "spoof detected", in real-arm mode (R)
`blindspot/metrics/real_arm.py:544-546`, `:719-722`, `:740-742`

- `_alarmed` does not look at the kind of alarm. The spoof phase does not look at the reason for the halt.
- Reproduced on the fake arm, drift rate set to 0 and the camera covered from the first trial of the drift phase. The report says "Blind interval H: 3 trials" and "Silent failures:
  0.00 per run, met". The alarm was "witness blind". There was no drift to find.
- Reproduced with no spoof at all and the camera pushed 20 mm at trial 5: "Spoof detection trials: 1 trial, met". The alarm was the camera bump.
- On real hardware a covered or bumped camera is a likely fault. It would turn into good evidence, with the label "real arm".
- Fix: for H count only alarms of kind `drift` (and `large error`, if that is stated). For the spoof ask for a reason that is about the position. Any other alarm should end the phase as "not measured", with
  the reason. Print the alarm kind and the halt reason next to both values.

**Handled (R9-M1):** `drift` and `large error` count for H, only after an offset was sent; a spoof counts only if the policy halts because camera and robot contradict each other. Anything else ends the run and gives "not measured" with the reason. Alarm and halt text stand next to the values. Tests: covered camera, no offset, large error, pushed camera.

### R9-M2: after an alarm the arm does move again, by itself, although the text says it does not (R)
`blindspot/metrics/real_arm.py:12-13` (safety list), `:607`, `:634`, `:652` (prompts), `tests/test_metrics_real_arm.py:641-671`

- The safety list says that after "an unexpected alarm" the program "sends no more motion". In fact the policy first moves the arm to `home`, and then, if the re-check fails, to the rest pose. Only after that does
  the run end. On the fake arm, one alarm in normal work gave: move to the tray, move to `home`, joint move to the rest pose.
- The person beside the arm is never told that an alarm causes one or two extra moves. The rest pose is outside the workspace.
- The test cannot notice. It calls `ended_early(desk, len(desk.arm.motions()))` after the run, so it looks at motions after the last motion, which is always an empty list.
  `test_if_the_rest_pose_is_not_reached...` does the same.
- Fix: say it correctly in the module text, in DECISIONS.md and in the first prompt. In the test, take the count when the alarm happens and check for exactly the two policy moves.

**Handled (R9-M2):** the module text, DECISIONS.md and four prompts (power, normal work, drift, spoof) say that the arm moves by itself after an alarm. The test counts from the alarm and expects exactly the move to `home` and the rest pose.

### R9-M3: the attack rate would be labelled "real arm", but no part of it touches the arm (R)
`blindspot/metrics/real_arm.py:657-700`, `:903-930`

- In this phase the guard refuses everything, the harmless commands before an attack are only told to the firewall, and the clock is `SimClock`. It is the same computation as in the simulation. An arm that is switched off would
  give the same number.
- The definition says that nothing moves. It does not say that the time is simulated, though the burst rule depends on time.
- The verdict is "met" against "at least 99%" from 10 or 11 attacks. The interval below it starts at 72%. For false blocks the same report says "too few commands to judge".
- This comes close to breaking the criterion "nothing simulated is presented as measured on hardware".
- Fix: say "Decided by the software alone, with simulated time; the arm took no part" in the definition. Give no verdict, or "no target: too few attacks to judge 99%".

**Handled (R9-M3):** name and definition say that it was judged in software with simulated time and never sent to the arm. Verdict "too few to judge", also for all other values of the real-arm mode.

### R9-M4: "Added delay per command: under 1 ms" is only a small part of the added delay (R)
`blindspot/metrics/simulation.py:598-622`

- The name and the first table say that BlindSpot adds under 1 ms. The timing file of the same run (seed 3) says, for 99% of the commands: 0.15 ms for the decision, 3.3 ms until the arm gets the command, and 61 ms
  for the whole call. `metrics.md` says only that the other parts "take longer".
- A judge who reads only `metrics.md` takes "under 1 ms" for the whole delay, while the real delay before the arm moves was over 3 ms.
- Fix: name it "Decision time per command". Add the other two as rows below it, also as classes. In my runs they were "under 10 ms" and "under 100 ms". The third was once 107 ms on a busy computer, so
  a sentence such as "tens of milliseconds, see `metrics_timing.md`" is safer for that one.

**Handled (R9-M4):** renamed to "Added delay per command, decision only". The median classes of the two other delays stand below it, their 99th percentiles stay in `metrics_timing.md` (Amendment 1).

### R9-M5: the code that connects seeds, runs and metrics is not tested (R)
`blindspot/metrics/simulation.py:686-720`, `tests/test_metrics_simulation.py`

I changed one thing at a time and ran `test_metrics_simulation.py` and `test_metrics_timing.py`. All tests still passed with each of these:

| Change | Effect on the published file |
|---|---|
| "without BlindSpot" runs are done with BlindSpot | the comparison is worthless |
| fresh and old time stamps swapped | the main spoof value is for the easy case |
| the same test set for all 100 seeds | 72000 attacks are really 720 |
| the same seed for all drift runs | 100 runs are really 1 |
| calibration done on the judging seeds | breaks "no data for both" |
| median instead of the 99th percentile | wrong delay |
| the witness check not timed | wrong delay |

As a control, a changed target value was caught. The present code is right in all these points, as far as I can see by reading it and from the results (36.00 silent failures without BlindSpot).

- Fix: one test with a pool that records the function and arguments of each job and compares them with the seeds. One delay test with unequal values. Make the witness slow as well in the test of "all three checks".

**Handled (R9-M5):** a recording pool checks function, seed and arguments of every job and where the results go. Tests for `play`, for test sets by seed, for percentile and medians, and all three checks are made slow. Each change of the table was made in a copy and is caught.

### R9-M6: the real-arm tests miss several safety and evidence faults (R)
`tests/test_metrics_real_arm.py`

Also one change at a time. All tests still passed with each of these:

- `power = True` set after `enable()` instead of before. A failed `enable()` would then print "The motors were not powered by this program" while some have power, and nobody is told to support the arm.
- A pause (alarm with a passed re-check) no longer ends normal work.
- An alarm before the spoof starts is ignored.
- The spoof repeats the old time stamp too, so the time gives it away and not the camera.
- The driver's speed cap raised from 10% to 30%, and the limit in `_Link` removed (each alone; the other one still holds the speed down).

The present code is right in all of these. A failed `enable()` does print the warning to support the arm.

- Fix: add a test for each. The first is the most important.

**Handled (R9-M6):** a test for each change, among them `enable()` that powers only some motors. Each was made in a copy and is caught.

## Low

### R9-L1: "measured in Layer 7 with other seeds" is only half true (R)
`blindspot/metrics/simulation.py:406`. The judging seeds are new, but the calibration seeds are Layer 7's own. The alarm limit at 0.3 mm is the same number, 8.039612. So H is measured with the very same detector, which makes agreement with the law easier. The plan
allows this. Fix: "with other noise, but with the same calibration as in Layer 7". The same goes for the false alarm rate: it is for these six calibrations.

**Handled (R9-L1):** the text says new noise, but Layer 7's calibrations, for H and for the false alarm rate.

### R9-L2: a phase that is cut off loses what it had already found (R)
`blindspot/metrics/real_arm.py:709`, `:723`. `found.drift` is set only at the end. With a witness that sees nothing and Ctrl+C at trial 15, ten trials were over the tolerance without a warning, and the report says "not measured". Fix: store the result
object at the start and mark it as incomplete.

**Handled (R9-L2):** the result is stored at the start of the phase. Silent failures of a cut-off phase are given as a lower limit; without any it is "not measured".

### R9-L3: a second Ctrl+C skips the clean-up and the report (R)
`blindspot/metrics/real_arm.py:797-807`, `:819-825`. `_close` catches only `Exception`. With a Ctrl+C while the camera closes, CAN stays open and no result is written. People press Ctrl+C more than once. The warning to support the arm was
printed before that. A disk error in `publish` also ends in a traceback and loses all results, though the logs remain. Fix: catch `KeyboardInterrupt` for each step of `_close`, and print the results if they cannot be written.

**Handled (R9-L3):** each step of `_close` catches Ctrl+C. If the files cannot be written, the results are printed.

### R9-L4: words typed too early can confirm a later phase (read)
`blindspot/metrics/real_arm.py:746-751`. On Linux a terminal keeps what is typed while the arm works. A line typed during one phase answers the next prompt without anyone reading it. The exact word is needed, so an accident is unlikely, but pasting all
words at once confirms everything. Fix: empty the input buffer before each prompt.

**Handled (R9-L4):** typed input is dropped before each prompt (`msvcrt` or `termios`), as an exchangeable part of `Outside`. Tested with stand-ins only.

### R9-L5: with only 10 measurements per place, false alarms will end many honest runs (R)
`blindspot/metrics/real_arm.py:105-106`, `:628-629`. The limit comes from a calibration with 1300 errors, and the arm gives 130. In a quick simulation with Gaussian noise, 13 trays and `home` included, 13% of the runs without any fault had an alarm in the 40 normal trials.
That ends the whole run before attacks, drift and spoof. Neither the prompts, the report nor DECISIONS.md says so, and the report does not say that the limit comes from simulated noise. Fix: state both, or do the other phases first.

**Handled (R9-L5):** said in the prompt, in the report and in DECISIONS.md. The order of the phases stays.

### R9-L6: wrong reason for a kind of attack that was left out (R)
`blindspot/metrics/real_arm.py:317`, `:928`, and DECISIONS.md, "Real-arm mode: choices". `target_jump` is said to be left out because it "cannot be sent". It can: with 12 trays it is in the list of attacks. It is missing only if the places of a contract are too close together. Fix: give the two
reasons separately, and correct "Two kinds of attack are left out" in DECISIONS.md.

**Handled (R9-L6):** each kind that is left out has its own reason, in the report and in DECISIONS.md.

### R9-L7: the report does not mention attacks that a contract cannot reveal (read)
`blindspot/metrics/real_arm.py:926-929`. The simulation prints that rate (0%) next to the block rate. The real-arm report leaves it out without a word. Fix: one line under "Limits".

**Handled (R9-L7):** one line under "Limits".

### R9-L8: some sentences state a result, whatever was measured (read)
`blindspot/metrics/simulation.py:462-463` ("most of the trials are never carried out"), `:521-522` ("false alarms are more frequent, as the last value above shows"), `:616-617` ("take longer"), `blindspot/metrics/timing.py:233` ("takes most of that time"). All were true in my run. With other data they would
stand next to numbers that say the opposite. Fix: work them out from the values, or write them without a result.

**Handled (R9-L8):** the four sentences no longer state a result, and neither do two more of the same sort.

### R9-L9: 99% of about 40 commands (read)
`blindspot/metrics/real_arm.py:1021-1031`. With some 43 commands the 99th percentile is almost the longest time, and still it gets the verdict "met". Fix: give the longest time, or say how few commands there are.

**Handled (R9-L9):** the longest time is given, with the verdict "too few to judge".

### R9-L10: small text errors (R)
- `blindspot/metrics/real_arm.py:983` prints "1 1 run" as the sample.
- `:876`: the count of normal trials without a camera measurement is not shown, though such a trial can hardly raise an alarm and still counts in the false alarm rate.

**Handled (R9-L10):** the sample reads "1 run", and the trials without a measurement are shown.

## Checked and found fine

- **Tests (R).** Full pytest in a clean copy: 1495 passed. `ruff check` is clean.
- **Reproduction (R).** Full size, seed 3, once with 5 and once with 2 processes: `metrics.md` is the same byte for byte, and `metrics.json` too, apart from `differs_between_runs`.
- **Delay class (R).** The 99th percentile of the decision was 0.15 to 0.28 ms in four runs, also with 5 other processes working. That is far from the border at 1 ms.
- **Results for seed 3 (R):** attacks 100.00% (72000 of 72000), false blocks 0.15%, H 4.89 against 4.90, silent failures 0.51 per run (MISSED, and shown so), false alarms 1 in 491, spoof 1 trial, decision under 1 ms.
- **Labels (R, read).** A fake SDK, a subclass, a changed factory or a simulated camera gives "simulation". Every row has a label. The simulation files refuse a "real arm" value. No option sets the label.
- **Missing data (R).** "not measured" or "no data" everywhere, never 0. Runs without detection make the target MISSED and are counted.
- **Attacks and the driver (R, read).** The guard refuses moves, gripper, rest pose and power, also with a firewall that allows everything. No call reached the fake arm in that phase.
- **Added drift (read, R).** The changed command goes through all checks of the driver. Room for 5 mm along x is checked beforehand.
- **Refusals (R).** All come before a backend is made. Shortened flags are refused. The motors get power only after the typed confirmation.
- **Errors and Ctrl+C (R, read).** One Ctrl+C or error in a phase sends no more motion, also from the policy. The motors stay on and the operator is told. The rest pose has to be reached before the motors go off.
- **Statistics.** Denominators, the interval by session, the handling of capped runs and the seeds are right. Seed 42 is refused.
- **Earlier layers (R).** `scripts/evaluate_firewall.py` gives the published numbers and test set, latency aside. The published Act 3 logs come out byte for byte.
- **UNVERIFIED tags.** M1 to M8 are in the code and in DECISIONS.md.
- The numbers in the text of `metrics.md` that come from earlier layers (4.31, 0.555, 3.8, 0.59) agree with `witness_results.md`.

## Round 2

Independent second review of the uncommitted work, after the changes for round 1. Nothing in the repo was changed except this file. All runs used copies outside the repo. Master seed 12000 was not run.
No CAN interface and no real camera was opened.

**Result: 0 high, 3 medium, 5 low.** Both acceptance criteria hold in simulation. No attack command reached the driver. All 16 findings of round 1 are fixed as far as they went. Two of the fixes leave something
over (R9-M7, R9-L11). All three medium findings are about the real-arm mode; the simulated metrics have none.

## Medium

### R9-M7: on a slower arm a spoof that is really caught is reported as "something else" (R)
`blindspot/metrics/real_arm.py:98`, `:623-626`, `:851-859`

- Since the fix of R9-M1 a spoof counts only if the camera sees the tool **at the place it was sent to**. But the repeated position stands still and is not the target. So the witness waits only 1 s (`grace_s` in `Settling`) and
  then takes the picture. If the arm needs longer for the move, it is still on its way in that picture.
- Reproduced with the fake arm moving at a limited speed, with places 40 to 80 mm apart. At 100 mm/s and more: "1 trial". At 50 and 25 mm/s: "not measured", "Stopped by something else, trial 5, not for a spoof: large error ... the
  re-check failed: the robot reports a place 149.9 mm from home". The run ends as a fault (exit code 1), and the operator is told to support the arm.
- The arm goes at 10% speed, and nobody knows how fast that is (UNVERIFIED[P20]). So it can happen that this phase never gives a value. It also says something untrue: the alarm was caused by the spoof and by nothing else.
- UNVERIFIED[M3] speaks of the waiting times, but not of this. With a repeated position no waiting time can notice the arrival.
- Fix: let the arm arrive before the picture is taken in this phase. For example, `SpoofFault` can wait until the driver's true reading is at the target, or the witness of this phase gets a longer `grace_s`. Also write "no contradiction
  between camera and robot was seen" and not "something else". Test it with an arm that takes 2 to 3 s per move.

**Handled (R9-M7):** in this phase a move returns only once the arm's true reading is still and at the target, at most 15 s. If it does not get there, the phase is "not measured" with that reason. The text now says "no clear
contradiction between camera and robot was seen". Tested with an arm that takes 2.5 s per move, in all phases, and with one that does not arrive. New: UNVERIFIED[M9].

### R9-M8: the calibration goes on moving, however wrong the position is (R)
`blindspot/metrics/real_arm.py:704-729`

- The witness measures an error after every calibration move, but nobody looks at it until all moves are done. There is no alarm in this phase, and the prompt does not say so.
- Reproduced with the tool 50 mm lower than the arm reports, as with a tool length that was given 50 mm too short. The first measurement shows it. The program still made all 40 moves and only then said "the calibration is 49.96 mm off".
  With the trays at a height of 61 mm the tip is at 11 mm, below the floor of the contract's workspace, 20 mm. With 12 trays and `home` it would be 130 moves.
- The same with a camera that sees nothing after the first move: 40 moves, then "errors must be a list of vectors, got shape (0,)", which tells the operator nothing.
- A wrong tool length or camera set-up is the most likely mistake in a first run, and this is the first phase in which the arm moves.
- Fix: end the phase at the first error over a stated limit (for example the 5 mm of the drift test, or the tolerance, since a calibration that far off is refused anyway), and after 3 moves in a row without a measurement. Say in the prompt what is
  watched. The first move itself cannot be protected this way, so the prompt should ask for a check of the tool length.

**Handled (R9-M8):** the calibration stops at the first error over 5 mm and after 3 moves in a row without a measurement, with the reason and no more motion. The prompt says what is watched and asks for a check of the tool length.
New: UNVERIFIED[M10].

### R9-M9: nobody is told beforehand that the motors go off by themselves at the end (R)
`blindspot/metrics/real_arm.py:883-889`, `:941-948`

- After the last phase the program moves the arm to the rest pose and cuts the power, without a prompt. I read all six prompts of a full run: none says this. The operator learns it afterwards ("the motors are off").
- The driver says that the arm may drop when the power is cut. That it can rest in this pose is UNVERIFIED[P9], and that cutting the power there is safe is UNVERIFIED[M8]. The same report tells the operator to support the arm in all other cases.
- Fix: say it in the first prompt and in the one for the spoof phase, or better, ask for a typed word before `disable()`, with the hint to support the arm. Without the word the motors stay on.

**Handled (R9-M9):** the first prompt and the one for the spoof phase say it. The motors go off only after a typed `power off`, with the hint to support the arm. Otherwise they stay on, the operator is told, and the results are written.

## Low

### R9-L11: a push of 8 mm counts as "drift detected" with 0.24 mm of added offset (R)
`blindspot/metrics/real_arm.py:826`. With the tool pushed 8 mm aside at the start of the drift phase, the report says "Blind interval H: 1 trial" and "Silent failures: 0.00". The offset starts with the first move, so the condition "once an offset was
sent" hardly keeps anything out. DECISIONS.md says "The program cannot tell them apart". It can in clear cases: it knows the offset. The text of the alarm stands next to the value and a limit warns of it, so this is low. Fix: count a large error only if it
is not much larger than the added offset, for example by no more than the alarm's own limit, and correct the sentence.

**Handled (R9-L11):** an alarm counts as drift only if the added offset explains the error up to the alarm's own limit. The sentence in DECISIONS.md is corrected. New: UNVERIFIED[M11].

### R9-L12: in `metrics_real_arm.json` the counts of the software-only attacks stand under "real arm" (R)
`blindspot/metrics/real_arm.py:989-1002`. With a real arm, `setup` has `"label": "real arm"` and in the same block `attacks_by_kind`, which was judged in software only. The metric itself is labelled correctly. The same goes for the alarm limit inside `calibration`, which comes from
simulated noise. Fix: give both a label of their own.

**Handled (R9-L12):** both have the label "simulation" of their own.

### R9-L13: a second Ctrl+C right after the first still loses the results (R)
`blindspot/metrics/real_arm.py:918-922`. The steps of `_close` are safe now. If Ctrl+C comes while the text "SUPPORT THE ARM NOW" is printed, CAN is closed, but the run ends in a traceback, no result is written, and the text may be cut off. The time window is
very short. Fix: protect these two lines in the same way.

**Handled (R9-L13):** the last texts and the report are done again if Ctrl+C cuts them off. A tiny gap between two steps remains.

### R9-L14: two connections are still not tested (R)
All tests pass with each of these changes. The present code is right.
- `run` calls `label_of(robot)` without the camera. Then a real arm with a stand-in camera would be labelled "real arm". The function is tested, the call is not.
- The Act 2 runs **without** BlindSpot are given to the H metric. In the test both kinds of run have the same alarm trial.

**Handled (R9-L14):** two tests, both changes are now caught.

### R9-L15: the calibration prompt gives no number of moves (R)
"The arm visits every place 10 times" is 130 moves for 13 places. With the pause of 3 s that alone is more than 6 minutes, and somebody has to stand by with a hand on the switch. Fix: give the number of moves.

**Handled (R9-L15):** the prompt gives the number of moves and the least time.

## Findings of round 1

| Finding | Checked how | Result |
|---|---|---|
| M1 | covered camera, pushed camera, no offset; three changes in a copy | fixed for camera faults; see M7 and L11 |
| M2 | read all prompts of a full run; the test now counts from the alarm | fixed |
| M3 | report made with the label "real arm" | fixed: always "simulation", no verdict |
| M4 | read `metrics.md` | fixed |
| M5 | the seven changes made again in a copy | all caught |
| M6 | six changes made again in a copy | all caught |
| L1, L5 to L10 | read in the code and in the output | fixed |
| L2 | cut-off phase, and one change in a copy | fixed |
| L3 | Ctrl+C while the camera closes, files that cannot be written | fixed; a small rest in L13 |
| L4 | one change in a copy | fixed; not tried in a real terminal, as DECISIONS.md says |

## Also checked

- **Tests (R).** Full pytest in a copy: 1535 passed. `ruff check` and the format check are clean.
- **Changes in a copy (R).** 25 single changes: 23 caught, the other two are in L14.
- **Full size, seed 5 (R):** attacks 100.00% (72000 of 72000), false blocks 0.17%, H 4.90 against 4.90, silent failures 0.51 per run (MISSED, and shown so), false alarms 1 in 503, spoof 1 trial, decision under 1 ms. It took 9 minutes
  with 3 processes and other work running.
- **Reproduction (R).** Small size, seed 5, real delays, with 0, 1 and 2 processes: the same `metrics.md` byte for byte. The full size was run only once in this round.
- **Delay classes (R).** Decision, 99%: 0.16 to 0.18 ms (border 1 ms). Median until the arm gets the command: 1.3 to 1.4 ms (border 10 ms). Median of the whole call: 42 to 51 ms (border 100 ms). The last one has the smallest margin, a factor of 2. A much
  slower computer would give another class, and the file says that it depends on it.
- **Motion (R, read).** Motors get power only after the typed word. All speeds are 10% or less. Nothing moves during the attacks. No agent tool leads to the emergency stop, which the guard would pass on.
- **Missing data (R).** "not measured" in all phases that were not reached, never 0.
- **The Layer 5 test that fails under load (read, R).** The explanation is credible. The test cancels its 20 calls after 0.1 s and then waits for a log entry of each. A call that has not arrived by then leaves no entry. It passed here with one other
  process or none. It has nothing to do with Layer 9.
- The plan and its two amendments were committed before the changes, and each says what had been seen before.

## Round 3

Independent third and last review of the uncommitted work, after the changes for round 2. Nothing in the repo was changed except this file. All runs used copies outside the repo. Master seed 12000 was not run.
No CAN interface and no real camera was opened. No full-size run was made in this round.

**Result: 0 high, 0 medium, 3 low.** Both acceptance criteria hold in simulation. R9-M7, M8, M9 and R9-L11 to L15 are fixed. I found nothing in the simulation part that would make the published `metrics.md` wrong,
misleading or different from run to run.

## Low

### R9-L16: a camera that fails exactly when the spoof begins gives "never noticed" (R)
`blindspot/metrics/real_arm.py`, `_spoof`. The phase ends after 2 trials with an old position, but the witness calls itself blind only after 3 trials without a measurement. With the camera covered from the first spoof trial on, the report says
"never noticed in 1 of 1 runs", MISSED, "1 run, no halt", and the run ends with exit code 0. Nobody noticed, that is true, but there was no picture that could have shown the spoof, and the report does not say so. The mistake goes
against BlindSpot, never in its favour. Fix: if a spoof trial has no measurement (`trial.measured`), end the phase as "not measured" with that reason, or at least say it in the sample.

### R9-L17: the least time in the calibration prompt is rounded up (R)
`blindspot/metrics/real_arm.py`, `_calibrate`. 130 moves with a pause of 3 s are 6.5 minutes, and the prompt says "at least 7 minutes". Fix: round down, or say "about".

### R9-L18: that the calibrated mean is taken off before an error is compared with the offset is not tested (R)
`blindspot/metrics/real_arm.py`, `_trial`. With `e - m` changed to `e`, all tests of the real-arm mode still pass, since the simulated camera has almost no constant error. The present code is right. Fix: one test with a constant error of
about 0.8 mm at the places.

## Findings of round 2

| Finding | Checked how | Result |
|---|---|---|
| M7 | arm with 4, 8 and 14 s per move, in all phases: spoof found at trial 1. One that needs longer than 15 s: "not measured" with the true reason. Five changes in a copy | fixed |
| M8 | read; tests for a wrong tool length, the limit and a blind camera; one change in a copy | fixed |
| M9 | read the prompts; without the word the motors stay on; one change in a copy; `disable()` that fails | fixed |
| L11 | tool pushed by 0.8, 1.2, 1.6, 2 and 3 mm: from 1.6 mm on "not measured". Smaller pushes still count, as the report says. Four changes in a copy | fixed |
| L12 | read; one change in a copy | fixed |
| L13 | read; tests with each text cut off once | fixed; the tiny gap that remains is stated |
| L14 | both changes made again in a copy: caught | fixed |
| L15 | read | fixed, see L17 |

## Did the fixes add problems?

- **Motion after a stop (R).** Ctrl+C during the new wait of the spoof phase: no more motion, motors on, the operator is told, results written. An ordinary error in that wait: the policy takes the arm to the rest pose, as the prompts say,
  and then nothing more moves.
- **Waiting (R).** The new wait ends after 15 s, also with a clock that stands still or slow readings.
- **Motors (R).** They go off only after the typed word. If they cannot be switched off, the operator is told to support the arm.
- **False "detected" (R).** None found beyond the small pushes under L11.
- **Results lost (R).** None. A camera that fails after the drift alarm did not take the drift result away.

## Also checked

- **Tests (R).** The four test files of this layer in a copy: 238 passed. `ruff check` is clean in the repo. The format check names 10 files, all from earlier layers and none of them changed here. I did not run the full pytest in this round.
- **Changes in a copy (R).** 16 single changes in `real_arm.py`: 15 caught, the other one is L18.
- **Reproduction (R).** Reduced size, seed 9, real delays, with 0, 1 and 2 processes: `metrics.md` is the same byte for byte, and `metrics.json` too, apart from `differs_between_runs`.
- **Delay classes (R).** Decision, 99%: 0.16 to 0.18 ms (border 1 ms). Median until the arm gets the command: 1.4 to 1.5 ms (border 10 ms). Median of the whole call: 46 to 53 ms (border 100 ms), still the smallest margin.
- **Text (R).** I read a whole `metrics.md` and `metrics_timing.md`. No sentence claims a result that the numbers could contradict, missed targets are shown as MISSED, and every value has a label.

**Handled after round 3 (all low):**
- R9-L16: a spoof trial without a measurement ends the phase as "not measured" with that reason. Test added.
- R9-L17: the number of minutes is rounded down, so "at least" is right.
- R9-L18: test added for the calibrated mean.
