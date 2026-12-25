# Review: Layer 7, reality witness and drift sentinel

Independent review of the uncommitted Layer 7 work. Nothing in the repo was changed except this file. All runs used a copy outside the repo.

**Result: 1 high, 3 medium, 7 low.**

- pytest in the copy: 1043 passed, 0 failed. `tests/test_visual_proof*.py` were left out, so those were not checked. `ruff check` is clean.
- **The MCUSUM numbers hold.** My own implementation, with another generator and h = 8.1, gives a = 4.307, b = 0.555, R^2 = 0.9983 (published 4.309,
  0.555, 0.9983). For sigma/rho of 1 or more it gives 4.226, 0.562, 0.9993. No condition's mean H differs by more than 1.2%. The false-alarm rate is
  1.01 times the target at h = 8.1. Silent failures at 2 mm agree within 0.4 trials, and the small-calibration warning agrees (2.8 and 1.3 times).
- Calibration, h and evaluation use separate data. I found no tuning, and the gap to the dossier is stated plainly.
- The plan file is unchanged since `ac6f4ee`. The committed seeds, grid, sizes and limits are the ones in the code.
- I did not run seed 9000 or 9100-9199. A run with seeds 5 and 77 gave the development figures in DECISIONS (84.8%, 24.2%).
- The agent has no way to acknowledge an alarm or set a baseline.

## High

### R7-H1: the first acceptance criterion fails, and the cause can be fixed properly
`blindspot/witness/markers.py:156-158`

86.6% within 0.5 mm in x/y and 27.8% within 2.0 mm in 3-D, where the plan needs 95%. The miss is reported honestly.

**The builder's diagnosis is right.** `cornerSubPix` places corners inwards. The renderer, pixel-centre convention, camera pose and marker border are not the cause.

| Corner method, development seeds | n | Tool corners inwards | x/y within 0.5 mm | 3-D within 2 mm | Mean z error |
|---|---|---|---|---|---|
| Current, seed 777 | 100 | 0.193 px | 86.0% | 33.0% | -2.26 mm |
| **Edge fit, seed 777** | 100 | 0.000 px | **100%** (95% within 0.034) | **100%** (95% within 0.171) | 0.00 mm |
| **Edge fit, seed 123** | 100 | 0.000 px | **100%** (95% within 0.032) | **100%** (95% within 0.185) | 0.01 mm |
| OpenCV's `CORNER_REFINE_APRILTAG`, seed 555 | 12 | 0.000 px | 100% | 100% (95% within 1.11) | 0.05 mm |

- **Blur drives it** (seed 123): 0.12 px at blur 0, 0.13 at 0.4, 0.20 at 0.8, 0.41 at 1.6. Without blur a bias remains, because each pixel averages an area.
- **The window matters:** half-width 2, 3 and 8 px give 0.32, 0.27 and 0.14 px. Noise hardly matters.
- **The size fits:** 0.197 px of a 76 px half-diagonal makes the marker 0.26% too small, so about 2.6 mm too far away at 1 m.
- **The renderer is right:** two methods that do not use `cornerSubPix` find the projected corners to 0.003 px or better.

**Fix:** find each marker side where the grey value crosses halfway between the local dark and light levels, fit a line, and intersect neighbouring lines.
Symmetric blur does not move a straight edge's halfway point, so this has a reason other than the score and no constant fitted to the truth. It also held (60 positions each,
all within both limits) at blur 0 and 1.6 and at noise 6. For real use it must refuse a side with too few or scattered edge points, and undistort points before fitting
lines. Record it in DECISIONS with both sets of numbers and remeasure on seeds not used yet, as the plan requires.

## Medium

### R7-M1: without drift, repeating a target raises a false alarm about every 6 trials
`blindspot/witness/experiment.py:364`, `:383`; `README.md` Layer 7; `witness_results.md` "End to end"

The camera's error is nearly constant at one place (0.9 to 2.3 standard deviations from the mean, by target). The sentinel subtracts one mean for all
places, so working at one place looks like drift. "0 alarms in 500 trials" holds because that run visits the targets in the calibration's order. The report does not say so.

- **Evidence** (240 calibration trials, then gateway, firewall, rendered camera, no drift): only A1, 5 alarms in 40 trials. Only A3 or only A12, 6 in 40. A1 to
  A3 in turn, 4 in 40. All twelve in a shuffled order, 0 in 60. The target is 1 in 500.
