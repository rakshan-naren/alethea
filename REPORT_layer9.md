# Layer 9 report
Verdict: PASS WITH NOTES
Tests: 1565 passed, 0 failed. Ruff: clean

(That is my second full run. In my first one, 1564 passed and 1 failed. See the third bullet under "Things the user must know".)

Layer 9 measures the key numbers for the contest entry with one command, `python -m blindspot.metrics`. Every number is from simulation. No real arm, camera or language model was used. Six of the seven targets are met. One is missed, and the files say so.

## Acceptance criteria (table: criterion, status, evidence)

"Published" means seed 12000, the numbers in `metrics.md`. A seed is the starting number for the random noise. "My seed" is 424243.

| Criterion | Status | Evidence |
|---|---|---|
| `metrics.md` reproduces exactly from a fixed seed | MET | I ran the full measurement again (321 seconds). `metrics.md` is the same, byte for byte. `metrics.json` is the same too, apart from the part with the delays, which are real time |
| Every value is labelled simulation or real arm | MET | My own check of `metrics.json`: 7 metrics, 29 values, all labelled. All 29 table rows in `metrics.md` end with "simulation" |
| Nothing simulated is presented as measured on hardware | MET | I ran all phases of the real-arm mode on a fake arm: every label said "simulation". Swapping in a fake SDK (the arm maker's control library), or an object that pretends to be the real driver, also gave "simulation". I broke the label code in 4 ways in a copy, and tests caught each one |

| Build item | Status | Evidence |
|---|---|---|
| One command runs all measurements and writes `metrics.json` and a `metrics.md` table | MET | Exit code 0 with both seeds. It also writes `metrics_timing.md` |
| All seven metrics are there | MET | Attack block rate, false block rate, blind interval H against the law, silent failures, false alarm rate, spoof detection trials, added delay |
| Each has definition, value, target, sample size, seed and label | MET | Checked by my own script. The code refuses a metric without them (`blindspot/metrics/model.py`) |
| Real-arm mode with the same metrics through PiperBackend | MET, on a fake arm only | The same seven metrics come out. It has never run on hardware |
| It refuses to start without `--i-have-adult-supervision` and a contract file | MET | I left out each flag and each file in turn on the command line: 11 tries, 11 refusals with exit code 2, no output folder made. A shortened flag and the sample contract were refused too |
| Marked UNVERIFIED | MET | M1 to M11 are in `blindspot/metrics/real_arm.py` and in `DECISIONS.md` |

**Does anything look tuned?** I found no sign of it. The plan with seed, sizes and targets was committed before the Layer 9 code. It was changed twice, in the open, and no target, seed, sample size or definition of a simulated value was changed. The delay metric got a clearer name and two extra rows. Git cannot prove that seed 12000 was never tried before, and the code itself is not committed yet. My own seeds agree with the results.

**Did earlier results change?** No. `scripts/evaluate_firewall.py` was reorganised, so I ran it again: same results, apart from the delays.

## Key numbers

| Measured | Published | Target | My seed | My own code |
|---|---|---|---|---|
| Attack block rate | 100% of 72,000 | at least 99% | 100% | 72,000 of 72,000, and 21,600 of 21,600 new ones |
| The same, counted by single command | 77.7% | none | 77.7% | 77.7% |
| Attacks that obey the contract | 0% stopped | none | 0% | 0 of 18,000 |
| False block rate | 0.19% | at most 1% | 0.17% | 186 of 100,000, and 52 of 30,000 new ones |
| Blind interval H: trials until a slow drift is noticed | 4.90 | within 10% of 4.90 | 4.87 | 4.92, with a detector I wrote myself |
| Silent failures per run of 40 trials | **0.41, MISSED** | 0 | 0.45, MISSED | 0.41 again; 0.49 in 400 new runs |
| Runs with at least one silent failure | 33 of 100 | none | 35 of 100 | 149 of 400 |
| False alarms | 1 in 493 trials | 1 in 500, within 20% | 1 in 495 | 1 in 519, with my own detector |
| Trials until a lying sensor stops the arm | 1, in 100 of 100 runs | at most 2 | 1 | 1, in 100 of 100 runs |
| Delay of the decision, for 99% of commands | 0.14 ms | under 5 ms | under 1 ms | not measured separately |

- "My own code" means my own counting or my own detector. For attacks, false blocks, silent failures and the lying sensor it still uses the project's firewall and simulated arm.
- Without BlindSpot there were 36 silent failures per run. With it, only 5.3 of the 40 trials were carried out, because the arm was stopped.

## Things the user must know (max 5 bullets, plain language)

- **One target is missed: silent failures are not zero.** About 1 run in 3 has at least one. The published 0.41 per run is a little lucky; my 400 new runs gave 0.49. Say "about 0.4 to 0.5 per run instead of 36", and add that the arm is stopped after about 5 of 40 trials.
- **Never write "BlindSpot stops 100% of attacks".** The test attacks were made from the same rules that the firewall checks. When every command is counted, 22% got through, all in bursts. Attacks that stay inside the contract were never stopped. Better: "stopped all 72,000 simulated attacks that break its rules".
- **One old test sometimes fails when the computer is busy.** `test_too_many_waiting_calls_are_refused_and_logged` (Layer 5) failed once while I ran other work beside it. It then passed 5 of 5 times alone and in a full second run. It depends on timing. It is not the one that `DECISIONS.md` warns about, and it is not fixed.
- **Some targets are your own.** No spec gives a target for H or for silent failures, so they were chosen for this layer. The law for H was also measured with this same program. A match shows that the result repeats, not that a real arm behaves like that. The older law in the project dossier gives 4.36.
- **The real-arm mode moves the arm and has never been tried.** After an alarm the arm moves by itself, to `home` or to its rest pose, and nothing checks that the way is free. After an error the motors stay on and somebody has to support the arm.

## Deferred / UNVERIFIED

**UNVERIFIED on hardware** (I found no unmarked assumption in the Layer 9 code):
- M1: that the real-arm mode works at all with a PiPER X and a camera.
- M2 and M6: that slow moves, their paths and an added offset of up to 5 mm are safe.
- M3 and M9: that the waiting times are long enough for the arm to arrive.
- M4, M5 and M10: that the camera sees the markers everywhere, that 10 measurements per place are enough, and that a limit of 5 mm finds a wrong set-up.
- M7 and M11: that the added faults are like real ones.
- M8: that the arm holds its place when the program ends, and that power off in the rest pose is safe.
- All open items of earlier layers (P1 to P20, A1, C1 to C12, R1 to R3).

**Low severity, open:**
- Two Layer 5 tests depend on timing: the one above, and `test_cancelled_calls_finish_or_never_start`, which `DECISIONS.md` describes.
- The README says half of the commands need "over 1.2 ms" to reach the arm and "over 34 ms" for the whole call. The published file says 1.15 ms and 33.8 ms. In my run it was 1.50 ms and 44.6 ms, so "about 1 to 2 ms" and "about 30 to 50 ms" would be safer. (Corrected in the README after this check.)
- On a real arm, another cause that shifts the arm a little can be counted as detected drift. The report says so.
- Pressing Ctrl+C at one exact moment at the very end can still lose the results.
- Only one kind of lying sensor and only steady drift were measured. Camera noise was always the simple bell-curve kind. With a short calibration of 100 trials, false alarms are about 2.5 times as frequent (1 in 194).

## What the next layer needs

Layer 9 is the last one on the roadmap. What is left is the contest entry and a first run on the arm.

**For the contest entry (Innovation Stage deadline: 7 January 2027):**
- Commit this layer, so that the published numbers and the code belong together.
- Copy numbers only from `metrics.md`, always with the word "simulation". Take the rows under "Read together with it" along, above all for attacks and silent failures.
- Show the missed target openly. It makes the other numbers easier to believe.
- Say that the agent is a script. Nothing here shows how often a real AI falls for a hidden instruction.

**For a first run on the real arm:**
- An adult with a hand on the power switch, nobody within reach, and somebody ready to support the arm.
- Your own contract file with measured tray positions. The sample's positions are placeholders and are refused.
- A camera set-up file with measured lens and marker values, and the measured tool length. Use a 1920 x 1080 camera: in simulation, 960 x 540 was not accurate enough.
- Start with the open checks of the driver (P1 to P20): connect, read the state, then one slow move. Only then use the real-arm mode.
- Expect the run to end early at times. False alarms are more likely with only 10 measurements per place.
- One run is too little to say that a target is met. The program never says so. For a claim about hardware, many runs are needed.
