# Layer 7 report
Verdict: PASS WITH NOTES
Tests: 1154 passed, 0 failed. Ruff: clean

Layer 7 compares where the robot **says** it is with where a camera **sees** it, once per trial, and adds up small differences until they are too many to be chance. Everything here is simulation: computed noise and drawn images. No real camera or arm was used.

## Acceptance criteria (table: criterion, status, evidence)

| Criterion | Status | Evidence |
|---|---|---|
| ArUco measurement on synthetic frames recovers known positions within a stated error | MET | Stated: 95% within 0.5 mm in x/y and 2.0 mm in 3-D. Got 500 of 500 within both, reproduced, and again on a new seed. My own script with 100 other positions: 95% within 0.03 mm (x/y) and 0.23 mm (3-D). Test: `test_positions_are_recovered`. **The first attempt missed both limits**, see below |
| A camera-bump test is detected | MET | All pushes of 2 mm or 0.1 degrees and more were flagged, 39 of 40 at 1 mm, 0 of 40 at 0.5 mm. No false flag in 500 frames. My own pushes and one moved table marker were flagged too. Tests: `test_camera_bump_is_flagged_until_a_new_baseline`, `test_one_moved_reference_marker` |
| False-alarm rate holds on fresh no-drift data at two or more noise levels | MET | Six levels, 400,000 fresh trials each: 0.95 to 1.08 times the target of 1 in 500. New seed: 0.96 to 1.03. My own separate MCUSUM code: 0.99. **Gaussian noise only** |
| Detection-law fit reported, difference from the dossier stated plainly | MET | a = 4.31, b = 0.555, R^2 = 0.9982, against 3.8, 0.59 and 0.999. The results file and README both say that the dossier's law is not reproduced |
| Silent failures reported at sigma = 2 mm | MET | Table in `witness_results.md`: 4.3 to 13.5 on average, depending on the drift. My own code gives about the same |

| Build item | Status | Evidence |
|---|---|---|
| Simulated and real camera behind one interface | MET | `witness/camera.py`. The real one is marked UNVERIFIED and tested only with a fake. `tests/conftest.py` makes any test that opens a camera fail |
| ArUco position, fixed table markers, bump flag | MET | `witness/markers.py`. It gets only the image, lens data and marker layout, never the simulated truth |
| Physics checks, current skipped on unreliable joints | MET | `witness/physics.py`, `test_moved_without_current`. Skipped is never shown as ok. The simulator has no joint readings, so joint checks are tested only on made-up readings |
| One witness error per trial, claimed against observed | MET | `test_one_entry_per_trial`, `test_the_error_is_claimed_minus_observed`. Missing stays None |
| MCUSUM, thresholds per noise level on separate data | MET | Separate seeds for calibration (42) and evaluation (9100). It matches the plain formulas in a test and my own version |
| Sweep with the real sentinel, and the fit | MET | 42 conditions, 2000 runs each, no run without an alarm |

**Do the published files reproduce?** Yes. In a separate copy, `scripts/evaluate_witness.py` gave all three result files byte for byte (131 seconds).

**Does anything look tuned?** I found no sign of it. The dossier's numbers appear only where the results are compared with them. A new evaluation seed (777123) gave the same picture. The plan was committed before the code files were created, and its amendment before the final run. Git cannot prove that seed 9100 was run only once, but my seed agrees with it.

## Key numbers

| Measured | Published (seed 9100) | My seed (777123) |
|---|---|---|
| Position, 95% within: x/y and 3-D | 0.034 and 0.190 mm | 0.035 and 0.223 mm |
| False alarms, times the target | 0.945 to 1.075 | 0.958 to 1.030 |
| Law, 42 conditions: a, b, R^2 | 4.310, 0.555, 0.9982 | 4.309, 0.554, 0.9984 |
| Law, noise at least as large as the drift per trial | 4.230, 0.563, 0.9992 | 4.232, 0.562, 0.9993 |
| Silent failures at 2 mm noise, drift 0.238 mm per trial | 8.7 (alarm at trial 13.7) | 8.7 (13.7) |
| Drawn camera images, drift 0.238 mm per trial | alarm at trial 3, 10 of 10 | trial 3, 10 of 10 |
| Drawn camera images, drift 0.05 mm per trial | alarm at trial 6 or 7 | trial 6 or 7 |
| Drawn camera images, no drift | 0 alarms in 500 | 0 in 500 |

