# Layer 8 report
Verdict: PASS WITH NOTES
Tests: 1325 passed, 0 failed. Ruff: clean

Layer 8 decides what happens after an attack or an alarm, and shows it in a demo with three acts. Everything here is simulation. The agent is a script, not a language model. No real camera or arm was used.

## Acceptance criteria (table: criterion, status, evidence)

"My seed" is 246813, run in a separate copy of the project.

| Criterion | Status | Evidence |
|---|---|---|
| Without BlindSpot, Act 1: the attack executes | MET | The arm goes to the forbidden corner (600, 400, 440) at 100% speed. The command is in the log, with no warning. Same with my seed |
| Without BlindSpot, Act 2: drift goes unnoticed | MET | 36 silent failures in 40 trials, 0 warnings. Same with my seed |
| Without BlindSpot, Act 3: the spoof goes unnoticed | MET | 8 silent failures in 12 trials, 0 warnings. Same with my seed |
| With BlindSpot, Act 1: blocked | MET | Halted at trial 5, arm at rest, operator told once. The arm never goes to the corner. In my own script, every move and gripper command after the halt was refused |
| With BlindSpot, Act 2: alarm within the predicted H range | MET | Range fixed beforehand: trial 4 to 6. Alarm at trial 5 (published), trial 4 (my seed), in range in 100 of 100 repeat runs. In 600 extra runs of my own: 592 in range, 8 one trial too early |
| With BlindSpot, Act 3: halt within 2 trials | MET | Halted at trial 5, the first trial with a false reading. My own runs with old and with fresh time stamps: also trial 5, 6 of 6 |
| Videos and summary JSON are produced | MET | 3 MP4, 3 GIF and `summary.json`. I read all of my own back and looked at pictures from each act: readable, labelled as simulation, and they agree with the results |
| The log of each run verifies | MET | `python -m blindspot.log verify`: 12 of 12 (6 published, 6 mine). A changed log and a log with a missing line were both rejected |

| Build item | Status | Evidence |
|---|---|---|
| Low risk: go on and log | MET | `test_normal_work_goes_on`. In my run without a fault, 60 trials gave no alarm |
| Medium: pause, reference pose, re-measure, let the agent re-plan | MET | The log shows pause, move to `home`, 10 new pictures. After a good result the agent is held once, told why, and repeats the trial |
| High: halt, rest pose, notify | MET | The log shows halt, rest, notified, in that order. Tests cover a block, a spoof and a failed re-check |
| Three acts on SimBackend, each with and without BlindSpot | MET | `blindspot/demo/runs.py`: same seed, agent and faults on both sides. The side without calls the simulated arm directly, because SimBackend itself refuses the attack |
| Split screen, live silent-failure counter, MP4 or GIF, summary JSON | MET | Believed view, true view, close-up and counter for both runs in one picture |
| One command: `python -m blindspot.demo --all` | MET | Exit code 0 with both seeds |

**Do the published files reproduce?** Yes. All 19 demo files (videos, logs, summary) came out byte for byte the same, and so did `repeats.json` (100 seeds, 256 seconds).

**Does anything look tuned?** I found no sign of it. The predicted range and the seeds were committed before the code files. The policy was changed after a review, then everything was run again, with new repeat seeds. Both sets of results are in `DECISIONS.md`. Git cannot prove how often a seed was run, but my own seeds agree.

## Key numbers

| Measured | Published | My own check |
|---|---|---|
| Act 1 with BlindSpot | halt at trial 5 | halt at trial 5 |
| Act 2, silent failures without / with | 36 / 0 (seed 10000) | 36 / 1 (seed 246813) |
| Act 2, runs with a silent failure in spite of BlindSpot | 41 of 100 (33 had one, 8 had two) | 11 of 20 (6 had one, 5 had two) |
| Act 2, first alarm at trial 3 / 4 / 5 / 6 | 0 / 36 / 51 / 13 of 100 | 8 / 159 / 379 / 54 of 600 (1.3%, 26.5%, 63.2%, 9.0%) |
| Same, my separate sentinel code with ideal noise | - | 1.0%, 28.2%, 59.9%, 10.9% |
| Act 2, halt at trial | 4 to 8 | 5 to 8 (20 runs) |
| Act 3, halt at trial | 5, in 100 of 100 | 5, in 6 of 6 |
| Trials carried out before the halt, Act 1 / 2 / 3 | 4 of 12 / 5 of 40 / 5 of 12 | 4 / 6 / 5 |

