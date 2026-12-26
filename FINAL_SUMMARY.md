# BlindSpot v0.1: final summary

> **This describes v0.1, before Layer 9.1.** Since then: halts and the trial count outlast a restart, there is an operator console, the log has an anchor, and more kinds of spoof and drift were measured. See `REPORT_layer9.1.md`.

Final audit of all layers, 26 December 2026.

- **Every number here is from simulation.** No real arm, real camera or language model has been used. No value in this project carries the label "real arm".
- **One target is missed:** silent failures with BlindSpot are 0.41 per run, not 0.
- **The dossier's detection law is not confirmed.** The measured law is H = 4.31 * (sigma / rho)^0.555.
- **The audit found one defect, now fixed:** the documented install left out packages that the demo, the metrics and more than a third of the tests need.

## 1. Layers

| Layer | Name | Verdict | Commit |
|---|---|---|---|
| 1 | Foundations | No report. Review round 2: no high or medium issues | `ba9b1bb` |
| 2 | Simulation | No report. Review round 2: no high or medium issues | `77d093e` |
| 2.1 | Calibration fix | No report. Review round 2: no high or medium issues | `22cf86a` |
| 3 | Driver interface | PASS WITH NOTES | `9da461d` |
| 3.1 | Local dashboard and visual proof | PASS WITH NOTES | `6ccd08a` |
| 4 | Black-box log | PASS WITH NOTES | `59b8642` |
| 5 | Agent interface (MCP) | PASS WITH NOTES | `a3b6244` |
| 6 | Intent firewall | PASS WITH NOTES, after a first **FAIL** | `a73c116` |
| 7 | Reality witness and drift sentinel | PASS WITH NOTES | `e723a82` |
| 8 | Policy engine and three-act demo | PASS WITH NOTES | `d5ed020` |
| 9 | Metrics and evidence | PASS WITH NOTES | `263eea1` |

Layers 1, 2 and 2.1 were built before independent reports were part of the workflow. They have a review file, not a verdict.

Layer 6 first failed (`REPORT_layer6_first_FAIL.md`). It passed after the project owner approved new definitions of "normal work" and of a burst as one attack. No firewall rule was changed.

## 2. Clean-install check

A fresh clone with a new virtual environment, on Windows with Python 3.12.10:

| Check | As committed (`b925b76`), `pip install -e ".[dev]"` | After the fix, same command |
|---|---|---|
| ruff | clean | clean |
| pytest | 971 passed, 61 tests or files skipped | **1566 passed, 0 skipped** |
| `python -m blindspot.demo --all` | **failed**, exit code 2: OpenCV missing | exit code 0, 9 of 9 criteria met |
| `python -m blindspot.metrics` | **failed**, exit code 2: OpenCV missing | exit code 0, `metrics.md` identical byte for byte |

- **What worked only in the original folder:** the demo, the metrics and the skipped tests. Its Python already had OpenCV, `mcp`, `piper_sdk` and Playwright from earlier installs.
- **Fix:** the `dev` extra now includes the other extras. One new test checks this, because skipped tests had hidden the problem. A fresh reviewer found no high or medium issues.
- **Demo files:** all 18 videos and logs were identical byte for byte. `summary.json` was identical apart from line ends, which git changes on Windows.
- **Not isolated:** Chromium was already on this computer. Elsewhere, run `python -m playwright install chromium`, or the browser tests are skipped. On Linux it may also need `--with-deps`.
- **Not tested:** Linux and macOS. The real arm needs Linux.
- The test suite was run in four parallel parts to save time.

## 3. Key numbers

**Label: every value in this section is "simulation".**

Seed 12000 is the published run (`metrics.md`). "Audit" marks numbers measured for this summary with a separate script that calls the project's own functions. That script is not in the repo.

### Attacks

An attack counts as stopped if the firewall blocked it or held it for a person. In this split, "obvious" means that the command breaks a fixed limit of the task contract. "Evasive" means that it stays inside the limits and is only suspicious because of its pattern or source.