- **The fix for H1 does not remove it.** With the edge fit: 3, 5 and 3 alarms in 40 for one target, 0 in 40 for A1 to A3.
- The README mentions errors that depend on position, but not this consequence. Its false-alarm row says MET without "Gaussian noise only".
- **Fix:** say it in the README, results and DECISIONS, and measure no-drift sessions with repeated targets. A real remedy is a mean per target, or a
  covariance that allows for a standing offset. Either one needs its own recorded reason.

### R7-M2: errors over the tolerance that change direction never raise an alarm
`blindspot/witness/witness.py:308-331`; `README.md` "Limits"

The sentinel adds errors as vectors, so opposite ones cancel. Nothing compares a single error with the contract's tolerance.

- **Evidence:** error +1.9 and -1.9 mm in turn, tolerance 1.0, sigma 0.5: 120 of 120 trials out of tolerance, no alarm and no flag in the log.
- `witness_results.md` says back-and-forth drift was not measured. The README says only that steady drift was measured, not that this case is missed.
- **Fix:** state it as a known blind spot, and log an "over tolerance" flag per trial for Layer 8 to act on.

### R7-M3: safety rules can be removed without a test failing
`tests/test_witness_check.py`, `tests/test_witness_camera.py`, `tests/test_witness_sentinel.py`

I made 52 single changes and ran the Layer 7 tests. 23 were caught, 29 were not. Some of the 29 make no real difference. These do:

- `open_witnessed_gateway` without the firewall, or with the witness first.
- `check` holding moves for a drift alarm only, not for a blind or camera alarm.
- An alarm limit twice as high (`SentinelReading.alarm`).
- A bump limit of 5 px, a fit limit of 50 px, and a baseline that accepts a camera moving between its images.
- `measure` without a baseline no longer refused by its own check.
- A new baseline that keeps old evidence, or leaves no log entry. An acknowledgement that keeps the missing count.
- The sign of the error, and the "also without drift" share always 0.
- `observe` without its lock.

**Fix:** one direct test for each.

## Low

- **R7-L1: a robot that often reports nothing is never called blind.** `witness.py:45`, `:325`. With 2 of 3 claims missing, 80 of 120 trials went unmeasured and no alarm came. Drift is
  still found, but later (trial 7 became trial 10 at 0.238 mm per trial against the same setup with all readings). The rule is the plan's. List it as a limit, or add a share over the last trials.
- **R7-L2: an absurd claim counts as "no measurement", not as an error.** `sentinel.py:229-230`. Claims of x = 1e160 and 1e308 went through for two more moves and then raised "witness blind".
  1e100 raises drift at once. Treat an overflow as an alarm.
- **R7-L3: the joint-speed check can hardly fire.** `physics.py:164-169`. It divides by the time since the last *trial*, usually seconds, so 206 deg/s needs a turn no joint can make. The plan says
  "between readings". A joint that jumped 170 degrees in 0.05 s between two readings of one move gave "ok, 6 joints checked". Compare neighbouring readings.
- **R7-L4: the gripper works during an alarm, and the README does not say so.** It says "all moves are then held". DECISIONS mentions the gripper. Add it to the README.
- **R7-L5: a camera pushed so far that no table marker is visible is not flagged as bumped.** `markers.py:235-240`. A push of 900 mm gives "only 0 of 4 seen" and the blind alarm after 3 trials. It fails safe.
  Say so next to "all from 2 mm".
- **R7-L6: a new baseline accepts a displaced table marker.** `markers.py:205`. After one marker moved 2 mm, `set_camera_baseline` accepted the view and readings shifted by 1.5 mm, more than the
  tolerance. From 3 mm on it refused. Tell the operator in the README to put the marker back, and calibrate again.
- **R7-L7: text the log cannot hold ends the session.** `witness.py:359-364`. A camera error whose message holds a lone surrogate closed the gateway, and an `acknowledge` note with one blocked all moves for good. It fails
  safe, but the class says "any other failure counts as no measurement". Clean such text first.

## Checked and found in order

- Stale and replayed claims raise drift at trial 2, missing ones raise blind at trial 3. No missing value was filled in.
- An alarm holds agent, human, `home` and coordinate moves. With 16 threads and an alarm due on the first move, 1 was sent and 15 were held.
- A failed log entry closes the gateway. A failed acknowledgement keeps the alarm. A bump stays until a new baseline.
- A move that raises in the driver counts as a trial. Exceptions from camera or robot count as no measurement (apart from L7).
- Waiting is bounded, also with a broken clock and a camera driver that hangs.
- The measuring code gets only image, lens data and layout. No test or script opens a real camera.
- C1 to C10 are tagged in the code and listed in DECISIONS. The witness and the sentinel import and run without OpenCV.

