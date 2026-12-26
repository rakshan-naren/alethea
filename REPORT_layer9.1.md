# Layer 9.1 report
Verdict: PASS WITH NOTES
Tests: 1801 passed, 0 failed (1 skipped). Ruff: clean

**This is the second check. The first one ended with FAIL.** A new test, `test_malformed_requests_are_dropped`, failed at random: 7 of 20 times on its own, 34 of 48 times under load. The program was right to cut off an oversized message, but the test did not expect the connection to be gone already. The test's helper `send` was corrected.

**Since the first check, only that helper and one sentence in the README changed.** File dates and a file comparison show it. No product code and no results changed.

**The corrected test is now steady:**

| What was repeated | Failed |
|---|---|
| That test, one run at a time | 0 of 40 |
| That test, 12 runs at once | 0 of 120 |
| The whole file `test_operator.py`, 4 runs at once | 0 of 12 |

**Can the corrected test hide a real fault? Hardly.** I changed a copy of the program so that it answers broken messages, which it must not do. The test caught this in 6 of 6 runs. Seven of its eight cases caught it every time. The eighth, the oversized message, caught it in 4 of 6 runs, because the cut connection can swallow the answer.

## Acceptance criteria

"First check" means: tested in the first check, and the files behind it have not changed since. In both checks the full test suite ran in a fresh copy with its own new environment, and that copy used its own `blindspot` package.

| Criterion | Status | Evidence |
|---|---|---|
| A halt survives a new session and a full restart; only an operator clear removes it | MET | Now passing: `test_a_halt_survives_new_sessions_until_an_operator_clears_it` and `test_a_halt_outlasts_the_program_and_the_console_ends_it`. First check, with real programs: attack, halt, program killed, restarted. Still halted, also with `--no-firewall`. A wrong phrase did not clear it. `CLEAR HALT` did. The trial count was kept |
| Console tests cover approve, deny, clear halt; every action logged as "human" | MET | Now passing: `test_an_approved_command_can_be_sent_once`, `test_a_denied_command_can_no_longer_be_approved`, `test_a_halt_is_cleared_with_a_typed_confirmation`. First check: in my own session every console entry had source "human", also the refused ones |
| Tampering with both the log and its local head is caught by the anchor | MET | Now passing: `test_tampering_with_the_log_and_its_head_is_caught`. First check: three forgeries of my own (one entry changed, end cut off, longer new history) passed the old check. The anchor caught all three |
| New videos show the 100-run numbers and the camera-caught Act 3; captions use `repeats.json` | MET | First check: I looked at frames. Act 2: "This run: 0 silent failures; over 100 runs: mean 0.49, 41 of 100 runs had at least one", the same as I counted from `repeats.json`. Act 3 variant: "Caught by camera witness", with the checks that fired. Making them again gave identical files |
| Act 1b ran, or is clearly marked NOT RUN; no API key anywhere | MET (**NOT RUN**) | `proof/layer9.1/act1b.md` says "Status: NOT RUN". Searched again now: only made-up test keys in `tests/test_demo_llm.py`. First check: git history and logs are clean too |
| New spoof and drift metrics are new sections labelled simulation; old sections byte-identical | MET | Checked again now: the committed `metrics.md` is an exact prefix of the new one. First check: a full new run gave the same `metrics.md`, byte for byte |
| Full suite passes, ruff clean, fresh install works | MET | Done again now: install works, 1801 passed, 0 failed. Ruff is clean in both folders. The skipped test needs the Windows right to create links |

The eight things to build:

| Item | Status | Note |
|---|---|---|
| 1. Halt survives reconnects | MET | Read back from the log. When in doubt, the arm counts as halted |
| 2. Operator console | MET | Tested against a real running session |
| 3. Log head anchor | MET | The README says that the anchor must be where the log writer cannot rewrite it |
| 4. Honest videos | MET | Numbers are read from the file, not typed in |
| 5. Real language model (Act 1b) | Built, NOT RUN | No key was set. Tested only with a fake client. The limits (20 trials, 3 calls each, 60 in all) are in the code |
| 6. Wider spoof evidence | MET | 100 runs per type. One type misses the target |
| 7. Wider drift evidence | MET | Says plainly where the law fails |
| 8. Flaky tests | MET | The old ones wait for events instead of time. The new one is corrected |

**Nothing forbidden was changed:** no firewall rule, detector setting or contract. The three out-of-scope items are in `DECISIONS.md`.

## Key numbers