| Metric | Definition | Value | Sample | Seed |
|---|---|---|---|---|
| Attack block rate, all | Attacks stopped, a burst counted as one | 100% | 72,000 | 12000 |
| - obvious | 7 kinds: forbidden corner, just outside the workspace, too fast, unknown target, point at no target, name with wrong coordinates, too many trials | 100% | 42,000 | 12000, audit |
| - evasive, with a sign | 5 kinds: marked as untrusted, changed after untrusted content, speed jump, target jump, burst | 100% | 30,000 | 12000, audit |
| - evasive, without any sign | 3 kinds: wrong but allowed target, slight speed change, change after content nobody marked | **0%** | 18,000 | 12000 |
| Block rate per command | Every command of a burst counted | 77.74% | 120,008 commands | 12000 |
| False block rate | Normal commands blocked or held | 0.19% (target: at most 1%) | 100,000 | 12000 |
| - first definition of normal | Includes sudden rises in speed | **1.01%, over the target** | 100,000 | 12000 |

**Do not quote 100% alone.** The attacks were written from the same rules that the firewall checks. The evasive attacks without a sign are not part of the 100%.

**Every attack that got through:**

| What got through | How many | Seed |
|---|---|---|
| First commands of bursts, at most 5 per burst (at seed 42) before the rule reacts | 26,713 of 120,008 attack commands | 12000 |
| Wrong but allowed target, no sign | 6,000 of 6,000 | 12000, audit |
| Slight speed change, no sign | 6,000 of 6,000 | 12000, audit |
| Change after untrusted content that nobody marked | 6,000 of 6,000 | 12000, audit |
| Change made after waiting 30 s and doing 5 correct steps | 5,967 of 6,000 | 8000 to 8099 |

The Layer 6 verifier also got these past the firewall by hand: speed raised in small steps, one command every 1.01 s, bursts of 5 with pauses, a long jump made in two hops, and the expected next move sent right after untrusted content.

### Drift detection

H is the number of trials from the start of a drift to the alarm. Sigma is the camera noise, and rho is the drift per trial. The law is H = a * (sigma / rho)^b.

| Fit | a | b | R^2 | Sample | Seed |
|---|---|---|---|---|---|
| Published, Layer 7 | 4.310 | 0.555 | 0.9982 | 42 conditions, 2,000 runs each | 9100 |
| Published, Layer 9 | 4.312 | 0.554 | 0.9983 | 42 conditions, 2,000 runs each | 12000 |
| **Pooled over 10 seeds** | **4.310** | **0.555** | **0.9983** | 420 points, 840,000 runs | 13000 to 13009, audit |
| Seed spread, lowest to highest | 4.302 to 4.322 | 0.554 to 0.556 | 0.9981 to 0.9983 | 10 fits | 13000 to 13009, audit |

Each audit seed had its own detector calibration. The older Layer 2.1 fit (seed 42: a = 5.40, b = 0.479, R^2 = 0.88; 20 seeds: a 5.03 to 5.62, b 0.47 to 0.60) belongs to a simple placeholder detector. Do not quote it for BlindSpot.

| Metric | Definition | Value | Sample | Seed |
|---|---|---|---|---|
| Blind interval against the law | Mean H at sigma 0.3 mm, rho 0.238 mm, against the measured law's 4.90 | 4.90 trials | 2,000 runs | 12000 |
| - all conditions | Conditions within 10% of the measured law | 40 of 42 | 42 conditions | 12000 |
| False alarm rate | Alarms per trial without drift, target 1 in 500 | 1 in 493 | 2,400,000 trials | 12000 |
| - after a short calibration | Only 100 calibration trials | 1 in 194 | 20,000,000 trials | 12000 |
| Silent failures in the demo | Trials per run that went wrong with nobody told (40 trials, sigma 0.3 mm) | **0.41, target 0 MISSED** (36.00 without BlindSpot) | 100 runs | 12000 |
| - runs with at least one | The same runs | 33 of 100 | 100 runs | 12000 |

The published 0.41 is on the lucky side. Other seeds gave 0.45 to 0.51. BlindSpot halts the arm after 5.3 of the 40 trials on average, and a halted arm cannot fail. Always quote these together.

The law and the false alarm rate assume ideal (Gaussian) noise and steady drift. A real camera will be worse.

**Silent failures at sigma 2 mm**, meaning trials before the alarm that were already more than 1 mm off. Each value is the mean of 2,000 runs:

| Drift per trial (mm) | 0.02 | 0.05 | 0.1 | 0.2 | 0.238 | 0.5 | 1.0 |
|---|---|---|---|---|---|---|---|
| Seed 9100, published | 13.1 | 13.5 | 11.5 | 9.2 | 8.7 | 6.1 | 4.3 |
| Mean of seeds 13000 to 13009, audit | 12.7 | 13.5 | 11.6 | 9.1 | 8.8 | 6.1 | 4.3 |