## Round 1 fixes

By the fixer, following amendment 1 of the plan. New numbers are from the one run with seed 9100 unless stated. "Mutant" means that the change was put into a copy and a test now fails.

- **H1 fixed:** corners come from lines fitted to the marker's sides, in undistorted pixels. x/y 86.6% -> 100%, 3-D 27.8% -> 100% (95% within 0.034 and 0.190 mm). Partly covered, ragged, faint or cut-off sides give no measurement. Tested at four blur levels and with a distorted lens.
- **M1 fixed:** a mean per target, and at least 0.1 mm of standard deviation with a camera. No drift: 0 alarms in 240 trials on one repeated target, 0 in 240 on A1 to A3, 0 in 240 in random order. "Gaussian noise only" is now in the README and the results. Left as a limit: a place that was not calibrated can still raise false alarms (up to 4 in 80 in a development run).
- **M2 fixed in part, by design:** a "large error" alarm at tolerance + 4.5 standard deviations, and `over_tolerance` in the log for each trial. Errors between the two limits that change direction can still go on without an alarm; measured and stated in the README.
- **M3 fixed:** a direct test for each item of the list, all checked as mutants. The rest of the 29 and 39 changes to the new code were tried too; what survives makes no difference (see below).
- **L1 fixed:** blind after 3 of the last 5 trials.
- **L2 fixed:** 1e160 and 1.7e308 raise "large error" and "drift" on the first trial.
- **L3 fixed:** joint speed uses neighbouring readings. 170 degrees in 0.05 s is now suspicious (3400 deg/s).
- **L4 fixed:** the README says that the gripper is not held.
- **L5 documented,** and the reason now says that the markers are covered or the camera points elsewhere.
- **L6 fixed:** a table marker displaced by 1 mm or more is refused (tested at 1.0, 1.1 and 2 mm; the limit is 1 px, about 0.6 mm). The README tells the operator what to do.
- **L7 fixed:** such text is escaped before it is logged. Notes and camera errors with a lone surrogate no longer close anything.
- **Mutants that still survive:** `_wait` without `max(most, stable_readings)` (the time limit ends it at the same reading) and `_tool_position` without its last finite check (the fit check before it already refuses).

## Round 2

By a new reviewer, in a copy outside the repo, with seeds other than 9000 and 9100-9199. Only this section was added to the repo.

**Result: 0 high, 0 medium, 5 low. No high or medium finding remains.**

### Low

- **R7-2-L1: a partly covered, shadowed or glare-lit marker can still give a wrong position instead of none.** `markers.py`, `FIT_LIMIT_PX = 1.0`; `README.md` ("covered marker, even in part").
  I disturbed the picture of the tool marker at random and counted accepted positions that were more than 1 mm wrong (the tolerance):

  | Disturbance | Images | Accepted | Over 1 mm wrong | Largest error |
  |---|---|---|---|---|
  | Bar across a side, any angle | 650 | 28 | 2 | 2.0 mm |
  | Strip parallel to a side, over its whole length (contrived) | 500 | 204 | 62 | 17.1 mm |
  | One shadow edge | 450 | 307 | 49 | 6.9 mm |
  | Soft bright spot | 100 | 98 | 41 | 6.3 mm |

  - **Consequence:** such an error appears in the witness error and so leads to false alarms, which is the safe side. By reasoning, not measurement: it hides real drift only if it happens to cancel it.
    No published number is affected, since the simulation has even light and no covering.
  - **Why it passes:** a marker with all sides shifted a little still looks nearly square. In 60 undisturbed images the fit was off by at most 0.031 px, but the limit is 1.0 px. The eight largest errors of the second strip run (250 images) had 0.077 to 0.51 px.
  - **Fix:** say in the README that partial covering is *usually* refused and that shadows and glare can shift a reading. A tighter fit limit would catch many cases, but needs its own recorded reason and check.