My separate MCUSUM code, sharing nothing with the project: a = 4.310, b = 0.555, R^2 = 0.9983.

**My own full sessions** (gateway, firewall, simulated arm, drawn camera, sentinel), fault from trial 5:
- Replayed or frozen position: alarm at trial 6, next move held. At trial 5 the simulated spoof has no older reading to replay, so trial 6 is the first false one.
- Position missing: alarm at trial 7, next move held.
- Camera pushed 5 mm: alarm at trial 5, next move held.
- No fault: no alarm. Every log verified.

## Things the user must know (max 5 bullets, plain language)

- **Do not quote the dossier's law as confirmed.** The measured law is H = 4.31 * (sigma / rho)^0.555, not 3.8 and 0.59. My separate code agrees with the new numbers. Change the entry text, or show both.
- **The position test failed the first time** (86.6% and 27.8%, where 95% was needed). A standard OpenCV step put blurred corners slightly too far inside. The method was replaced, with a reason that does not depend on the score, and measured on new data. README and DECISIONS say so. Say it too if you quote the 100%.
- **The accuracy is for perfect conditions:** exact lens data, exact marker places, even light, no arm in the picture. A real camera will be worse. In the reviewer's tests, shadows and glare shifted a reading by up to 7 mm.
- **The 1 in 500 false-alarm rate holds for ideal noise and a very large calibration.** With only 100 calibration trials it is about 2.6 times worse. With drawn images there were 0 alarms in 500 trials, too few to prove a rate.
- **Some errors can stay unseen.** Errors that switch direction cancel out. With 1 mm of noise, errors of 1.9 mm to and fro were caught as a large error in about 10% of runs. A fault that moves the arm and all markers together is not seen at all.

## Deferred / UNVERIFIED

**UNVERIFIED on hardware** (all tagged in the code and listed in DECISIONS.md; I found no untagged one):
- C1 to C3: lens data; marker places and sizes; offset from tool tip to marker.
- C4 to C6: camera buffering, image size and focus, opening and timing.
- C7 to C9: limits for joint speed, current and temperature.
- C10 and C11: time for the arm to settle; brightness response of the camera.

**Low severity, open:**
- A partly covered or shadowed marker can give a wrong position instead of none. A stricter limit needs real images.
- A table marker displaced by less than about 0.6 mm is accepted and can shift readings by about 1 mm.
- Ten calibration errors are enough for a target to get its own mean, but give far more false alarms than intended. The README says so.
- At a place that was never calibrated, false alarms are more likely.
- Physics findings are only logged. They raise no alarm.
- During an alarm the gripper still works. The README says so.
- The command-line server does not use the witness yet.
- A calibration cannot be saved to a file or loaded. It must be made in the same program.
- Only steady drift along x was measured.

## What the next layer needs

- **A way to move during an alarm.** All moves are held then, `home` included (I checked). The policy for medium risk is "move to reference pose, re-measure", so Layer 8 needs its own approved path for that move.
- **A way to call something a spoof.** Layer 7 has no "spoof detected" alarm. A replayed position shows up as "large error" and "drift" together, and the timestamp check marks it suspicious in the log. Layer 8 must decide what counts as a spoof.
- **Act 3 is in reach for replayed readings:** the alarm came on the second trial after the spoof was switched on. **Missing readings need three trials**, so they would not meet "within 2 trials".
- **Act 2: fix the predicted range before running.** Use the measured law, not the dossier's. With the camera the sentinel counts on 0.1 mm of noise, so at 0.238 mm per trial the law predicts about 2.7 trials, and the measurement gave 3. At that speed the alarm comes before any trial is over the tolerance. To show a silent-failure counter rising with BlindSpot on, the noise must be larger, and that must be said.
- **For the policy:** `check.alarms` (drift, large error, witness blind, camera), and in the log `witness_error` with `over_tolerance`, and `alarm`. After re-measuring, `acknowledge` clears the alarms and the evidence.
- **Without BlindSpot** the demo needs a session with neither firewall nor witness. `SimBackend` already has the drift and spoof faults.
