# Review: Layer 3.1, driver dashboard and visual proof

Independent review of the uncommitted work. The experiments ran in a scratch copy that imported its own
`blindspot`. No CAN bus was opened and the repository's `proof/` was not regenerated.

**High 1, medium 4, low 2.** Nothing displayed is faked. The high finding is an intermittent test failure caused
by a real server defect.

## High

### H1. Refused POSTs sometimes reset the connection, so the tests are flaky
`blindspot/dashboard/server.py:95-118` (and `tests/test_dashboard_server.py`, `test_cross_site_post_does_nothing`)

- `_check_origin` refuses a cross-site POST before the body is read. Closing a socket with unread data makes
  Windows reset it, so the client can get `ConnectionAbortedError` instead of the 403.
- Evidence: 29 of 1500 cross-site POSTs with a body were reset. None of 1500 without a body were, and none of
  1500 refused after the body was read. `test_dashboard_server.py` failed in 2 of 7 runs, each time on
  one case of `test_cross_site_post_does_nothing` (`headers3`, then `headers1`).
- The command was not executed in any case, so this is not a security hole. It does break "all tests pass".
- Fix: before answering a refused POST, read and discard a body of up to `MAX_BODY_BYTES`. The 404 and 413 paths
  need a look too: 413 leaves the body unread by design.

## Medium

### M1. The documented install cannot produce the proof
`README.md` (Layer 3.1, `pip install -e ".[proof]"`), `pyproject.toml` (`proof` extra), `scripts/visual_proof.py:49-53`

- The `proof` extra has no `piper_sdk`. Without it `tests/test_piper_sdk_virtual_bus.py` skips as a module and
  pytest exits with code 5, so that part is "DID NOT COMPLETE" and the proof fails.
- Evidence: with `piper_sdk` made unimportable, the `test_suite` step gave
  `assertion failed: [suite-status] is PASSED. Found: 'DID NOT COMPLETE'`, exit code 1.
- Failing is right, since those tests did not run. The instructions are wrong.
- Fix: use `.[proof,piper]` in the README and in `INSTALL`, or add the SDK packages to the `proof` extra.

### M2. An old proof can survive a failed run
`scripts/visual_proof.py:488-494, 560-571, 607`. Contradicts the script's docstring ("no old proof survives a
failure"), README and DECISIONS.md.

- `remove_old` runs only after Chromium has started. When `launch()` raised an error other than "Executable
  doesn't exist", the run printed PROOF FAILED, exited 1 and left the old PROOF.md and both old PNGs.
- With one old PNG open in another program (Windows), `unlink` raised `PermissionError`: exit 1, one PNG deleted,
  and PROOF.md still there saying "all passed".
- Fix: remove the old proof on every failure except `MissingBrowser`, and delete PROOF.md before the PNG files.

### M3. Several things PROOF.md says are not asserted
`scripts/visual_proof.py:154-157, 187-195, 322-324, 366-372`

I sabotaged the dashboard in the copy. The relevant steps still passed in each of these cases:

| Sabotage | Why it passed |
|---|---|
| All target coordinates `(1.0, 2.0, 3.0)`, task `WRONG`, tolerance 99 mm | Only target names, workspace and speed cap are checked |
| An extra target `evil_tray` in the list | The check is "contains all", not "equals" |
| PiPER angles 77, temperatures 999, joint 1 showing an unflagged 0.0 A, flags removed from joints 5 and 6 | Only joints already flagged on the page are checked, and one is enough |
| Both chart lines flat and identical, and drawn through the missing readings | Only the number of `path.line` elements is checked |
| History row number replaced with "42 WRONG" | The history table is never checked |

- The caption of 03 says joints that send a raw 0 "are flagged", and the caption of 13 says the line in the chart
  "ends". Neither is tested. The current screenshots do show both correctly.
- Fix: compare the targets table exactly with the contract. Compare all six PiPER rows with the values in
  `tests/fake_piper.py`, including which joints are flagged. Check that the two chart paths differ under drift and
  that the reported path stops under missing.

### M4. The mocked PiPER proof does not check which move was sent
`scripts/visual_proof.py:212-225`

- For the PiPER valid move only the target name and the text `EndPoseCtrl` are checked. With the scripted
  coordinates changed to `(400, 100, 250)`, the `piper_mocked` step still passed and would have captioned a move
  to the wrong place as a valid move to tray_A1. The simulator version does check the position.
- Fix: assert the requested coordinates against the contract, and the `EndPoseCtrl` arguments against them (in
  0.001 mm, with the 100 mm mock tool length added to z).

## Low

### L1. The simulator's timestamp on the Live state page can never change
`blindspot/dashboard/pages.py:431-432`, `blindspot/dashboard/session.py:158-191`

- The page says "0.0 (simulated time: number of trials so far)", but nothing calls `step()` on the console's
  simulator. It was still 0.0 after three accepted moves. The value is really read from the driver, but the label
  suggests a counter.
