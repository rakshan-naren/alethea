# Layer 3.1 report
Verdict: PASS WITH NOTES
Tests: 814 passed, 0 failed. Ruff: clean

Terms: the **SDK** is the arm maker's Python library. A **mock** is a stand-in for it that records commands but moves nothing. The **driver** is our code that talks to an arm. An **assertion** is a check that stops the script if it is false. **127.0.0.1** is an address only programs on this computer can reach.

## Acceptance criteria (table: criterion, status, evidence)
| Criterion | Status | Evidence |
|---|---|---|
| `visual_proof.py` runs end to end, all assertions pass, at least 12 screenshots | MET | My run: exit code 0, 20 screenshots, 265 assertions, 24 s |
| No displayed value is hard-coded or faked | MET | I checked this myself. In a separate copy I changed the contract, the mock's readings and the drift rate, and added a failing test. Every page followed (for example speed cap 30% to 22%, joint 1 temperature 30 to 91 C, Tests page PASSED to FAILED) |
| The dashboard listens only on 127.0.0.1 | MET | Windows' connection list (`netstat`) showed one listening address, 127.0.0.1. Connecting through the computer's network addresses failed. The address is a constant with no option to change it; `test_bound_to_loopback_only` covers it |
| Every screenshot shows what PROOF.md says | MET | I opened all 20 final files. No mismatch |
| PiPER pages clearly labelled as mocked, no claim of real hardware | MET | The purple banner "MOCKED SDK - NOT REAL HARDWARE" is in all 9 screenshots that show the PiPER driver (01 to 03, 08, 15 to 19). PROOF.md opens with "No real robot arm was used" |
| Earlier tests still pass, ruff clean | MET | 674 earlier tests and 140 new ones pass. No earlier test file changed |

Build items in the spec:

| Item | Status | Evidence |
|---|---|---|
| Local dashboard, live from the real Layer 3 code | MET | Python standard library server. Uses `make_robot`, `SimBackend` and `PiperBackend` with the mock |
| 1. Overview | MET | Screenshots 01, 02. See the note on "ENABLED" below |
| 2. Live state | MET | Screenshot 03. Missing readings show "MISSING (None)"; joints 4 to 6 are flagged "UNRELIABLE CURRENT" |
| 3. Command console | PARTIAL | Screenshots 04 to 07. All four commands give the right outcome and reason. The unknown target returns a Layer 5 `ToolResult`, not the `Decision` the spec asks for (see below) |
| 4. Fault injection | MET | Screenshots 09 to 14: drift, replay, stale, missing, and recovery |
| 5. PiPER (mocked) | MET, with the same unknown-target exception | Screenshots 15 to 19. `make_robot("piper")` without the mock fails at once with its message |
| 6. Tests page | MET | Screenshot 20: 240 passed, 0 failed |
| Proof script, PROOF.md, one command | MET | The script checks before each screenshot. In my copy I removed the workspace check, then showed missing values as 0. Both times the script stopped with exit code 1 and left no screenshots or PROOF.md |

## Key numbers
- Tests: 814 (14 virtual CAN bus, 140 dashboard and proof, 311 agent and log, 349 other).
- Layer 3 tests run from the page: 240 (131 + 95 + 14), equal to a separate count by pytest.
- Drift: 20 trials x 0.238 mm = 4.76 mm between claimed and true position. The tolerance is 1.0 mm. The rate is the Layer 2 setting, not a measurement of an arm.
- `make_robot("piper")` failed after 0.023 ms. This is plausible: on Windows it only checks the operating system.
- I found no number that looks tuned or contradicts the spec.

## Things the user must know (max 5 bullets, plain language)
- **No real arm was used.** The PiPER screenshots show that our driver sends the right commands to a mock. They do not show how a real arm behaves. Say this whenever you show them.
- **The unknown target is refused by Layer 5, not Layer 3.** The Layer 3 driver checks limits, not names. The page says so. Do not present that screenshot as Layer 3 work.
- **"ENABLED" and "CONNECTED" are the driver's own record, not a live measurement.** When I cut the mock's motor power, the Overview still said ENABLED. The driver itself did refuse the next move ("motors not all powered"), so this is a display limit, not a safety hole. The page and DECISIONS.md do not mention it.
- **"ACCEPTED" does not mean the arm arrived.** The mocked arm's reported position never changes, and the page says so.
- **Each proof run deletes the earlier screenshots first.** If a run fails, no proof is left; get the old one back from git once it is committed.

## Deferred / UNVERIFIED
- UNVERIFIED: which joints of a real PiPER X have no current sensor (P7). Joints 4 to 6 are flagged only because the mock sends 0 for them.
- UNVERIFIED: the tray positions in the contract are invented (A1). The mock's 100 mm tool length is also made up, and the code says so.
- Not shown in a screenshot: the error on Linux when the CAN adapter is missing. The proof was made on Windows, where the message is "needs Linux". A Layer 3 test covers the Linux case.
- The script checks values, not every fixed label, such as table headings. I checked those by eye.
- The simulator does not model joint angles, currents or temperatures, so they are always missing there. The "missing" fault is visible only in the position.
- If the proof script is killed outright, its dashboard keeps running until stopped by hand.
- I did not read the build plan or review file, so I cannot say what the reviewer confirmed. The work is uncommitted, and CLAUDE.md has no row for Layer 3.1 yet.

## What the next layer needs
Layer 6 is the intent firewall, which holds each command to the approved task. Layers 4 and 5 are done.
- Write it as a `Check` for the Layer 5 `Pipeline` (example in README.md). `python -m blindspot.agent` starts with no checks, so it must be changed to include the firewall.
- It must check target names itself, because the driver does not. A move with an unknown name but in-limits coordinates passes the driver.
- The dashboard's first three commands go straight to the driver, so they would bypass the firewall. This is right for showing Layer 3, but the dashboard cannot show Layer 6 as it is.
- The console's four commands (valid, outside, too fast, unknown) are a useful starting point for the labelled test set.

## After verification
Added by the build session, not the verifier:
- DECISIONS.md now says that "ENABLED" and "CONNECTED" are the driver's own record. No code changed.
- Correction: CLAUDE.md did have a row for Layer 3.1 (status "Not started"). It is set to Done after the commit.
- The review took two rounds: round 1 found 1 high, 4 medium and 2 low issues, all fixed. Round 2 found 3 low: 1 fixed, 2 listed under "Limits" in DECISIONS.md. Both reviewers confirmed that no displayed value is hard-coded or faked and that the dashboard listens only on 127.0.0.1.