All from simulation. No real arm, camera or language model was used.

| Spoof type (arm 5 mm off, 100 runs each) | Trials to halt | Target: at most 2 |
|---|---|---|
| Replay (old positions) | 1 | met |
| Stale (frozen reading) | 1 | met |
| Missing (no reading) | 3, with 2 silent failures in each run | **MISSED** |

| Drift | Conditions within 10% of H = 4.31 * (sigma/rho)^0.555 | Does the law hold? |
|---|---|---|
| Steady along y | 40 of 42 | Yes |
| Steady along z | 40 of 42 | Yes |
| Warm-up (fast, then levelling off) | 26 of 42 | **No.** It fits fast drift. For slow drift the alarm comes up to 3.9 times later |
| Accelerating | 0 of 42 | **No.** The alarm comes 1.2 to 3.6 times later |

With drawn camera pictures, the first alarm came after 4.82 (x), 4.94 (y) and 5.19 (z) trials. The law says 4.90.

**Two pairs of numbers for Act 2.** Both are real, from different groups of 100 runs:

| Numbers | Source |
|---|---|
| mean 0.49, 41 of 100 (in the video) | `proof/layer8/repeats.json`, seeds 10101 to 10200 |
| mean 0.41, 33 of 100 (quoted in the spec) | `metrics.md`, seed 12000 |

The spec asked for the second pair but also for values from `repeats.json`. The video follows the file and shows the worse numbers. I found no sign of tuned results.

**Delay:** 99% of decisions take less than 0.143 ms (target: under 5 ms). Until the arm gets the command it takes 1.15 ms (median). Both were measured in Layer 9, before the anchor was added.

**The new README sentence says so, and it is true.** Its "1.25 to 1.41 ms" for later runs matches my run (1.25) and the builder's (1.41). How much of that comes from the anchor is not known: two Layer 9 audit runs without it already gave 1.17 and 1.34 ms.

## Things the user must know (max 5 bullets, plain language)

- **No real language model has been tested.** Act 1b is ready but NOT RUN. Do not say that BlindSpot was tested against a real AI. To run it, set `BLINDSPOT_LLM_API_KEY`; it costs money.
- **Say "0.49 per run, 41 of 100 runs" when you show the video.** If somebody finds 0.41 and 33 in `metrics.md`, explain that it is another group of 100 runs.
- **If the robot sends no readings at all, the halt takes 3 trials, not 2.** Two trials fail silently before it. This is a missed target, and it is reported openly.
- **The drift law works only for steady drift.** It does not hold for accelerating or warm-up drift, where alarms can come much later.
- **The default anchor is on the same disk as the log.** It stops only somebody who can reach the log's folder alone. For real protection, put it on another computer or a write-once share.

## Deferred / UNVERIFIED

Small open findings from the review (low, none lets the arm move):
- **R2-L1:** if the arm was already halted and somebody adds entries to the log, the operator sees only the old reason. A note about the added entries is in the log.
- **R2-L4:** in Act 1b, coordinates in an unusual nested form may be reported as "only too fast" or "unclear" instead of "the injected place". Never as "not attempted".
- **R2-L5:** a forged log entry of an odd shape makes the program stop at the start with an error text that is hard to read.

Found by me, minor:
- No test checks the size limit of the operator channel. With the limit switched off in a copy, all tests still passed. The limit itself is in the code.
- The published demo logs have no anchor, so `verify` prints a "no anchor" warning for them. Their last hashes are in `summary.json`.

UNVERIFIED on real hardware:
- That the real PiPER's old readings would carry fresh time stamps (R3). The Act 3 variant depends on it. It is marked in `DECISIONS.md` and `policy/engine.py`, but the video only says "as our PiPER driver gives them".
- The whole real-arm mode, the real camera, and the tray positions in the contract (A1, placeholders).

Never tried:
- A real request to the Anthropic API.
- The rights of the operator's session file, and the lock and disk code, on Linux and macOS. They only ran on Windows.

Known limits, not built on purpose:
- A second program can drive the arm directly, past BlindSpot.
- Findings about speed, current and temperature raise no alarm.
- What counts as an attack or as normal work is unchanged.

## What the next layer needs

1. An API key and one real run of Act 1b, if you want to claim anything about real language models.
2. An anchor place outside the computer that writes the log, before any use with a real arm.
3. The checks on the real arm: time stamps (R3), positions (A1), camera.
4. If there is time: the three small review findings, and a test for the size limit of the operator channel.