- Fix: say that time in this simulator advances only on the Fault injection page, or step it once per command.

### L2. A POST that ends early is still acted on
`blindspot/dashboard/server.py:189`

- A request with `Content-Length: 100` that sent only `step=valid` and closed was run (303).
- Fix: answer 400 if fewer bytes arrive than were announced.

## Explicit answers

### (a) Is any displayed value hard-coded or faked? No
Every value was traced to its source, and the page changed when the source did:

| Source changed | What the page did |
|---|---|
| Contract: workspace, speed, task, tolerance, a target's name and position | All followed. The speed cap in force became 23%, the lower of the two |
| Fake SDK: angles and pose | Shown exactly |
| One motor silent, then all streams silent | MISSING (None), never 0 |
| `move()` on both drivers replaced: refusal, acceptance, PAUSE_RECHECK, a string | Label, returned object and reason followed, on the "valid" and the "outside" button alike. `<script>` was escaped |
| Motors disabled | NOT ENABLED, and the valid move was refused |
| Drift rate 0.7 mm on the z axis | Gap 7.0 mm after 10 trials. Text, chart title and points followed |

- Currents and temperatures shown as numbers, and the test counts, were traced in the code and are covered by
  passing tests (`test_live_state_follows_the_readings`, `test_real_counts`). My own script did not perturb them.
- Fixed text is explanation only: notes, the banner, the footer. L1 is a misleading label, not a faked value.
- The PiPER readings are constants inside the mock, and the page says so.

### (b) Does it listen only on 127.0.0.1? Yes
- `netstat` for the running process showed one listener, `127.0.0.1:<port>`.
- Connections to this machine's other addresses, to `::1` and to `127.0.0.2` all failed.
- The address is a constant and there is no `--host` option.
- A missing or foreign `Host` and a foreign `Origin` get 403 (but see H1). A POST without an `Origin` is accepted:
  browsers send one, so this only admits local programs.

### (c) Is PiPER data always labelled as mocked, with no claim of real hardware? Yes
- The banner is on Overview, Live state, the PiPER page, and the console when PiPER is selected. It is in every
  screenshot that shows PiPER data.
- The Tests page says its PiPER tests use a fake SDK or a virtual bus. PROOF.md, README and DECISIONS.md all say
  no real arm was used, and hardware assumptions are marked UNVERIFIED.
- There is no route to real CAN: `connect()` is called only with the fake SDK, and the "no hardware" button only
  looks for the interface.

## Screenshots
I opened all 20. Each shows what its PROOF.md row says, and they look clean and professional.

## Also checked, no problem found
- 180 mixed requests from 12 threads: no errors. Oversized body, overlong address and garbage bytes: refused, and
  the server stayed up.
- Ctrl+Break during a test run: exit code 0 and no pytest process left.
- `remove_old` and `publish` leave files they did not create alone.
- Sabotage that was caught: a fixed verdict, a wrong drift rate, a missing position shown as 0.
- An unmodified copy passed the full proof with 20 screenshots.
- Earlier tests: 674 passed. `ruff check`: clean.

## Round 1 fixes

- **H1:** after every answer the server now reads and drops unread input (at most 1 MB, 2 s) before closing. Refused POSTs reset: 41 of 3000 cross-site before, 0 of 3000 after. Host, 413, 404 and 400: 0 of 1500 each. Tests cover six refusal paths and slow or endless bodies.
- **M1:** the `proof` extra now includes the `piper` extra, so the documented install has the SDK. Checked by a test of `pyproject.toml`, not by a fresh install (no network).
- **M2:** the old proof is removed before anything else, also when the browser is missing. PROOF.md is first overwritten with "No valid proof". A file open in another program is named, exit code 1.
- **M3:** targets, all contract values, all six PiPER rows, history rows, fault tables and the chart's points, lines and gaps are compared with values from outside the page. All five sabotages are now caught.
- **M4:** the requested coordinates are compared with the contract, and the exact SDK calls with values worked out from it. The sabotage is now caught.
- **L1:** the page now says that this simulator runs no trials, so its clock stands still.
- **L2:** a body shorter than its Content-Length gets 400 and nothing is run.
- The sabotages are kept as tests in `tests/test_visual_proof_sabotage.py`.

# Round 2

Second independent review, of the fixed work. All experiments ran in a scratch copy that imported its own
`blindspot`. No CAN bus was opened and the repository's `proof/` was not regenerated.

**High 0, medium 0, low 3.** All seven round 1 fixes work.

## Low

### R2-L1. The proof script takes the list of Layer 3 tests from the dashboard
`scripts/visual_proof.py:42, 820, 836, 721`

- `PARTS` is imported from `blindspot/dashboard/suite.py`, so the page and the "separate" count use the same list.
  A file dropped from the list goes unnoticed.