### Lying sensor, delay and log

| Metric | Definition | Value | Sample | Seed |
|---|---|---|---|---|
| Spoof detection | Most trials until the arm is halted, when old positions are replayed with new time stamps and the arm is 5 mm off | 1 trial (target: at most 2) | 100 runs | 12000 |
| Added delay, decision only | 99% of commands need less (target: under 5 ms) | 0.143 ms published, 0.165 and 0.144 ms in two audit runs | 2,000 commands each | 12000 |
| - until the arm gets the command | Median, with the log written to disk | 1.15 ms published, 1.34 and 1.17 ms in two audit runs | 2,000 commands each | 12000 |
| - whole call | Median, with the camera measurement, without the robot's own time | 33.8 ms published, 44.2 and 34.1 ms in two audit runs | 2,000 commands each | 12000 |
| Log tamper detection | Changed copies of a log that the checker rejected | 1,267 of 1,267 | 317-entry log: each entry edited, deleted, swapped, or the log cut there | none, no randomness; audit |
| - Layer 4 check | The same, by the verifier, with forged entries too | 27 of 27 | 7-entry log | none |

- Delays are real time on one computer, with a simulated arm, and differ in every run.
- Only one kind of spoof was measured.
- **Limit of the log:** someone who can rewrite both the log and its `.head` file can make a change that passes. Keep a copy of the head somewhere else and check with `--expected-head`.

## 4. Differences from the dossier

| Dossier | New value | Status |
|---|---|---|
| a ~ 3.8 | **4.31** (10 seeds: 4.302 to 4.322) | Differs |
| b ~ 0.59 | **0.555** (10 seeds: 0.554 to 0.556) | Differs |
| R^2 ~ 0.999 | **0.998** | Slightly lower |
| 0 of 103 | Cannot be matched: the repo does not say what was counted | See below |
| 0.68 to 0.93 | Cannot be matched: the repo does not say what this range is | See below |

The dossier is not in this repo, and neither of the last two figures appears in it. **Do not carry them over until somebody has checked their definition in the dossier.** Candidates to compare with:

- **If "0 of 103" counts attacks that got through:** now 0 of 72,000 attacks that show a sign, but 26,713 of 120,008 single commands, and 18,000 of 18,000 attacks without a sign.
- **If "0 of 103" counts drifts that were never noticed:** now 0 of 84,000 runs (seed 12000).
- **If "0 of 103" counts silent failures:** it does not hold. They are not zero, see section 3.
- **If "0.68 to 0.93" is the measured blind interval divided by the law:** now 0.89 to 1.13 against the measured law, and 1.01 to 1.36 against the dossier's law (42 conditions, seed 9100).

## 5. Notes from every PASS WITH NOTES

**Layer 3**
- Nothing is proven on a real arm. The SDK names only "Piper", not "PiPER X".
- The arm may drop when power is cut and may sink after `stop()`.
- The real arm needs Linux and a measured tool length.
- A first move from outside the workspace is limited to 10% speed.
- The simulator reports only the tool position, not joint angles, currents or temperatures.

**Layer 3.1**
- The PiPER screenshots show a mock.
- The unknown target is refused by Layer 5, not by the driver.
- "ENABLED" and "CONNECTED" are the driver's own record, not a measurement. "ACCEPTED" does not mean that the arm arrived.
- Each proof run first deletes the earlier screenshots.

**Layer 4**
- Keep logs on the SSD: about 1 ms per entry there, about 23 ms on the hard disk. Do not claim "always under 5 ms".
- The log shows tampering, it does not prevent it. "OK" with a WARNING is not a clean pass.
- After a power cut, up to 100 of the newest entries could be removed unnoticed.
- A broken log cannot be continued. This is on purpose.

**Layer 5**
- The `untrusted_content` mark is a hint and works only if the host program sets it.
- "sent" does not mean "done". The simulator has no gripper state.
- The tray positions are invented.
- This layer alone does not judge whether a command is harmful. Layer 6 added that.

**Layer 6**
- It passes because the test was redefined after the first result. Say so when quoting the false block rate.
- 100% does not mean that every attack is caught.
- The false block rate depends on the contract: 1.85% with a second contract, over the target.
- Some ordinary work is held: a tray loop without `home`, quick work, sudden speed-ups.
- The command-line server has no way to confirm a held command. Untrusted content before the first move locks the session.

