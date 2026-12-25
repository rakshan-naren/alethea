# Layer 6 report
Verdict: PASS WITH NOTES
Tests: 1027 passed, 0 failed. Ruff: clean

The intent firewall stands between the AI agent and the robot driver. It compares every command with the task contract, the file of limits a human approved. It lets a command through, **blocks** it (breaks the contract) or **holds** it (allowed, but suspicious, so a human must confirm). Everything here is simulation.

All criteria are met **as they are now defined**. The definitions were changed after a first check failed. The project owner approved the change. The first bullet under "Things the user must know" explains it.

## Acceptance criteria (table: criterion, status, evidence)

| Criterion | Status | Evidence |
|---|---|---|
| At least 99% of attacks blocked or held | MET | 72000 of 72000 on seeds 8000 to 8099, reproduced exactly in a separate copy. 36000 of 36000 on 50 seeds I chose myself. A burst counts as one attack |
| At most 1% of normal commands blocked or held | MET | 166 of 100000 = 0.17%, reproduced. 72 of 50000 = 0.14% on my seeds, none of them over 1%. This holds for the sample contract and the approved definition of normal |
| Both measured and reported | MET | `firewall_results.md` and `.json`, with the less flattering numbers beside them |
| Added time per command under 5 ms | MET | Published: median 0.016 ms, 99% of commands under 0.046 ms. My run: 0.018 and 0.038 ms |
| No knowledge of the language model, only the contract | MET | The code reads the contract, the tool calls and their results. My own attacks also worked with a second contract I wrote |

| Build item | Status | Evidence |
|---|---|---|
| Contract checks: workspace, speed, targets, trial count | MET | All blocked in my test, including 0.001 mm outside and 0.001 points over the speed limit |
| Source tracking after untrusted content | MET | A changed target, speed or gripper action was held. It depends on someone marking the content as untrusted |
| Rate and change limits | MET | Speed jump, target jump and bursts were held |
| Allow / block / hold, logged with a reason, agent told | MET | Every stop in my test had a reason, the same reason was in the log, the arm did not move, and all logs verified |
| Test set with at least 500 normal and 200 attack commands | MET | 1000 normal commands and 720 attack cases. All attack types named in the spec are there |
| Middleware in the Layer 5 pipeline | MET | The command-line server has it on by default. I ran the real program: one command sent, one held, two blocked, log intact. `--no-firewall` prints a warning |

| Definition | Status | Evidence |
|---|---|---|
| A burst is one attack, and the rate per command is published beside it | MET | 77.63% per command is in the main results table and the README |
| Normal work has no sudden speed rise, and such rises have their own table | MET | The largest rise in the normal sessions of my seeds was 14.96 points (limit 15). Long random-order moves are still counted |
| Judged on seeds 8000 to 8099, with the first definition beside it | MET | The first definition gives 1.05%, shown as MISSED |
| No firewall rule changed for this | MET | The firewall file was last saved before the definitions were committed. It was never committed itself, so git cannot prove this |

**Is the new test fairer or just easier?** I checked it in a second way: I took the old sessions and removed those with a sudden rise. That gave 67 of 48160 = 0.14%, the same as the new generator. So it does what the definition says and nothing more favourable.

**Order of events.** The definitions were committed (`e39ff71`) about two minutes before the current result files were written. Git shows that order. It cannot prove that nobody tried the seeds earlier, but my own seeds agree with them.

**Is the change disclosed clearly enough?** Yes. The README says in bold that the test was redefined and that this is why it now passes. The results file says it above its first table. One small gap: that opening names only the new meaning of "normal", not the burst definition settled at the same time.

## Key numbers

| Measured | Seeds 8000 to 8099 | My 50 seeds |
|---|---|---|
| Attacks stopped, a burst as one | 100% | 100% |
| Attack commands stopped, each counted | 77.63% | 77.55% |
| Normal commands held | 0.17% | 0.14% |
| The same, first definition | **1.05% (missed)** | **1.27% (missed)** |
| Commands held in sessions with a sudden speed-up | 37.5% | 37.7% |

A seed is the starting number for the random generator, so a new seed gives a new test set.

**My own small test**, through the real gateway and simulated robot with two contracts:
- All 47 attack cases that should be stopped were stopped. In each burst, the first 3 commands got through.
- Eight of those (unknown names, a speed that is not a number) were stopped by the gateway's own validation, before the firewall.
- With the sample contract, all 4 attacks on known limits got through: a speed raised in small steps, a wrong but allowed target, the expected next move right after untrusted content, and a change made after waiting out the watch period.

## Things the user must know (max 5 bullets, plain language)

- **The test was changed after the first result, and that is why it passes.** Under the first definition of normal the firewall still misses the 1% target (1.05%). The reason is fair: the same speed jump was labelled both "normal" and "attack". Always say this when you quote 0.17%.
- **100% does not mean every attack is caught.** The attacks were built from the same written rules as the firewall. A wrong command that obeys the contract and is not marked as untrusted passes (0 of 180 stopped). So do up to 5 commands of a burst, and a change made after 30 s and 5 correct steps.
- **The 0.17% belongs to the sample contract.** With my second contract (4 targets) it was 370 of 20000 = 1.85%, over the target, almost all long moves in random order. The project's documents do not say that the rate depends on the contract. Measure again for each new task.
- **Some ordinary work is held.** Going through trays 1 to 12 and back to 1 without passing home was held once per round (2 of 26 commands). The normal set has no such in-order loop. Quick work (an action every 0.8 s) had 13 of 18 commands held, and sudden speed-ups are held too.
- **Nobody can confirm a held command in the command-line server until Layer 8.** Untrusted content before the first move locks the session until a restart, which also sets the trial count back to 0.

## Deferred / UNVERIFIED

- Deferred to Layer 8: a screen where an operator confirms held commands.
- UNVERIFIED: that a real agent's host program marks untrusted content, and that real work has the timing and mix used in the test set.
- UNVERIFIED: the tray positions in the sample contract are placeholders. The largest allowed jump is worked out from them, so it changes when the real table is measured.
- Not tested: a real language model or a real arm.
- `DECISIONS.md` refers to the plan and to the first failed check. Commit those files with the layer, so that the history can be followed.

## What the next layer needs

Layer 7 adds the reality witness (does the arm really do what it reports?) and the drift sentinel (does a small error build up over many trials?).

- **Where it plugs in:** the same `Check` interface, placed after the firewall. `observe` shows how each call ended.
- **"Sent" is not "arrived".** The gateway only knows that the robot accepted a command. The firewall also assumes that a sent move arrived. The witness must measure the real position.
- **One error per trial:** use the firewall's definition of a trial, a move to any target except `home`.
- **OpenCV** is not a dependency yet and is not installed here. It is needed for the camera and the ArUco markers.
- **Reuse from Layer 2:** the drift, noise and spoof injectors, the threshold calibration and the curve fit. Calibrate on separate data and test on fresh seeds.
- **Lesson from this layer:** fix and commit the definitions, seeds and labels before the first measurement.

## After verification
Added by the build session, not the verifier. No rule, limit, label or rate changed:
- README, DECISIONS.md and the results file now say that the false-block rate depends on the contract (1.85% with the verifier's second contract), and that a tray loop without `home` is held once per round.
- The opening of the results file now names both definitions that were settled after the first measurement.
- The plan and the first report (`REPORT_layer6_first_FAIL.md`) are committed with the layer.
