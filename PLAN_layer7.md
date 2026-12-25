# Plan: Layer 7, reality witness and drift sentinel

Baseline before this layer: 1027 tests passed, ruff clean.
**This plan is committed before any code of this layer exists.** Rules, seeds, grid, definitions and stated errors below are
fixed. A missed target is reported as missed. A later change needs a reason other than the score, is recorded in DECISIONS.md with
the numbers before and after, and is measured on seeds not used until then.

## Files
| File | Purpose |
|---|---|
| `blindspot/witness/camera.py` | `Camera` interface, `SimCamera` (rendered frames), `OpenCvCamera` (real, UNVERIFIED) |
| `blindspot/witness/markers.py` | ArUco detection, tool position in the arm base frame, camera-bump check |
| `blindspot/witness/physics.py` | Consistency checks on the robot's own readings |
| `blindspot/witness/sentinel.py` | MCUSUM, calibration, threshold record |
| `blindspot/witness/witness.py` | `RealityWitness`: one witness error per trial; `WitnessCheck` for the gateway pipeline |
| `blindspot/witness/experiment.py`, `scripts/evaluate_witness.py` | Measurements; write `witness_results.json`, `.md`, `witness_sweep.csv` |
| `tests/test_witness_*.py`, `tests/conftest.py` (guard: no test opens a real camera) | Tests |
| `pyproject.toml` | extra `witness`: opencv-python-headless |
| `README.md`, `DECISIONS.md` | Docs |

Layers 1-6 code is not changed. The Layer 2 placeholder CUSUM and its CSV files stay as they are.

## Camera and markers
- Pinhole camera looking down on the table, 1920x1080. Four fixed reference markers with known table positions around the
  workspace, one marker on the tool. `SimCamera` draws real ArUco images by perspective projection with anti-aliasing, blur and
  sensor noise (seeded), at the arm's TRUE position, which it gets from a function. It never sees the claimed one.
- Measurement: camera pose from the reference markers, tool marker pose, then position in the arm base frame. The measuring code
  gets only the image, the lens data and the marker layout, never the simulated truth.
- Missing tool marker, too few reference markers (under 3 of 4), no frame, a frame identical to the last (frozen feed), or a
  position that is not finite: no measurement (None) with a reason. Never 0.0 and never the last value.
- **Camera bump:** reference marker corners are compared with a baseline from set-up. Mean shift of any marker over 1.0 px
  flags "camera bumped" (all moved) or "reference marker moved" (some). No measurement counts until the operator sets a new baseline.
- **Stated error** on synthetic frames, 500 random positions in the sample workspace: 95% within 0.5 mm in x/y (together)
  and within 2.0 mm in 3-D. Missing measurements are counted and reported, not left out silently.
- Everything about the real camera, lens, mounting and markers is UNVERIFIED (tags C1...). `OpenCvCamera` is tested with a
  fake capture object only. No test or script opens a real camera.

## Physics checks
Each check answers ok / suspicious / skipped with a reason, and uses only readings present and flagged valid:
timestamp not moving forward (replay, stale); reported position unchanged although a move was sent; reported position away from the
commanded one after it should have arrived; joint faster than possible between readings; joint moved but no current (skipped for joints whose
current is flagged unreliable); temperature jump. Limits about the real arm are UNVERIFIED. Skipped is never shown as ok.