- **R7-2-L2: a target calibrated with an offset over the tolerance is accepted, and the log then says it is within tolerance.** `witness.py`, `"over_tolerance"`; `sentinel.py`, `calibrate_by_target`.
  With tray_A1 calibrated at 5 mm off, 20 trials gave no alarm and `over_tolerance: false` beside `error_mm: [5, 0, 0]`. The README warns that whatever is in the calibration counts as normal, but this case can be recognised.
  Layer 8 is meant to use the flag. **Fix:** refuse or report a target mean longer than the tolerance, or document that the flag is measured from the calibrated mean.
- **R7-2-L3: 10 errors are enough for a target's own mean, but far too few for the stated false-alarm rate.** `sentinel.py`, `MIN_TARGET_ERRORS = 10`. If the noise is at or above the 0.1 mm floor, a mean from 10, 30 or 100
  errors gives 13, 5 or 2 times the target rate (own simulation, true covariance). The README says that hundreds are needed, but not how bad 10 is. It is on the safe side. In the rendered camera, whose noise is below the floor, 10 per target gave 0 alarms in 300 trials.
- **R7-2-L4: a table marker displaced by less than the 1 px limit can shift a reading by more than the tolerance.** Displaced by 0.4 mm in both x and y, it was accepted and shifted readings by up to 1.07 mm; 0.5 mm in x gave 0.90 mm, 1.5 mm in height gave 0.67 mm.
  Calibrating afterwards absorbs this, and a later shift tends to raise drift. The README gives the limit (about 0.6 mm) but not this effect.
- **R7-2-L5: small text error.** The comment at `Alarm.kind` in `witness.py` does not list `LARGE_ERROR`.

### Round 1 findings, checked again

| Finding | What I got | Verdict |
|---|---|---|
| H1, position | 80 of 80 random positions within both limits (95% within 0.036 and 0.188 mm, mean z error -0.001 mm). Also 80 of 80 each at blur 0, 1.6 and 2.5 px and at noise 6 | fixed |
| H1, turned markers | Turned 0 to 135 degrees with a wider lens (marker about half the size): 105 of 105 measured, largest 3-D error 1.99 mm. Weakest along the pixel rows, as DECISIONS says | in order |
| M1, repeated target | Own calibration (480 trials): 0 alarms in 60 trials each on A1, A3, A12, A5 and A1 to A3. Drift on A3 alone is still seen: trial 5 at 0.05 mm, trial 3 at 0.238 mm, next move held | fixed |
| M2, alternating | Own simulation: seen as a large error in 71.9% (sigma 0.5, 1.9 mm), 9.9% (1.0, 1.9 mm) and 78.9% (0.1, 1.2 mm) of runs; published 71.0%, 9.6%, 79.7%. The part that stays unseen is stated plainly | fixed as planned |
| M3, tests | 19 changes of my own: 17 caught. The two survivors make no practical difference (relabelling a bump that is already flagged; not updating the sentinel during another alarm, when moves are held) | fixed |
| L1 to L7 | Code and tests read; the blind window, joint speed, absurd claims, text and baseline refusal were also among the changes above | fixed or documented |

### Spec, rules and honesty

- **Law and false alarms:** an MCUSUM written without the repo's code gives a = 4.306, b = 0.555, R^2 = 0.9981 and 1.02 times the target rate at h = 8.1. The difference to the dossier is stated plainly.
- **Published files:** `witness_results.md` is exactly what the script makes from the JSON, and the CSV agrees with it. With calibration seed 42 the present code gives the published h (8.0820 and 8.1150) and the
  same camera calibration, number for number. The numbers I compared in README and DECISIONS match.
- **All five acceptance criteria are met** or reported as asked. Seed 9100 was not run, so those numbers were not reproduced bit for bit, and "run once" cannot be proved from the files.
- **No leak of the truth:** the tracker gets only image, lens and layout. The simulated layout and lens are exact, which the README and results say. I found no constant fitted to the results or the dossier.
- **Missing values** stay None through observation, sentinel and log. Every alarm kind holds `move`.
- Layers 1 to 6 are unchanged: the diff touches only DECISIONS, README, `pyproject.toml` and `tests/conftest.py`, which now also blocks a real camera. C1 to C11 are tagged and listed.
- **Tests:** 123 Layer 7 tests and 973 others passed, none failed. `ruff check` is clean. `test_visual_proof*.py` were not run.

### Round 2 fixes

- L1: README corrected; the fit limit is unchanged and recorded as open in DECISIONS. L2: such a calibration is now refused, with a
  test. L3, L4: effects stated in the README. L5: comment corrected.