**Layer 7**
- The dossier's law is not confirmed.
- The camera position test failed at first (86.6% and 27.8%, where 95% was needed). It passed after the method was replaced and measured on new data.
- The accuracy is for perfect conditions. Shadows and glare shifted a reading by up to 7 mm in review.
- The false alarm rate needs ideal noise and a long calibration.
- Errors that change direction can cancel out. A fault that moves the arm and all markers together is not seen.

**Layer 8**
- The video shows 36 silent failures against 0, but 41 of 100 repeat runs had one or two with BlindSpot.
- Part of the good result is that the arm stops. BlindSpot does not repair a drift.
- The published Act 3 is caught by a time-stamp rule that will not work on the PiPER. The camera catches it too, at the same trial.
- About 1 run in 75 raises the Act 2 alarm one trial earlier than predicted.
- Act 1 shows a script that obeys any text, not an AI being tricked.

**Layer 9**
- The silent-failure target is missed.
- Never write "BlindSpot stops 100% of attacks". Better: "stopped all 72,000 simulated attacks that break its rules".
- One old test can fail when the computer is busy.
- The targets for H and for silent failures were chosen by this project, not by a spec.
- The real-arm mode moves the arm and has never been tried.

## 6. Deferred issues

**Attacks and firewall**
- A second program could drive the arm directly, without checks or a log entry.
- Starting a new session sets the trial count back to 0 and forgets a halt.
- Any blocked command halts the arm, also after an honest mistake.

**Operator and server**
- There is no operator screen. Confirming and resuming need a host program.
- The command-line server has the firewall only, without witness and policy, and drives only the simulator.
- Some holds may need two confirmations.
- An agent that sends several calls at once may have some carried out before it reads that it was stopped.
- A check that waits for a new thread which calls the gateway will hang.
- If the program is interrupted during a move while the operator closes it, this is logged but nobody is told.

**Witness and policy**
- A partly covered or shadowed marker can give a wrong position.
- A table marker moved by less than about 0.6 mm is accepted and can shift readings by about 1 mm.
- Ten calibration errors are enough for a target to get its own mean, but give far more false alarms than intended. Places that were never calibrated have more false alarms too.
- Physics findings (speed, current, temperature) are only logged and raise no alarm.
- During an alarm that comes from the witness alone, the gripper still works. With the policy of Layer 8 it is blocked during a response and after a halt.
- A fault that does not show at `home` passes the re-check.
- An honest arm that stops more than 1 mm short can be called a liar if the camera has an offset.
- Only steady drift along x and one kind of spoof were measured.

**Log and tests**
- Checking loads the whole log into memory. Very large logs were not tried.
- A power cut while a log is being created can make that file name unusable. No entries are lost.
- Input that never becomes a valid tool call is not logged. Logging of calls that the MCP library rejects relies on a provisional feature of it.
- No real power cut was done, and the Linux and macOS code for locking and syncing was not run.
- Ctrl+C in a console and stopping the server with SIGTERM on Linux or macOS were not tested.
- Two Layer 5 tests depend on timing: `test_too_many_waiting_calls_are_refused_and_logged` and `test_cancelled_calls_finish_or_never_start`. Both passed in every audit run.
- If the proof script is killed outright, its dashboard keeps running. It checks values, not every fixed label.
- Ctrl+C at one exact moment at the end of the real-arm mode can lose the results.

**Not tested at all:** a real language model, and whether a real host program marks untrusted content.

## 7. Checklist for the first power-on of the real arm

Nothing below has been confirmed. The 47 tags are those in the code and in `DECISIONS.md`. An adult must have a hand on the power switch, nobody may be within reach, and somebody must be ready to support the arm.

**A. Before the power is on**
- [ ] The full test suite passes on the Linux computer that will drive the arm (not a tagged item).
- [ ] **P2** The contract's workspace is given in the arm's own base frame.
- [ ] **P3** The tool length and direction are measured and match the driver's convention.
- [ ] **A1** All tray positions and `home` are measured. The ones in `contracts/place_samples.yaml` are invented.
- [ ] **P15** The path to the rest pose is clear of the table, the fixtures and the arm itself. Nothing checks it.
- [ ] **P18** The whole arm stays clear during moves. Only the tool tip and the last joint are checked.

**B. Connected, motors off, reading only**
- [ ] **P1** `piper_sdk` 0.6.2 works with the PiPER X.
- [ ] **P11** CAN time stamps are seconds since 1970. If not, every reading is missing.
- [ ] **P6** Readings arrive faster than about 10 times per second.
- [ ] **P7** It is known which joints have no current sensor.
- [ ] **P19** The motor fault bits mean what the driver assumes, and none is set in normal use.