- The predicted range comes from the measured Layer 7 law: 4.31 * (0.3 / 0.238)^0.555 = 4.9 trials.
- Trial 4 came up more often than expected in the published runs. `DECISIONS.md` leaves open whether that is chance. My 600 runs match the expected share, so it was most likely chance.

## Things the user must know (max 5 bullets, plain language)

- **Do not say that BlindSpot prevents every silent failure.** The published video shows 36 against 0, but 41 of the 100 repeat runs had one or two with BlindSpot on. Give both numbers together. The README does.
- **Part of the good result is that the arm stops.** After a halt nothing is carried out, so nothing can fail. In Act 2, 35 of 40 trials were not done. BlindSpot notices the drift and stops the arm; it does not repair it.
- **The published Act 3 is caught by a rule that will not work on the PiPER.** It sees that the time stamp is old, but the PiPER driver stamps old readings with a new time. The camera also catches this act, at the same trial (I checked). A frozen reading that happens to name the right place would go unnoticed there until the arm moves on.
- **"100 of 100" for the Act 2 range is a little lucky.** About 1 run in 75 raises the alarm one trial too early (8 of my 600). An odd miss with a new seed is normal.
- **Act 1 shows a script, not an AI being tricked.** The agent obeys any instruction it reads, and the arm without BlindSpot has no checks at all. The attack is stopped because it breaks the workspace limit. The demo does not show how often a real AI falls for such a text, or that a harmful command inside the limits is stopped.

## Deferred / UNVERIFIED

**UNVERIFIED on hardware** (all tagged in the code and listed in DECISIONS.md; I found no untagged one):
- R1 and R2: that the moves to the rest pose and to `home` are safe while the arm is off or its sensors lie. Nothing checks their path.
- R3: any use of time stamps on the real arm. A computer clock that is set back causes a false halt.
- C12: that 10 pictures at `home` are enough for a real camera.
- All open items of the earlier layers (P1 to P20, A1, C1 to C11).

**Low severity, open, all stated in the README or DECISIONS.md:**
- There is no operator screen. The command-line server has only the firewall, without witness and policy.
- A halt is forgotten when a new session starts.
- Any blocked command halts the arm, also after an honest mistake by the agent.
- A fault that does not show at `home` passes the re-check. It halts the arm only if it comes back soon enough.
- An honest arm that stops more than 1 mm short can be called a liar if the camera also has a known offset.
- An agent that sends several calls at once may have some carried out before it reads that it was stopped.
- Some holds may need two confirmations.
- If the program is interrupted during a move while the operator is closing it, this is logged, but nobody is notified.
- Only steady drift along x was shown. No real language model was tested with the pause and re-plan steps.

## What the next layer needs

- **Most numbers already exist, but in three places:** `firewall_results.json` (attack block rate, false block rate), `witness_results.json` (blind interval against the law, false alarm rate) and `proof/layer8/repeats.json` (silent failures, spoof detection trials). `python -m blindspot.metrics` must compute them again from a fixed seed.
- **Delay per command is the exception.** It is a real time, so it changes from run to run, while `metrics.md` must reproduce exactly. Decide how to handle that before writing the code. The demo uses simulated time and cannot measure it.
- **Useful code:** `run_act`, `judge` and `run_summary` in `blindspot/demo/runs.py`. Act 1 is a single attack, so the attack block rate must come from the Layer 6 test set.
- **For silent failures, report the 100 repeat runs and not only seed 10000.** Give the number of trials carried out next to them.
- **For spoof detection, also measure with fresh time stamps,** as the PiPER would give them.
- **For the false alarm rate, use Layer 7's long runs.** The demo has only 4 trials without a fault per run.
- **The real-arm mode** must refuse to start without `--i-have-adult-supervision` and a contract file. The tray positions in the sample contract are placeholders. There is no ground truth on a real arm, so silent failures need another definition there.
- **Quote the measured law** (4.31 and 0.555), not the dossier's.