## Witness error and sentinel
- One witness error per trial, claimed (driver's `read_state`) minus observed (camera), as a 3-D vector. A trial is a move carried
  out to a target other than `home`, as in Layer 6. If either side is missing the error is None: logged, not fed to the
  sentinel, and 3 in a row raise a "witness blind" alarm.
- **MCUSUM (Crosier 1988)** on the error minus its calibrated mean, scaled by the calibrated covariance; k = 0.5; alarm
  when the length of the sum exceeds h.
- Mean and covariance per noise level come from no-drift data. h per noise level comes from separate no-drift data, for 1 false alarm per 500
  trials (alarms / trials, reset after each alarm). At least 400,000 trials per level for h.
- `WitnessCheck` sits after the firewall. In `observe` it measures and logs (`witness_error`, `alarm`). In `check` it holds
  moves while an alarm is active, until an operator acknowledges it. A failure inside it counts as "no measurement", never as ok, and does not
  close the gateway. What to do about an alarm (re-measure, re-plan, halt) is Layer 8.
- On a real arm "sent" is not "arrived": the witness waits, with a limit, for the claimed position to settle. UNVERIFIED.

## Measurements (all simulation; numbers fixed now)
- Calibration seed 42. Fresh evaluation seed 9000. No data is used for both.
- **False alarms:** fresh no-drift data at every noise level, 400,000 trials each. The rate holds if it is within 20% of 1/500 at each level.
- **Sweep:** sigma 0.1, 0.3, 0.5, 0.75, 1.0, 2.0 mm; rho 0.02, 0.05, 0.1, 0.2, 0.238, 0.5, 1.0 mm per trial: 42 conditions, 2000 runs each, cap 2000 trials.
  H = mean number of trials from the start of drift to the first alarm, all alarms counted. The share of alarms that the same noise without drift would have
  given by then is reported beside it.
- **Fit:** least squares on log H against log(sigma/rho) over all 42 conditions is the headline. A second fit over sigma/rho >= 1 is reported beside it. Dossier: a = 3.8,
  b = 0.59, R^2 = 0.999. Any difference is stated plainly as a finding. Nothing is tuned toward it.
- **Silent failures at sigma = 2 mm:** trials whose true error is over the contract's tolerance (1.0 mm) before the alarm: mean, median and 95th percentile per rho.
- **Camera bump:** pushes of the simulated camera by 0.5 to 20 mm and 0.1 to 2 degrees; detection rate per size, and false bump flags on 500 frames without a push.
- **End to end with rendered frames:** calibrate on the camera's own errors, then drift through Gateway, SimBackend, SimCamera and sentinel. Also false
  alarms on fresh rendered no-drift frames (few frames, so imprecise: reported, not judged).
- **Small calibration samples:** false-alarm rate if mean and covariance come from only 100 or 500 trials, reported as a warning for real use.
- Noise in the sweep is Gaussian from the Layer 2 injector's model. How far the camera's own errors are from that is reported.

## Acceptance criteria
| Criterion | How tested |
|---|---|
| ArUco recovers known positions within a stated error | the 500 positions above, script and a smaller test |
| Camera bump detected | tests and the table by size |
| False-alarm rate holds on fresh data at two or more levels | six levels, fresh seed |
| Fit reported, difference from dossier stated | script output, README, DECISIONS |
| Silent failures at sigma 2 mm reported | script output |

## Amendment 1, after the first measurement (seed 9000) and review round 1

Committed before the changes were built or measured. The first results (position accuracy missed: 86.6% in x/y, 27.8% in 3-D) stay published in
DECISIONS.md. Targets, grid, sample sizes, k, the false-alarm target and the fit are unchanged. The final measurement uses evaluation seed **9100**, once.
Seeds 9100 to 9199 were not used before. Calibration seed stays 42.

| Change | Reason (not the score) |
|---|---|
| Marker corners: each side is located where the brightness crosses halfway between dark and light, lines are fitted, and neighbouring lines intersected. Occluded or scattered edges give no measurement | `cornerSubPix` puts blurred corners about 0.2 px inwards, which grows with blur. The marker looks too small and so too far away: a systematic error of a library function, confirmed by two methods that do not use it |
| The calibrated mean of the witness error is kept per target (a raw move uses the target it matches; an unknown place uses the overall mean). The covariance is the spread within targets | Camera errors depend on the place. Mixed into one mean, repeating one target looks like drift |
| The covariance used with a camera has a floor of 0.1 mm standard deviation per axis (a tenth of the sample contract's tolerance) | Otherwise tiny systematic errors, far below what matters, raise alarms. It applies to the camera path only, not to the Gaussian sweep |
| New alarm "large error": one trial whose error, minus the mean, is longer than the tolerance plus 4.5 standard deviations (largest axis) | Errors that alternate in direction cancel in the MCUSUM. Layer 8 also needs "one large witness error". Its own false-alarm rate is reported beside the sentinel's |
| "Witness blind" also when 3 of the last 5 trials have no measurement | Two of three missing never raised it |
| A finite but absurd claimed position is a large error, not "no measurement" | It is a lie, not a gap |
| A new baseline is refused if the reference markers do not fit their known layout | A displaced marker would shift every reading |

Added measurements: no-drift trials with rendered frames for one target repeated, three targets in turn, and random order (reported);
alternating errors.