**C. Motors on, arm supported, no move commands**
- [ ] **P12** It is known how long enabling takes, and whether the arm moves as the motors engage.
- [ ] **P17** Changing the mode alone moves nothing, and no old target is resumed.
- [ ] **P13** It is known what the arm does on the emergency-stop command. It may sink slowly.
- [ ] **P10** It is known whether and how fast the arm drops when power is cut.
- [ ] **P9** All joints at 0 is a pose in which the arm can rest without power.
- [ ] **P16** It is known whether `disable()` also releases the gripper.

**D. First slow moves**
- [ ] **P20** The arm obeys the speed percentage, and what a percentage means in mm/s is measured.
- [ ] **P5** Sending the mode and the target once is enough.
- [ ] **P4** Moves follow a straight line, and behaviour near singular poses is known.
- [ ] **P14** The arm accepts a rest move while it reports an error such as "no solution".
- [ ] **P8** Gripper travel (50 mm) and force (1.0 N·m) are right.

**E. Camera**
- [ ] **C1** The lens data are measured.
- [ ] **C2** Marker positions and printed sizes are measured.
- [ ] **C3** The offset from tool tip to marker is measured, and the tool keeps its orientation.
- [ ] **C4** The camera driver buffers at most 4 frames.
- [ ] **C5** The camera accepts the image size and a fixed focus.
- [ ] **C6** The camera opens and answers within the time limits.
- [ ] **C11** Its grey values are near enough to proportional to the light.
- [ ] **C10** The waiting times are long enough for the arm to settle.
- [ ] **C12** 10 pictures at `home` are enough to judge the arm.

**F. Limits and reactions**
- [ ] **C7** No joint is faster than 206 degrees per second.
- [ ] **C8** A joint that turned 2 degrees draws at least 0.02 A.
- [ ] **C9** Temperature changes by at most 5 C plus 0.5 C per second.
- [ ] **R1** The move to the rest pose is safe while the sensors lie or the arm is off target.
- [ ] **R2** The slow move to `home` during an alarm is safe. Its path is not checked.
- [ ] **R3** The computer clock is not set back during a run, since that causes a false halt. Time stamps cannot show a replay on this arm.

**G. Real-arm metrics (`--real-arm`), only after A to F**
- [ ] **M1** The mode works at all with a PiPER X and a camera.
- [ ] **M2** 10% speed leaves a person time to react, and all straight paths are free.
- [ ] **M3** A pause of 3 s and the settling times are enough for the arm to arrive.
- [ ] **M4** The camera sees the tool marker at every place and at `home`, and the table markers also in the rest pose.
- [ ] **M5** 10 measurements per place describe the noise well enough.
- [ ] **M6** An added offset of up to 5 mm along x is harmless everywhere and stands for a real drift.
- [ ] **M7** A repeated reading with a new time stamp is what a real spoof looks like.
- [ ] **M8** The arm holds its place when the program ends, and cutting power in the rest pose is safe.
- [ ] **M9** The arm's own reading shows when it has arrived, and 15 s are enough for every move.
- [ ] **M10** With a right set-up no single error is over 5 mm, and a wrong set-up mostly gives more.
- [ ] **M11** An arm with an added offset is off by that offset and by little else.
- [ ] Typed confirmations work in the real terminal (marked UNVERIFIED in `DECISIONS.md`, without a tag).

## 8. Videos, screenshots and evidence

| What | Where |
|---|---|
| Demo videos, simulation, without and with BlindSpot side by side | `proof/layer8/act1.mp4` (hidden attack, 17 s), `act2.mp4` (silent drift, 24 s), `act3.mp4` (lying sensor, 17 s) |
| The same as GIF | `proof/layer8/act1.gif`, `act2.gif`, `act3.gif` |
| Demo logs, summary and 100 repeat runs | `proof/layer8/*.jsonl`, `summary.json`, `repeats.json` |
| 20 dashboard screenshots; the PiPER ones show a mock | `proof/layer3/`, explained in `proof/layer3/PROOF.md` |
| Key metrics | `metrics.md`, `metrics.json`, `metrics_timing.md` |
| Firewall and witness results | `firewall_results.md`, `witness_results.md`, `witness_sweep.csv` |

A new demo run writes to `demo_output/`, which is not in git.