- Evidence: with the virtual-bus part removed from `PARTS`, the `test_suite` step passed (exit 0) with
  "226 of 226" instead of 240, still captioned "Results of the Layer 3 tests".
- `test_the_listed_files_exist` expects five files, so the test suite would catch this. The proof alone does not.
  The published screenshot shows all five files and 240 tests.
- Fix: write the five file names in the proof script and compare them with the files that the page lists.

### R2-L2. Values are asserted, but not all the labels that give them their meaning
`scripts/visual_proof.py:270-291, 333, 349-361, 500-588, 717-722`

These sabotages were not caught:

| Sabotage | Step |
|---|---|
| Chart legend colours swapped; end labels "True" and "Reported" swapped; chart title says z; dashed fault line gone | `fault_drift` |
| "Claimed" and "True" column heads swapped; "Reading number 777"; "Drift adds 9.9 mm" | `fault_drift` |
| "Current" and "Temperature" column heads swapped | `live_state` |
| "Latest result: WRONG"; button cards with another speed; requested y of 999 for the outside move | `console_simulator` |
| "NOT SELECTED" on the selected backend; "Allowed targets (99)" | `overview` |
| Part times of 77.7 s; a part titled "PiPER driver on REAL HARDWARE" | `test_suite` |
| An extra line "Real PiPER X connected" under the banner | `piper_mocked` |

- PROOF.md does not claim to have checked any of these, and all are right in the current screenshots.
- Fix: assert the table heads, the chart title, legend and end labels, and the part titles. The rest is optional.

### R2-L3. Killing the proof script outright leaves its dashboard running
`scripts/visual_proof.py:751-782`

- Evidence: after `Popen.kill()` on the script during `test_suite`, `python -m blindspot.dashboard` was still there
  23 s later. Its test run had ended by itself. Ctrl+C and failed assertions leave nothing behind.
- It is harmless: simulator and mock only, on 127.0.0.1.
- Fix: let the dashboard stop when a pipe from the script closes, or state this limit in DECISIONS.md.

## Round 1 fixes, checked by experiment

| Fix | Result |
|---|---|
| H1 | No reset in 600 requests each for cross-site, foreign Host, 413, 404, 400, 501, GET with a body and a normal POST, one at a time and again with 16 at once. 900 kB bodies: 0 of 200. Bodies of 5 MB, over the documented 1 MB limit: 2 of 40 reset |
| M1 | `proof` includes `blindspot[piper]`. Read, not installed (no network) |
| M2 | Old proof gone after a false assertion, a browser failure, a missing browser and Ctrl+C. A file that cannot be deleted gives exit code 1 and "No valid proof" |
| M3, M4 | The kept sabotage tests pass and test the right things. The remaining gaps are R2-L1 and R2-L2 |
| L1, L2 | The page says the clock stands still. A short body gets 400 and nothing is run |

## Also checked, no problem found

- **Threads:** with 400 idle connections, 200 half-sent bodies or 100 clients that never close, a page still came
  in under 0.03 s, and the threads of the last two cases ended (after 11.6 s and within 3 s). Headers sent one byte at a time can hold
  a thread for longer than 10 s, but only a local program can do that.
- **Deletion:** `../victim.png`, an absolute path, `mine.png`, a name inside a table cell, a folder named like a
  screenshot, and PNG files without a PROOF.md were all left alone. A PROOF.md with CRLF line ends still works.
- **Two proof runs at once:** both failed with exit code 1, and what was left said "No valid proof".
- **Flakiness:** none. The three `test_dashboard_*` files passed 18 of 18 runs, six at a time with four busy
  processes beside them. The two `test_visual_proof*` files passed 8 of 8, four at a time.
- **Loopback:** one listener, `127.0.0.1`. This machine's other addresses, `::1` and `127.0.0.2` could not be reached.
- **Real CAN:** `connect()` is called only on simulators and on the driver with the fake SDK.
- **Faked values:** none found. None is never shown as 0. Mocked labels are present wherever PiPER data is shown, no
  text claims real hardware, and the hardware assumption on the Live state page is marked UNVERIFIED.
- **Screenshots:** I opened all 20. Each shows what its PROOF.md row says.
- **Runs:** full proof in the copy: 20 screenshots, exit code 0, 21 s. New tests: 140 passed. Earlier tests: 674
  passed. `ruff check` is clean.

## After round 2 (build session)
- R2-L1 fixed: `scripts/visual_proof.py` has its own list of Layer 3 test files (`LAYER3_TESTS`).
- R2-L2 and R2-L3 deferred: listed under "Limits" in DECISIONS.md.
- M1 checked with a real install: `pip install ".[proof]"` in a clean virtual environment, with network, installed
  piper_sdk 0.6.2, playwright 1.66.1 and pytest, and the dashboard imported.
