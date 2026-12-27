# DECISIONS

A running log of ambiguous calls made while building Layer 1 (Foundations), each
with a one-line reason.

- Build backend: setuptools with automatic package discovery (`[tool.setuptools.packages.find]`,
  `include = ["blindspot*"]`) -- simplest standard choice, no extra build tool dependency.
- Python requirement `>=3.11` as specified -- lets us use `X | None` unions and modern
  typing freely.
- Dataclasses, not pydantic, for `Command`/`RobotState`/`TrialRecord`/`Decision` -- these
  are simple internal value/record types; stdlib dataclasses avoid an extra runtime
  dependency for something this small, per the task's explicit instruction.
- `Command`, `RobotState`, `TrialRecord`, and `Decision` are all `frozen=True` -- each
  represents an immutable point-in-time snapshot or record; later layers (notably the
  hash-chained log) need these to be stable once constructed, so no dataclass here was
  left mutable.
- `TrialRecord.flags` uses `field(default_factory=list)` as required by the spec; note
  that freezing the dataclass prevents reassigning `flags` itself but does not prevent
  mutating the list's contents in place (a known limitation of frozen dataclasses with
  mutable field values) -- acceptable here since no code path currently mutates it after
  construction, flagged for later layers' awareness.
- `RobotState` joint count: left generic (tuple length, not hardcoded), but the test
  suite and docstring use 6 joints as the illustrative default, matching a common
  6-DOF arm configuration (consistent with the target hardware class, AgileX PiPER X).
- `RobotState` validity representation: chose **parallel boolean tuples**
  (`angles_valid`, `current_valid`, `temp_valid`) over a single `valid_fields:
  frozenset[str]` -- parallel tuples give per-joint, per-field granularity (e.g. joint
  3's temperature sensor can be invalid while its angle reading is valid) without
  inventing a composite "field:index" key scheme a frozenset would need.
- `RobotState.__post_init__` additionally rejects internally-contradictory state
  (a `None` reading paired with its valid flag set to `True`, or mismatched tuple
  lengths across the six tuples) -- enforces the "never silently becomes 0.0" rule
  at construction time rather than trusting callers.
- `DecisionType` is a `str` `Enum` (as the spec says) with values `CONTINUE`,
  `PAUSE_RECHECK`, `HALT` -- string enum lets it compare equal to plain strings
  (e.g. from deserialized logs) while still being a real enum.
- `ContractValidationError` subclasses `ValueError` as specified; every raised
  message names the specific offending field (e.g. `"workspace_mm.x"`,
  `"max_speed_pct"`) to make the "reject malformed contract" tests and real
  operators' lives easier.
- `on_block` closed set: `{"halt_and_notify", "halt", "pause_and_notify"}` -- covers
  the reasonable responses to a *blocked* command (simply rejected, e.g. out of
  workspace bounds or disallowed target): stop everything, stop and tell someone, or
  pause since a block may be transient.
- `on_alarm` closed set: `{"pause_and_recheck", "halt_and_notify", "continue_and_log"}`
  -- covers the reasonable responses to a *reality-check/drift alarm*: pause and
  recheck is the safe default, halt_and_notify is the hard escalation, and
  continue_and_log is reserved for low-severity/diagnostic-only tasks that explicitly
  accept the risk rather than interrupting the run.
- Validation order in `contract.py` short-circuits on the first failing rule (e.g. the
  shipped `bad_contract.yaml` fixture has both a bad workspace bound and a bad speed
  value, but only the workspace error is raised, since workspace is validated first) --
  acceptable since the spec only requires *a* clear error naming *a* specific bad field,
  not an exhaustive multi-error report.
- `max_speed_pct` and `tolerance_mm` are coerced to `float` via a safe `try/except`
  before range-checking, so that YAML's integer or string-like numeric values don't
  fail validation just because of type -- only genuinely non-numeric values raise.
- `trials` must be a real `int` (explicitly rejecting `bool`, since `bool` is a
  subclass of `int` in Python and `True == 1` would otherwise silently pass) and must
  be positive.
- RNG: single shared seed source in `blindspot/core/config.py`, default seed constant
  `DEFAULT_SEED = 42` -- arbitrary but fixed and documented; any constant works, 42 is
  simply a conventional choice. Overridable via `Config(seed=...)` or the module-level
  `set_seed(...)`/`get_rng()` pair. All BlindSpot code should draw randomness only
  through `get_rng()`, never the global `numpy.random` module, to guarantee
  reproducibility across runs with the same seed.
- `setup_logging()` is made idempotent by checking for an existing `StreamHandler` on
  the `"blindspot"` logger before adding a new one, and sets `propagate = False` so
  messages aren't duplicated via the root logger if the root logger also has handlers.
- `Robot` abstract interface lives in `blindspot/core/robot.py` with exactly the three
  methods specified (`read_state`, `move`, `gripper`) and no implementation --
  Layer 3 will provide the real AgileX PiPER X driver; a Layer 2 simulated arm will
  provide another concrete implementation. Neither is built here.
- `blindspot/sim/` contains only an `__init__.py` placeholder docstring, per spec --
  no simulation logic, injectors, or calibration code added.
- Ruff config: `line-length = 100` (explicitly allowed by the task), `target-version =
  "py311"` (matches the `requires-python`), and `select = ["E", "F", "I", "UP"]`
  (pyflakes/pycodestyle errors, isort import sorting, and pyupgrade modernization
  rules) -- a reasonable, not overly strict, default rule set for a small foundation
  library. `UP042` ("inherit from `enum.StrEnum`") is explicitly ignored because the
  task spec requires `DecisionType` to be `class DecisionType(str, Enum)`, not
  `enum.StrEnum`.
- `contracts/place_samples.yaml` ships with exactly the values given in the task spec
  (task `place-samples`; workspace x [150,450], y [-200,200], z [20,300]; max_speed_pct
  30; 12 tray targets `tray_A1`..`tray_A12` plus `home`; trials 500; tolerance_mm 1.0;
  on_block `halt_and_notify`; on_alarm `pause_and_recheck`) -- no deviation from spec.
- `tests/fixtures/bad_contract.yaml` deliberately violates two rules at once (workspace
  `x` min >= max, and `max_speed_pct` = 150 which is out of `(0, 100]`) to exercise the
  "reject malformed contract" path required by the spec; additional single-violation
  cases (bad `trials`, bad `tolerance_mm`, empty `allowed_targets`, bad `on_block`, bad
  `on_alarm`, missing required field) are covered via constructed temp-file YAML in
  `tests/test_contract.py` rather than additional fixture files, to keep each failure
  mode isolated and easy to read in the test itself.
- Added a minimal `.gitignore` (`__pycache__/`, `*.pyc`, `.pytest_cache/`,
  `.ruff_cache/`, `*.egg-info/`, `.venv/`) even though not explicitly requested --
  `pip install -e` and running pytest/ruff locally generate these, and keeping them
  out of version control keeps the tree limited to intentional source files.
- Post-Layer-1-review fix: `max_speed_pct`, `tolerance_mm`, and each `workspace_mm`
  axis bound (min and max) now explicitly reject `bool` with a named-field
  `ContractValidationError` before the `float(...)` coercion, the same pattern
  already used for `trials` -- `bool` is an `int` subclass, so `float(True) == 1.0`
  previously let a YAML boolean silently masquerade as a valid numeric value instead
  of being rejected.
- Post-Layer-1-review fix: `workspace_mm` axis bounds now explicitly reject NaN via
  `math.isnan(...)` before the `min < max` check, since `nan >= nan` (and any NaN
  comparison) is always `False`, so the existing `lo >= hi` guard alone silently let
  a NaN bound through. `max_speed_pct`'s `0 < x <= 100` and `tolerance_mm`'s `x > 0`
  checks already reject NaN correctly as a side effect of their chained/one-sided
  comparisons starting from a concrete number, so no additional NaN guard was needed
  for those two fields.
- Post-Layer-1-review fix: `allowed_targets` now rejects exact-string duplicates
  (`len(set(...)) != len(...)`) with a named-field `ContractValidationError`.
  Judgment call: duplicate detection is case-sensitive (`"Home"` and `"home"` are
  treated as distinct targets), matching how target names are compared everywhere
  else in this loader (plain string equality, no case-folding) -- introducing
  case-insensitive comparison only for the duplicate check would be an inconsistent,
  unrequested behavior change.
- Added tests for all three fixes above (`tests/test_contract.py`): a boolean
  `max_speed_pct`/`tolerance_mm`/workspace bound, a boolean `trials` (previously
  correct but untested), duplicate `allowed_targets`, and a NaN workspace bound --
  each asserting `ContractValidationError` is raised.
- Round-2-review fix: the NaN guards for `workspace_mm` axis bounds and
  `tolerance_mm` were widened from `math.isnan(...)` to `not math.isfinite(...)`,
  which also rejects `+inf`/`-inf` (e.g. `tolerance_mm: .inf` previously passed
  `tolerance_mm > 0`, and `workspace_mm.z: [-.inf, .inf]` passed both the NaN check
  and `lo >= hi`, since `-inf < inf`). `max_speed_pct` was unaffected -- its
  `0 < x <= 100` bound already rejects both `inf` and `-inf`. Added
  `test_infinite_workspace_bound_rejected` and `test_infinite_tolerance_mm_rejected`
  to cover this.

# Layer 2 (Simulation)

A running log of ambiguous calls made while building Layer 2 (Simulation: the
simulated arm, fault injectors, trial runner, and calibration experiment), each
with a one-line reason.

- Touched `README.md` (a Layer 1 file) to describe the new Layer 2 scope and list
  its files -- the only Layer-1-authored file changed in this layer; no Layer 1
  source code (`blindspot/core/*`) was modified. Justified because the README is
  the project's scope description and would otherwise be stale/misleading about
  what the repo contains.
- `SimulatedArm.__init__` signature: `SimulatedArm(contract=None, drift=None,
  witness_noise=None, spoof=None, initial_position_mm=(0,0,0))` -- matches the
  spec's suggested signature exactly; `initial_position_mm` was added as an extra
  optional kwarg (defaulting to the origin) purely for test convenience, with no
  effect on default behavior.
- Position-vs-joint-angle simplification: `RobotState.joint_angles_deg` (and the
  other two joint tuples) use a fixed length of 3 (`N_JOINTS = 3` in
  `simulated_arm.py`), one slot per Cartesian axis (x, y, z), directly carrying
  the xyz position/noise values rather than doing any real forward/inverse
  kinematics. `joint_current_a`/`joint_temp_c` are filled with constant
  placeholder values (0.0 A / 30.0 C) since this simulation does not model motor
  current or temperature at all -- they exist only so the `RobotState` dataclass
  is fully populated, and they are still subject to the "missing" spoof mode
  (nulled out like any other field) to exercise Layer 1's None-not-zero rule
  across every field, not just position.
- Claimed/true/observed separation and the drift integration point: chose to
  give `DriftInjector` a persistent cumulative per-axis offset (`offset_mm`,
  advanced by `step()`), with `SimulatedArm` re-deriving
  `true_position_mm = claimed_position_mm + offset_mm` both on `move()` (so a
  new commanded target starts from the already-accumulated offset) and on
  `step()` (so pure time-stepping without any `move()` call, as in the
  calibration experiment, still grows the true-vs-claimed gap). The alternative
  (directly mutating true position with no separate offset concept) was
  rejected because it would lose the offset across a `move()` call unless
  reimplemented identically; keeping the offset in the injector is simpler to
  reason about and to test in isolation (`test_injectors.py` tests `DriftInjector`
  with no `SimulatedArm` involved at all).
- Witness noise integration point: `WitnessNoiseInjector.apply(true_position_mm)`
  is a pure function (no stored state, no mutation) that `SimulatedArm` calls
  from `get_observed_position_mm()`. It is applied ONLY there -- never inside
  `move()` or to `_true_position_mm`/`_claimed_position_mm` directly -- so the
  "observed is the only channel witness noise touches" rule can't be violated by
  construction.
- `SpoofInjector` is a single class with a `mode: Literal["replay","stale",
  "missing"]` field, not three separate classes -- a `SimulatedArm` only ever
  wants one spoof slot active at a time (`spoof: SpoofInjector | None`), so three
  separate classes would just move the "which one is active" decision from a
  constructor argument to which-class-was-imported, with no real benefit.
- Spoof application point: `SpoofInjector.apply(genuine_state)` is called from
  `SimulatedArm.read_state()`, operating on the Layer-1 `RobotState` object
  itself (not on the raw position tuples). This is what lets "missing" mode
  reuse Layer 1's `None`/`*_valid=False` rule exactly, via the real dataclass,
  with no new sentinel invented. The genuinely-good state is recorded into a
  small history `deque` (`maxlen=64`) inside the injector itself (not inside
  `SimulatedArm`) so each spoof mode's history bookkeeping is self-contained and
  independently testable (`test_injectors.py` tests `SpoofInjector.apply()`
  directly with hand-built `RobotState`s, no arm needed).
- `SpoofInjector(mode="replay")` returns `history[-replay_lag]` once at least
  `replay_lag` (default 5) genuine readings have been recorded, else the oldest
  available genuine reading (or, on the very first call ever, the current
  genuine reading itself, since there is no history yet to differ from it).
  `replay_lag` is a fixed lookback distance rather than a random one -- keeps
  the behavior simple and deterministic to test, and "an earlier genuinely-good
  reading" doesn't require randomness to satisfy.
- `SpoofInjector(mode="stale")` freezes on the FIRST genuine state it ever sees
  (`_frozen_state`) and returns that exact object on every subsequent call,
  regardless of how many trials pass or what the arm's true/observed state does
  in the meantime -- matches "freezes and keeps returning the last reading"
  taken literally (the last reading *as of when staleness began*, not a
  rolling "N trials ago" window, which "stale" doesn't imply).
- `SpoofInjector(mode="missing")` nulls out ALL three joint tuples (angles,
  current, temp) and all three valid flags on every call, rather than only
  some fields -- the spec's "the affected fields" is deliberately read broadly
  here (full sensor dropout) since this simulation doesn't have a finer-grained
  notion of "which specific field's sensor failed" to make a partial-dropout
  choice meaningful; a real driver failure mode would likely be whole-channel
  anyway (e.g. a camera or CAN bus dropout).
- `TrialRecord.error_mm` definition: holds the TRUE error,
  `distance(true_position_mm, claimed_position_mm)`, exactly as the spec's
  checkpoints require. The "believed" error is NOT a new `TrialRecord` field
  (that dataclass is Layer 1 and was not modified) -- it is derivable from the
  fact that, in a pure drift-only run with no intervening `move()` calls,
  `claimed_position_mm` is bit-identical across every trial, so the
  claimed-vs-claimed distance is trivially and always 0. `observed_position_mm`
  is reported as raw `true + witness noise` regardless of whether a spoof
  injector is simultaneously active on the `read_state()` channel -- i.e. the
  spoof injector's effect is visible via `TrialRecord.flags` (see below) and via
  a separate, direct `read_state()` call/test, not by mutating the numeric
  `observed_position_mm` field itself (which, being a required
  `tuple[float,float,float]`, cannot hold `None` the way `RobotState` can).
- `run_trials` ordering: records trial `i`'s claimed/true/observed/error/flags
  BEFORE calling `arm.step()` for trial `i`. This makes trial 0's true error
  exactly 0 (no drift step has happened yet) and trial `n`'s true error equal
  `rho_mm * n` under the single-axis linear drift model -- i.e. trial index and
  "number of drift steps applied so far" line up exactly, which is what the
  calibration checkpoints below assume.
- `run_trials` calls `arm.read_state()` once per trial (to drive the spoof
  injector's bookkeeping/flag for that trial) and takes the resulting flag
  (`arm.consume_last_flag()`) as `TrialRecord.flags` for that trial (a
  single-element list, or empty if no spoof fired) -- a plain list rather than
  trying to support multiple simultaneous flags per trial, since `SimulatedArm`
  only supports one spoof injector at a time anyway.
- Drift model: SINGLE-AXIS linear drift (`DriftInjector(axis=0)` by default,
  i.e. x-axis only), not a 3-axis-equal model -- chosen because the spec
  explicitly recommends it as simpler, and because it makes the calibration
  checkpoints' arithmetic exact (`error_mm = rho_mm * trial_index`, no
  `sqrt(3)` factor to carry through every calculation and every test).
- `DEFAULT_RHO_MM = 0.238` (mm added per trial, single-axis). Solved to satisfy
  both drift-calibration checkpoints from the spec simultaneously: crossing
  `tolerance_mm=1.0` at trial 5 (`1.0/0.238 = 4.20`, i.e. trial 4's error is
  0.952mm, still under tolerance, and trial 5's is 1.190mm, the first trial
  over tolerance -- "around trial 5") and `error_mm` at trial 40 being
  `0.238*40 = 9.52mm` (within the requested ~9.5mm, "+-0.5mm" is comfortably
  satisfied). Verified numerically (not just asserted) in
  `test_trial_runner.py::test_drift_calibration_checkpoints`, running the real
  `DriftInjector`+`SimulatedArm`+`run_trials` stack at the project's default
  seed (42) -- both checkpoints land cleanly with this single value; no fudging
  of the model or the test tolerances was needed.
- `DEFAULT_SIGMA_MM = 0.3` (mm, per-axis witness noise std dev) -- an
  independent choice from the drift checkpoints, as instructed. Chosen (a) to
  sit within the spec's suggested "realistic camera noise" 0.3-1.0mm range
  (picked the low end deliberately, see (b)), and (b) **[Superseded by
  "Calibration fix: per-sigma CUSUM thresholds" below.]** (reason (b) only: the
  CUSUM's k is now calibrated per sigma, so sigma=0.3 is no longer tied to a
  fixed k; reason (a) and the value 0.3 still stand) because the CUSUM slack
  `k = tolerance_mm/2 = 0.5mm` used by the calibration experiment is only a
  sensible slack relative to the *L2 norm of 3-axis witness noise*, whose
  in-control mean is `~1.5958 * sigma_mm` (the mean of a chi distribution with
  3 degrees of freedom, scaled by sigma) -- not relative to a single-axis
  Gaussian's mean of 0. At `sigma_mm=0.3`, that in-control mean is `~0.479mm`,
  just under `k=0.5mm`, which keeps the no-drift CUSUM's expected increment
  `err - k` slightly negative (a healthy, rare-false-alarm regime) rather than
  runaway-positive. Verified numerically: 20000 simulated no-drift trials at
  `sigma_mm=0.3` gave a measured mean observed error of `0.4793`, matching the
  `1.5958*0.3 = 0.4787` prediction almost exactly.
- CUSUM detector (`blindspot/sim/calibration.py`) is explicitly NOT the future
  MCUSUM sentinel (Layer 7) -- it is a minimal scalar one-sided CUSUM,
  `S_n = max(0, S_{n-1} + (err_n - k))`, alarming when `S_n > h`, used only to
  get a rough, reproducible sense of detection-time tradeoffs for this layer's
  own calibration experiment.
- CUSUM input signal: the detector runs on
  `distance(observed_position_mm, claimed_position_mm)` per trial (computed in
  `calibration.observed_errors`), NOT on `TrialRecord.error_mm` (the TRUE
  error). This is necessary, not just a style choice: under `rho_mm=0` (no
  drift), the true error is exactly 0 by construction in this simulation (true
  position never moves without drift), so a CUSUM fed `error_mm` could never
  produce a false alarm at all, making the whole "calibrate h against a
  false-alarm rate" exercise in section 5 of the task impossible. The
  observed-vs-claimed signal includes witness noise and is what a real
  reality-witness-style detector would actually have available to monitor, so
  it is the only sensible choice of input here.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** `DEFAULT_K = 0.5` (CUSUM slack) -- half of the place-samples contract's
  `tolerance_mm` (1.0mm), per the spec's own suggestion, and (see
  `DEFAULT_SIGMA_MM` above) deliberately kept just above the in-control mean of
  the noise-only observed-error signal at the chosen default sigma.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** `DEFAULT_H = 2.45` (CUSUM alarm threshold) -- found via a grid search over
  candidate `h` values (`1.0` to `10.0`), run against one long (20000-trial)
  no-drift, `sigma_mm=0.3`, `k=0.5` sequence, counting alarms-with-reset at each
  candidate `h`. The search narrowed from a coarse pass (`h=2.0` -> 66 alarms,
  `h=2.5` -> 38 alarms, target is 1/500 = 40 alarms over 20000 trials) to a
  fine pass around that region; `h=2.45` gave 41 alarms (a false-alarm rate of
  `~1/488`), the closest grid point found to the "~1 per 500 trials" target.
  This is an estimate from one 20000-trial run, not an exact analytical
  solution -- "close to 1/500" is what the spec asks for, not an exact match.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** Known limitation, reported plainly rather than hidden: `DEFAULT_H` is
  calibrated at exactly one `sigma_mm` (0.3mm). The calibration sweep
  (`default_sweep_grid`, 5 sigmas x 6 rhos = 30 points) uses a single global
  `h` across ALL sigma values, including `sigma_mm` values well above the
  calibration point (0.5, 0.75, 1.0mm). At those larger sigmas, the no-drift
  (`rho_mm=0`) rows "detect" quickly (e.g. `sigma_mm=1.0, rho_mm=0` detected in
  2 trials) -- these are false alarms, not real drift detections, because `h`
  was never re-tuned per sigma. This is also almost certainly why the fitted
  power law below comes out essentially flat in `(sigma/rho)` rather than
  matching the spec's rough expected shape -- see the fit entry below.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** `default_sweep_grid()`: 5 sigma values (`0.1, 0.3, 0.5, 0.75, 1.0` mm) x 6 rho
  values (`0.0, 0.05, 0.1, 0.2, 0.5, 1.0` mm/trial) = 30 conditions, satisfying
  the spec's "at least 29, spanning small/large sigma and small/large rho"
  requirement. `rho_mm=0.0` is included deliberately in the sweep itself (not
  just in the separate false-alarm-rate search) so the resulting CSV directly
  shows the no-drift baseline for every sigma, for anyone reading the CSV later.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** `DEFAULT_TRIAL_CAP = 2000` -- large enough that every tested condition except
  the smallest-sigma/no-drift one (`sigma_mm=0.1, rho_mm=0.0`, which never
  alarms -- no false-alarm floor at that low a sigma) detects well within the
  cap, small enough that the full 30-condition sweep finishes in ~1.5-2 seconds
  end to end (measured via `scripts/run_calibration.py`).
- "Never detected" representation in the CSV: `trials_to_detection` is set to
  the `trial_cap` value itself, with a separate boolean `detected` column set
  to `False`, disambiguating a genuine last-trial detection (`detected=True`,
  `trials_to_detection=cap`) from a cap-out (`detected=False`,
  `trials_to_detection=cap`) -- chosen over a sentinel like `-1` so the column
  stays numerically meaningful (e.g. "at least this many trials, and more")
  even when `detected` is `False`.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** `fit_power_law` fits `H = a * (sigma_mm / rho_mm)^b` via
  `numpy.polyfit(log(sigma/rho), log(trials_to_detection), 1)`, using only rows
  where `detected` is `True` and `rho_mm > 0` (a zero-drift row has no
  sigma/rho ratio, and an undetected row's "detection time" is a cap artifact,
  not real data), exactly as the spec specifies.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** Real run result (full 30-condition sweep, default seed 42, via
  `python scripts/run_calibration.py`): 29/30 conditions detected within the
  2000-trial cap (only `sigma_mm=0.1, rho_mm=0.0` never alarmed -- the lowest
  noise floor, as expected). Fitted `a=3.9111`, `b=0.0074`. `a` happens to land
  close to the spec's rough expected `a~=3.8`, but `b` is far below the
  spec's rough expected `b~=0.59` -- reported plainly, as instructed, rather
  than forced toward the reference numbers. The most likely cause (see the
  known-limitation entry above) is that a single globally-fixed `h`, tuned at
  one sigma, means several of the sweep's higher-sigma rows are dominated by
  false alarms rather than a clean drift-vs-noise detection-time relationship,
  which flattens out the fitted dependence on `sigma_mm`. A proper fix (sigma-
  dependent `h`, or a true MCUSUM with a variance-normalized statistic) is out
  of scope for this placeholder detector and belongs to the real Layer 7
  sentinel.
  **Regenerated after the post-review witness-noise-double-draw fix below**
  (same seed 42, same grid/cap/`h`): still 29/30 detected, fitted
  `a=3.9596`, `b=0.0512` -- the numbers moved slightly (expected: halving the
  RNG draws per trial changes exactly which noise values the CUSUM sees) but
  the shape and conclusion are unchanged: `b` is still essentially flat, for
  the same single-global-`h` reason documented above, not a new bug. Current
  `calibration_results.csv` reflects this regenerated run, not the original
  one.
- Tests do not depend on running `scripts/run_calibration.py`'s full sweep;
  `test_calibration.py` exercises `calibration.py`'s functions directly with a
  tiny 4-condition grid and a 100-trial cap (runs in well under a second), per
  the spec's explicit instruction.

## Post-Layer-2-review fixes

- **Medium fix: witness noise was drawn TWICE per trial.** `SimulatedArm.read_state()`
  called `get_observed_position_mm()` to build the genuine `RobotState`, and
  `trial_runner.run_trials()` independently called `arm.get_observed_position_mm()`
  again a few lines later to populate `TrialRecord.observed_position_mm` --
  each call draws a fresh `WitnessNoiseInjector` sample from the shared RNG, so
  these were two different noisy readings of the same trial, not one (see
  REVIEW_layer2.md). Fixed by caching the result of `get_observed_position_mm()`
  on the arm (`_cached_observed_position_mm`) and adding
  `get_last_observed_position_mm()`, which returns that cached value instead of
  drawing again. `run_trials()` now calls `get_last_observed_position_mm()`
  instead of `get_observed_position_mm()` to build `TrialRecord`, so
  `read_state()`'s reading and the logged `observed_position_mm` for a given
  trial are now guaranteed to be the exact same draw. `get_observed_position_mm()`
  itself is unchanged -- it still draws fresh noise on every call, which is
  relied on by existing tests (`test_observed_position_reflects_witness_noise`,
  `test_witness_noise_never_applied_to_claimed`) that call it directly, in a
  loop, expecting independent draws. This also halves RNG consumption per
  trial whenever witness noise is enabled, which changes the exact numbers in
  `calibration_results.csv` on regeneration (expected and fine -- the sweep's
  self-consistency, which never cross-referenced `read_state()`'s copy, was
  never affected by the bug in the first place). Added a regression test,
  `test_read_state_observed_matches_trial_record_for_same_trial` in
  `tests/test_trial_runner.py`, which spies on every `read_state()` call made
  during a real `run_trials()` run and asserts each one matches the
  corresponding `TrialRecord.observed_position_mm` -- verified to fail before
  this fix and pass after.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** **Low fix: `scripts/run_calibration.py` now prints the false-alarm-dominance
  caveat inline**, not just in DECISIONS.md -- it names the single sigma_mm
  the global CUSUM `h` was actually calibrated at (via the new
  `calibration.DEFAULT_SIGMA_MM_FOR_H` constant) and lists which sweep sigmas
  reuse that same untuned `h`, right under the fitted power-law line.
- **[Superseded by "Calibration fix: per-sigma CUSUM thresholds" below.]** **Low finding left as a known limitation, not fixed**: re-tuning the global
  CUSUM `h` per sigma (rather than reusing one value calibrated only at
  `sigma_mm=0.3`) is more involved -- it would mean either a separate grid
  search per sweep sigma or switching to a variance-normalized statistic, both
  of which are real design changes to the placeholder detector rather than a
  one-line fix. The review already treats this as an accepted design nit for
  this layer's minimal CUSUM (not a bug), explicitly deferring the real fix to
  the future Layer 7 MCUSUM sentinel -- left alone here, consistent with the
  existing "Known limitation, reported plainly rather than hidden" entry
  above.

## Calibration fix: per-sigma CUSUM thresholds

Requested after Layer 2: no global threshold; calibrate `k` and `h` separately
for every sigma on no-drift runs at that sigma, targeting ~1 false alarm / 500
trials; re-run and refit; report a, b, R^2 and the false-alarm count honestly.

- Removed `DEFAULT_K`, `DEFAULT_H`, `DEFAULT_SIGMA_MM_FOR_H`. `k` and `h` are now
  required arguments of `cusum_first_alarm`/`cusum_alarm_count`, so no caller can
  fall back to a global value by accident.
- `k` per sigma = `mu0 + 0.5 * sd0`, where `mu0`/`sd0` are the sample mean/sd of
  the observed-error signal on that sigma's no-drift calibration run. This is the
  textbook CUSUM reference value for a one-standard-deviation mean shift. The old
  `k = tolerance_mm / 2` only made sense at one sigma: at sigma=1.0 the in-control
  mean (~1.6 mm) is far above 0.5 mm, so the CUSUM grew without bound.
- `h` per sigma: bisection (60 steps) for the smallest `h` giving at most
  `round(n * 1/500)` alarms (reset after each alarm) on that same calibration run.
  50 000 calibration trials per sigma, so ~100 alarms are expected.
- Every threshold is then checked on a separate held-out no-drift run of the same
  length, because the in-sample rate hits the target by construction. Results go
  to `calibration_thresholds.csv`. Seed 42 run:

  | sigma | k_mm | h_mm | in-sample | held-out |
  |---|---|---|---|---|
  | 0.1 | 0.1936 | 0.3281 | 100 (1/500) | 108 (1/463) |
  | 0.3 | 0.5797 | 0.9695 | 100 (1/500) | 105 (1/476) |
  | 0.5 | 0.9659 | 1.7081 | 100 (1/500) | 79 (1/633) |
  | 0.75 | 1.4573 | 2.5438 | 100 (1/500) | 91 (1/549) |
  | 1.0 | 1.9368 | 3.2781 | 100 (1/500) | 102 (1/490) |

  All held-out counts are within about 2 Poisson standard deviations (sd ~10) of 100.
- False-alarm attribution: each condition runs twice from one derived seed, once
  with drift and once without (a "twin"). `DriftInjector` draws no randomness, so
  both runs see bit-identical witness noise (tested). An alarm counts as a false
  alarm if the twin alarms at or before the same trial; on rho=0 rows every alarm
  is a false alarm. Limitation: this catches alarms that would have happened
  anyway, not a noise excursion that a small drift merely tips over `h` (e.g.
  sigma=1.0, rho=0.02 alarms at trial 15 while its twin first alarms at 316).
  Those count as true detections.
- Per-condition streams come from `child_rng`, which draws a seed from the shared
  generator and builds a `Config(seed=...)` generator. Everything stays
  determined by the one global seed, and conditions don't share noise.
- Bug fixed along the way: `trials_to_detection` returned the 0-based alarm
  index, so an alarm on the first trial reported H=0 and `fit_power_law`
  silently dropped it (log 0). It now returns trials consumed (index + 1).
- Grid widened to 5 sigmas (0.1, 0.3, 0.5, 0.75, 1.0) x 7 rhos (0, 0.02, 0.05,
  0.1, 0.2, 0.5, 1.0) = 35 conditions: 30 with drift (the fit needs >=29 that
  actually have an H) plus one rho=0 control per sigma. sigma/rho spans 0.1 to 50.
  Cap stays at 2000 trials; the full script takes roughly 12-30 s depending on the machine.
- Sweep result (seed 42): of the 30 drift rows, 28 are true detections, 2 are
  false alarms (sigma=0.3/rho=0.05 and sigma=0.5/rho=0.05), and 0 never alarmed.
  All 5 rho=0 controls ended in a false alarm within 2000 trials, which is
  expected at 1/500 (P(no alarm in 2000 trials) is about e^-4). Total: 7/35 rows
  ended in a false alarm.
- Fit, true detections only (n=28): **a = 5.4029, b = 0.4790, R^2 = 0.8815**.
  Including the 2 drift false alarms (n=30): a = 5.4399, b = 0.4843, R^2 = 0.8843.
  These seed-42 numbers are the headline result. Seed 42 was not chosen for its
  result: it is the project-wide default seed (`DEFAULT_SEED`), fixed in Layer 1
  before any calibration existed.
- Seed spread (`python scripts/run_calibration.py --seed-spread 20`): the same
  pipeline (same grid, cap, calibration size, draw order; held-out check skipped
  but its streams still drawn, so the seed-42 row reproduces the headline exactly)
  rerun at the fixed sequence of seeds 42..61. Per-seed rows are in
  `calibration_seed_spread.csv`. Over the 20 seeds, true detections only:
  - a: min 5.032, median 5.352, mean 5.307, max 5.624
  - b: min 0.471, median 0.570, mean 0.561, max 0.600
  - R^2: 0.882 to 0.963 (median 0.946); n = 28 to 30 fitted points
  - drift false alarms per seed: 0 to 2 (median 1); no drift row ever went undetected.
  Seed 42 is at the low end: it has the lowest R^2 and the second-lowest b. Only
  seed 59 (b = 0.471) is lower. The other 18 seeds give b between 0.538 and 0.600.
- Compared with the spec's rough a~3.8, b~0.59: b is now clearly non-flat (it was
  0.05 under the global threshold). The seed-42 b = 0.479 is below 0.59, but
  across seeds the median b is 0.570 (mean 0.561) and seed 42 is a low draw. b is
  close to but somewhat below 0.59: 17 of 20 seeds give b < 0.59, and 0.59 is about
  3.9 standard errors above the cross-seed mean. a is consistently higher
  than 3.8 at every seed (5.0 to 5.6). Nothing was tuned toward the reference
  values. `K_SD_MULTIPLIER`, the target rate, the grid, the cap, the calibration
  trial count and the seed were fixed before the run and not changed afterwards.
- Why R^2 is not higher: each condition is a single run, so H carries
  run-to-run noise (rows with the same sigma/rho at different scales, e.g.
  ratio 5.0 -> H = 10, 16, 8, should agree in distribution because the
  standardized detector is scale-invariant, yet scatter by ~2x). H is also an
  integer, so H = 2..5 at low ratios is coarse. Averaging several replicates per
  condition would tighten the fit; not done here, to keep the sweep as specified.
- `fit_power_law` now returns `PowerLawFit(a, b, r_squared, n_points)`. R^2 is
  computed on the log-log regression, and false-alarm rows are excluded unless
  `include_false_alarms=True`.
- CSV columns: `sigma_mm, rho_mm, k_mm, h_mm, trials_to_detection, detected,
  false_alarm, twin_alarm_trial` (blank when the twin never alarmed).
- New test `test_false_alarm_rate_holds_at_two_different_sigmas`: calibrates at
  sigma=0.1 and sigma=1.0 (20 000 trials each) and checks the rate on independent
  held-out data lies in [1/1000, 1/250] at both. It also checks that k and h scale
  with sigma, and that the old global k=0.5/h=2.45 gives more than 1/50 at sigma=1.0.
  (Bounds since revised to [13, 67] alarms; see post-review fixes below.)
- Known trap, left as is: `write_csv` stores booleans as `True`/`False` text, so
  if the CSV is read back with `csv.DictReader`, `"False"` is a truthy string and
  `fit_power_law`/`row.get("false_alarm")` would treat it as true. No caller reads
  the CSV back today (every fit uses in-memory rows). A future reader must convert
  the columns first.

### Post-review fixes (calibration change)

From `REVIEW_calibration.md`:

- M1: the result was a single-seed claim. Added `run_pipeline(seed, ...)` to
  `calibration.py` (calibrate, optional held-out check, sweep) and used it for
  both the headline run and a new `--seed-spread N` flag in
  `scripts/run_calibration.py`. The flag reruns seeds 42..42+N-1, prints per-seed
  a, b, R^2, n and drift false alarms plus min/median/mean/max, and writes
  `calibration_seed_spread.csv`. It never writes the two headline CSVs, which are
  byte-identical to before (sha256 checked). The 20-seed results are above. The
  old "lower than 0.59" sentence was replaced. New test
  `test_run_pipeline_sweep_is_independent_of_holdout_check`.
- L1: the two-sigma test now checks the held-out alarm count in [13, 67] of
  20 000 trials (40 +/- 3 * 9.1). The sd of 9.1 counts both Poisson noise and the
  error in estimating h, not Poisson noise alone. The old-global-threshold
  assertion is kept.
- L2: `test_trials_to_detection_counts_trials_not_indices` uses k=0, h=0, so the
  first trial alarms, and it asserts exactly 1. The old 0-based code gave 0.
- L3: `test_cusum_alarm_count_resets_after_each_alarm` asserts exact counts
  (k=0, h=5: three 3.0s give 1 alarm, four give 2). Without the reset these would
  be 2 and 3.
- L4: the `DEFAULT_SIGMA_MM` reasoning that depended on k=0.5 is marked
  superseded, and the `injectors.py` comment no longer relies on it. The value 0.3
  is unchanged.
- L5: `calibrate_threshold` raises `ValueError` when `n_trials * target_rate < 1`
  instead of silently calibrating to 1 alarm. Tested. The sigma check still runs
  first.
- L6: left as is; documented above.

## Layer 3: driver interface

Source of truth for the SDK: the installed source of `piper_sdk` 0.6.2
(`C_PiperInterface_V2`) with `python-can` 4.7.0. No arm was connected. Tests use a
fake SDK, plus the real SDK code on python-can's in-process `virtual` bus.

### Decisions

- Lifecycle methods (`connect`, `enable`, `disable`, `rest`, `stop`, `disconnect`) sit on a
  new `DriverBackend(Robot)`, not on `Robot` -- higher layers need only the original three
  methods, and existing `Robot` subclasses keep working.
- Lifecycle failures raise a `DriverError`. `move`/`gripper`/`rest`/`stop` return a
  `Decision`, with HALT reasons starting "refused: " (nothing sent) or "failed: " (trouble
  while sending or waiting) -- the caller must be able to tell these apart.
- Speed over the cap is refused, not clamped -- a request is never silently changed. The
  effective cap is the lower of the driver cap (default 30%) and the contract's.
- Speeds are floored to a whole percent and anything under 1% is refused -- the protocol
  carries an integer, and rounding up could exceed the request.
- No contract loaded means every move and gripper command is refused -- no limits known
  means nothing is allowed.
- `allowed_targets`, trial count and command source are not checked here -- they belong to
  the Layer 6 firewall.
- `RobotState` gained optional `tool_xyz_mm`/`tool_xyz_valid` at the end, defaulting to
  missing -- the witness needs a claimed tool position, and older code is unaffected.
- `SimBackend.read_state` reports the claimed position (then spoofing), not
  `SimulatedArm.read_state`'s camera-like observed one -- otherwise the simulated driver
  would see its own drift, which a real one cannot.
- `SimBackend` reports joint angles, currents and temperatures as `None` -- the simulation
  models none of them, and Layer 2's xyz-in-angle-slots and 0.0 A placeholders would pass
  as real readings through this interface. Layer 2 itself is unchanged.
- `SimBackend` timestamps are the simulated step count (new `SimulatedArm.sim_time`) -- runs
  stay reproducible.
- Switching the drift injector off keeps the offset already accumulated -- a real
  misaligned arm would not snap back.
- `PiperBackend` moves with MOVE L, not MOVE P -- the workspace is a convex box, so a
  straight line between two inside points stays inside.
- A move that starts outside the workspace (beyond the contract's `tolerance_mm`) is accepted
  only at 10% speed or less, and the reason says the path is not checked -- the arm could
  never enter otherwise, for example after `rest()`. Both backends apply this.
- The contract workspace applies to the tool tip. `tool_length_mm` has no default, and
  without it moves are refused and the tool position is `None` -- a guessed length could put
  the tool through the table.
- The J6 target must be inside the workspace's x and y ranges and above its floor; only the
  top may be exceeded, since a downward tool puts J6 above the tip -- otherwise an allowed tip
  target could send J6 into the arm's own base. It uses contract numbers only, not an invented
  keep-out radius. Cost: some reachable targets are refused when the tool is tilted or
  horizontal, and the driver cannot reorient the tool.
- `move`, `gripper` and `rest` run one at a time, and a second one is refused, not queued --
  commands from two threads could otherwise pair one's speed with the other's target.
- The measured orientation is held during moves -- the contract does not define one.
- Readings count as missing unless the SDK timestamp is non-zero and recent and `Hz` is
  above 0 -- the SDK returns 0 for anything it has not received, and hides a dead joint
  pair behind a live one. Joint angles are therefore all-or-nothing.
- A raw current of 0 is kept as 0.0 with `current_valid=False`; missing feedback is
  `None` -- "sent zero" and "sent nothing" are different facts. One silent motor makes the
  currents and temperatures of all six `None`, because the SDK's `Hz` is 0 if any is absent.
- The status of every CAN frame is recorded by wrapping the SDK bus's `SendCanMessage` --
  SDK commands return nothing and only log failures.
- A target that was not sent in full after its mode frame, including not at all, latches the
  driver and sends the emergency stop, even though the arm may sink -- a slow descent is
  preferred to motion towards an unknown mix of old and new coordinates, or an old target in
  a new mode. Ctrl+C while the target is being sent does the same.
- Any motor fault bit (voltage, temperature, over-current, collision, stall, driver error)
  refuses `move`, `gripper` and `rest`; `enable`, `stop` and `disable` still work -- the SDK
  does not say that such a fault also shows in the arm status.
- An unsent stop frame is retried up to 5 times over about 0.1 s, then reported as failed --
  a momentarily full transmit queue must not lose a stop.
- `stop()`, `disable()` and `disconnect()` win over a running `enable()`, `move()` or `rest()`:
  nothing that powers or moves the arm is sent after them -- safety commands must not race.
- Only one connected `PiperBackend` per CAN name in a process -- the SDK shares one object per
  name, so two would corrupt each other's send status and close each other's port.
- Power changes are confirmed only by feedback at least 0.25 s newer than a command that went
  out -- older feedback may describe the state before it.
- Timeouts use a monotonic clock, frame ages the wall clock -- a clock correction must not
  stretch a timeout.
- `connect()` skips the SDK's start-up queries (`piper_init=False`) and waits for new joint
  feedback -- connecting then sends nothing, and the SDK does not report a failed open.
- `stop()` latches until reconnect and re-enable. The SDK's resume/reset code is never
  sent -- it documents that the arm loses power and falls.
- `rest()` never cuts power, and `disable()` never moves first -- the operator decides when
  the arm may drop.
- `make_robot("piper")` checks that the CAN interface exists without opening it -- fails
  fast while keeping `connect()` the only thing that opens CAN. SocketCAN (Linux) only.
- `piper_sdk` is an optional extra, pinned to 0.6.2 -- the simulation should not need it, and
  the driver depends on SDK internals. The extra adds `typing_extensions` (imported by the
  SDK but not declared) and `python-can<5` (the SDK passes `bustype`, which python-can has
  deprecated).

### Note for Layer 8

Both backends refuse out-of-workspace and over-speed moves. So "without BlindSpot, the
attack executes" (Act 1) cannot be shown through `SimBackend` as is. Layer 8 will have to
drive `SimulatedArm` directly for that case, or load a permissive contract, and say so.
After `rest()`, moves are limited to 10% speed if the tool tip rests outside the workspace.
Whether it does depends on the contract and tool length: with a 145 mm tool, the SDK's zero
pose puts the tip at about (201, 0, 226) mm, inside the sample workspace. The tool is then
nearly horizontal, so the J6 limits also refuse tip targets with x below about 295 mm.

### UNVERIFIED on hardware

Each tag also appears at the relevant place in `blindspot/drivers/piper_backend.py`.

- UNVERIFIED[P1]: `piper_sdk` 0.6.2 supports the PiPER X. Its source only names "Piper".
- UNVERIFIED[P2]: the contract's workspace frame is the arm's base frame.
- UNVERIFIED[P3]: the tool geometry. The SDK's `piper_read_tcp_pose.py` calls its poses "J6
  Pos" and adds the tool along J6's +Z axis (145 mm in the demo) with R = Rz*Ry*Rx. The driver
  does the same. The convention and the real tool length must be checked on the arm.
- UNVERIFIED[P4]: MOVE L follows a straight line, and its behaviour near singularities.
- UNVERIFIED[P5]: sending the mode and target once is enough. SDK demos resend in a loop.
- UNVERIFIED[P6]: feedback rates. A stream under about 10 Hz would flicker to `None`, and
  moves would be refused.
- UNVERIFIED[P7]: which joints lack current sensing. The SDK docs say only "1.5KG" motors.
- UNVERIFIED[P8]: gripper travel (50 mm) and effort (1.0 N·m), taken from the SDK demo.
- UNVERIFIED[P9]: all joints at 0 is a pose the arm can rest in without power.
- UNVERIFIED[P10]: whether, and how fast, the arm drops when motor power is cut.
- UNVERIFIED[P11]: CAN frame timestamps are epoch seconds. If not, every reading is missing.
- UNVERIFIED[P12]: how long enabling takes, and whether the arm moves as motors engage.
- UNVERIFIED[P13]: what the PiPER X does on the emergency-stop command. The SDK's demo README
  says the arm is allowed "to descend slowly", so it must not be treated as a hold.
- UNVERIFIED[P14]: the arm accepts a rest move while reporting no-solution, singularity or
  target-over-limit.
- UNVERIFIED[P15]: the joint-space path of `rest()` is clear of the table, fixtures and the
  arm itself. Nothing checks it.
- UNVERIFIED[P16]: whether `disable()` also releases the gripper. Only motors 1-6 are checked.
- UNVERIFIED[P17]: a mode frame alone moves nothing. The arm is assumed to hold still between
  the mode and the target, and when a stop, disable or disconnect drops the target, instead of
  resuming an older target in the new mode.
- UNVERIFIED[P18]: the rest of the arm stays clear of the table, fixtures and itself during a
  move. Only the tool tip and the J6 point are checked.
- UNVERIFIED[P19]: what the per-motor fault bits mean on the PiPER X, and that none is set in
  normal use. If one is, every move is refused.
- UNVERIFIED[P20]: the arm obeys the speed percentage in MOVE L, and what a given percentage
  is in mm/s. The SDK documents the field, but the speed cap depends on it.

### Post-review fixes (Layer 3, round 1)

From `REVIEW_layer3.md`, which has the full table:

- H1: workspace checks and `tool_xyz_mm` used the J6 point. They now use the tool tip.
- M1: the SDK's own description of the emergency stop is quoted, and `stop()` warns.
- M2, L3: enable and motion frames can no longer follow a concurrent stop or disable.
- M3: a second connection on the same CAN name is refused.
- M4: moves starting outside the workspace are limited to 10% speed and flagged.
- M5: tests added for the six unprotected behaviours; each mutation now fails a test.
- L1, L2, L4-L9: fixed.

### Post-review fixes (Layer 3, round 2)

- R2-M1: the J6 target is limited sideways as well as at the floor. New tag P18.
- R2-M2: one motion command at a time; others are refused while it runs.
- R2-M3: a mode frame without its target latches and stops, like a partial target. New tag P17.
- R2-L1: tests added for the five unprotected checks; each mutation now fails a test.
- R2-L2: `disconnect()` during `connect()` is honoured.
- R2-L3: `read_state` waits for motor feedback first, then reads positions and timestamps.
  Positions can still be up to `max_age_s` (0.5 s) old.
- R2-L4: the stop frame is retried.
- R2-L5: the Layer 8 note above is corrected.

### Post-review fixes (Layer 3, round 3)

- R3-M1: any motor fault bit refuses motion, naming the joint and fault. New tag P19.
- R3-L1: Ctrl+C while a target is being sent latches and stops, then re-raises.
- R3-L2: tests added for the two unprotected guards; each mutation now fails a test.

## Layer 4: black-box log

- Canonical form is sorted keys, no whitespace, UTF-8, NaN and infinity refused. Each line must
  match its canonical form byte for byte, so spacing edits and repeated keys are caught too.
- Floats use Python's shortest exact form, so the same value always gives the same bytes. `None` is
  stored as `null` and never becomes a number.
- Payloads must be dicts with string keys, 64-bit integers and at most 32 levels, because anything
  else could be changed or refused when read back. The whole entry is checked before any write.
- `to_payload` converts `Command`, `Decision` and `RobotState`; `append` does not do it by itself, so
  an unexpected object is an error rather than a guess.
- The reported index is the position in the file, from 0. An entry edited and given a fresh hash is
  consistent with itself, so the break shows at the entry after it (or at the head, if it is last).
- **Truncation anchor:** removing whole entries from the end leaves a valid, shorter chain, so the
  log alone cannot show it. `<path>.head` holds the entry count and last hash. If it is missing,
  `verify` still passes intact entries but says the end is not anchored, and resuming is refused
  (unless the log was emptied too: that looks like a new log and opens without a note).
- **Limit: the hash has no key.** Someone who can change both the log and its head can make any
  consistent change that verifies, from cutting the last entries to a whole new history, and deleting all the files leaves no trace. Keeping a copy of the head
  elsewhere and passing it as `expected_head` (CLI: `--expected-head COUNT:HASH`) catches this.
  `python -m blindspot.log head <path>` prints that value, and refuses for a broken log.
- Changed from the plan: the head is overwritten in place, not swapped by renaming, because renaming
  fails on Windows while a reader has the file open.
- Changed from the plan: the head is forced to disk on open, on close and every 100 entries
  (`HEAD_SYNC_EVERY`), not on every append. The spec asks for fsync of the log, and syncing both
  files every time doubled the cost. After a power cut the head can lag by up to 100 entries.
- **Limit: entries past the head are not anchored.** If the log runs past its head, entries there may
  have been cut off, or forged and added by someone who can write only the log file (the hash has no
  key, so anyone can compute a valid next entry). A crash leaves the same state, so `verify` keeps
  `ok=True` but gives `anchored=False` and the number of entries affected, and the CLI warns. A
  check made while a writer is appending can briefly show this too.
- **Limit: a log cut back to exactly its old head looks complete.** `anchored=False` needs at least one
  entry past the head to be left. After a power cut, someone could remove all of them (up to 100; one
  per program crash in a row) and `verify` would say intact and anchored. Only `expected_head` shows it.
- An empty log with a 0-byte head passes with `anchored=False` and can be opened, because a crash while
  creating a log leaves exactly that. Emptying both files looks the same; `expected_head` catches it. A
  0-byte head next to a log with entries is still `bad_head`.
- Reopening such a log is allowed, for crash recovery, but first appends a `note` entry with the
  first unanchored index and the count. It is written before the head catches up, so the gap stays on
  record.
- The head is one 86-byte overwrite inside a single disk sector, so a power cut should leave the old
  or the new version, not a mix. This is an assumption about the disk and was not tested. A power cut
  during the very first open could also leave a zero-filled head beside an empty log: that path then
  stays unusable until its files are removed, but nothing had been recorded in it. If a head is
  damaged anyway, the log reports `bad_head` and cannot be resumed; its entries can still be read.
- **Crashes:** a failed write is cut back to the previous size. If that also fails, or a crash leaves
  a partial last line, verification fails and the log cannot be resumed. There is no repair option,
  because a broken log is evidence; keep it and start a new file.
- One writer per log, held by an OS lock on `<path>.lock` that is released if the process dies. The
  file size is checked before each append. An outside edit that keeps the size is found only by
  `verify`.
- `verify` reads the whole file into memory; fine for the sizes expected here.
- **Append time, measured with `scripts/measure_log_overhead.py`** (419-byte entries, one fsync each):

  | Disk | Appends | Median | p95 | p99 | Max | Over 5 ms |
  |---|---|---|---|---|---|---|
  | C: (NVMe SSD), run 1 | 2000 | 1.43 ms | 2.81 ms | 3.41 ms | 5.31 ms | 0.05% |
  | C: (NVMe SSD), run 2 | 2000 | 1.44 ms | 2.84 ms | 3.44 ms | 7.46 ms | 0.10% |
  | C: (NVMe SSD), run 3 | 2000 | 1.35 ms | 2.76 ms | 3.44 ms | 8.56 ms | 0.10% |
  | D: (hard disk, holds this repo) | 1000 | 22.84 ms | 34.05 ms | 77.28 ms | 127.47 ms | 100% |

  Measured after the round 2 fixes, so they include the head sync every 100 entries. The SSD runs
  before those fixes were slower (medians 1.59 to 1.98 ms, 0.65% to 1.85% over 5 ms). The fixes only
  add work, so that difference is variation between runs, not an improvement.

  The independent verifier's two SSD runs had medians of 1.07 and 1.08 ms, with 0.10% and 5.35% of
  appends over 5 ms (cause of the second not known), and 22.83 ms on the hard disk.

  The 5 ms target is met on the SSD for the typical append, though not for every one. It is **missed
  on the hard disk**, where each fsync waits for the disk to turn. Logs should be written to an SSD.
  The first version, which synced both files, had a median of 56 ms on the hard disk (one run).

### Post-review fixes (Layer 4, round 1)

- R4-M1: the log and then the head are forced to disk when a log is opened, so a power cut
  after opening should not leave an empty head (one during opening still can). On Linux and macOS the folder is synced too; that code,
  like the `fcntl` lock, has not been run, because this machine is Windows.
- R4-M2: `anchored` is True only if a head covers the last entry; resuming past the head leaves a note.
- R4-L1: null bytes in a path, an invalid expected head, an unreadable head file, a huge clock value
  and a failed sync on close now give a result or a `LogError`.
- R4-L2: new `head` command; `--expected-head` also accepts the text stored in the `.head` file.
- R4-L3: a test for each of the five behaviours that could be removed unnoticed.
- The append path did the same disk work after this round, so times were not measured again until
  round 2.

### Post-review fixes (Layer 4, round 2)

- R2-M1 (Layer 4): two empty files count as an interrupted creation, not a broken log. A new log's head
  is now filled before the first disk sync, which shortens the time it is empty.
- R2-M2 (Layer 4): the head is synced every 100 entries, and the remaining limit is stated above.
- R2-L1 (Layer 4): the head is updated before the size, so Ctrl+C in between makes the next append be
  refused instead of reusing an index.
- R2-L2 (Layer 4): an exception from the clock becomes a `LogPayloadError`.

### Post-review fixes (Layer 4, round 3)

- R3-L1 and R3-L2 (Layer 4): wording only. The limits above now also cover small consistent changes
  to both files, several crashes in a row, an emptied log with a deleted head, and a zero-filled
  head after a power cut during creation.

## Layer 5: Agent interface (MCP)

- **SDK:** `mcp` 2.4.1 (`mcp>=2.4,<3`, optional extra `agent`). In 2.x `FastMCP` was renamed `MCPServer`.
- **Low-level `Server`, not `MCPServer`:** `MCPServer` converts argument types and rejects bad arguments
  before our code runs, so those calls would never be logged.
- **`Gateway` has no MCP code:** the safety path can be tested and reused without the SDK.
- **The operator fixes the source of a connection.** A call may lower its own trust through
  `_meta["blindspot/source"]`; trying to raise it is blocked, because an injected agent would try that.
- **Two log entries per call**, `command` before acting and then `block`, `hold` or `decision`, linked by
  `call_id`. Ids start with the position in the log of the session's first entry, so they stay unique when a
  log is continued and need no randomness. A gap in the numbers shows a call that could not be recorded.
- **Opening a gateway writes a `note`** with the contract, the backend class, the names of the checks and the
  session id, and each connection adds a `note` with its source, so the log shows which limits applied. If
  the note cannot be written, the gateway does not open.
- **One open gateway per robot and per log.** A second one is refused until the first is closed, because two
  would have separate locks and could repeat ids. This is enforced within one process only.
- **Log failures:** if the first entry fails, the robot is not touched. If the second fails, the agent is
  told so and the gateway refuses every later call until the operator restarts it.
- **Fail closed:** a check that raises or returns anything but a `Verdict` blocks the call. A check whose
  `observe` raises closes the gateway, because its picture of the robot can no longer be trusted.
- **Checks may observe results** (`observe`), so Layer 7 can compare them with the camera without changing
  the gateway. They see every recorded call, including malformed, forged and blocked ones, so Layer 6 can
  react to those too. Each gets its own copy of the result. The pipeline is empty in this layer.
- **A check or driver must not call the gateway.** Waiting for the lock would hang, so the nested call is
  refused and logged at once. The outer call is blocked if it was still being checked; otherwise the gateway
  closes.
- **Strict arguments:** unknown names, booleans, numeric text, NaN and infinity are refused, not converted.
- **Arguments the log cannot hold, or longer than 2000 characters,** are stored as cut text plus a SHA-256
  of the uncut text, so a call cannot avoid the log by being odd. `text_is_complete` is false if part of
  them (such as very deep nesting) could not be turned into text; the hash then does not cover that part.
- **One call at a time, in order of arrival**, because running gripper and move commands in another order can
  drop a sample. Calls on one connection keep the order they were sent in, including calls the SDK rejects.
  Across connections, the order is by arrival at the gateway.
- **At most 64 calls run or wait per connection.** Any more get "busy", which is logged. 64 is a guess at
  more than any real agent sends at once. Busy refusals are logged as they happen, not in line.
- **A cancelled call** that has not reached the robot does nothing; one that has runs to its end. Both are
  logged.
- **A null source tag is blocked** like any other unknown source; only a missing tag means "no claim". A host
  that sends null by mistake would otherwise lose the untrusted mark unnoticed.
- **An interruption (such as Ctrl+C) closes the gateway** and never adds a second outcome to a call. The entry
  says "nothing was done" only if the robot had not been used.
- **`Gateway.close()` lets only the running call finish.** Calls already waiting are refused and logged before it
  returns, because an operator who closes the gateway does not expect more moves.
- **A signal ends the command-line server at once** (Ctrl+C, Ctrl+Break, SIGTERM): the running call finishes,
  waiting calls are logged as cancelled, the log is closed, and the process exits with code 130. It uses
  `os._exit`, because the SDK's thread that reads standard input cannot be interrupted while the pipe is open.
  Answers not yet sent may be lost. Tested on Windows with Ctrl+Break, and with SIGINT raised inside the
  process; a Ctrl+C typed in a console and SIGTERM (Linux, macOS) have not been tested.
- **A hold is not executed and not queued:** the agent must call again after a human confirms. *Layer 8 did not
  change this: only a host program can confirm, through `IntentFirewall.confirm`.*
- **"sent" is not "arrived":** the driver only confirms that it accepted the command. Exception text from
  the robot or a check goes to the log, not to the agent.
- **No connect, enable, stop or disconnect tools:** power is the operator's decision. The command line
  offers only the simulator.
- **`get_task` leaves out `on_block` and `on_alarm`,** so it does not tell an attacker how we react.
- **A move by coordinates has the target label `(xyz)`,** because it names no contract target. The Layer 6
  firewall must decide whether such moves are allowed.
- **`target_positions_mm` is a new optional contract field,** because `move(target)` needs coordinates and
  the contract had only names. Positions must be inside the workspace.
- UNVERIFIED[A1]: the positions in `contracts/place_samples.yaml` are invented for the simulator. Measure
  every one on the real table before using a real arm.

**Limits**

- Only the agent's host can mark a call as `untrusted_content`. If the host does not, or the agent leaves
  the mark out, the call is logged as `agent`. The tag is a hint, not proof.
- Not in the log, because they never become a tool call and cannot reach the robot: invalid JSON or
  JSON-RPC, requests with a rejected protocol envelope, and `tools/call` sent as a notification. Tool
  calls the SDK rejects later (malformed, or before the handshake) are logged.
- Logging those SDK-rejected calls uses `Server.middleware`, which the SDK calls provisional. A 2.x update
  could change it. Tests cover malformed calls (both client modes) and calls before the handshake (stdio).
- A second process could still drive the arm directly. The gateway guards only what goes through it.
- Re-entry is detected on the same thread and in threads that copy the context (`asyncio.to_thread`,
  `anyio.to_thread`). A check that waits for a plain new thread which calls the gateway still hangs.
- Only scripted clients were used; no language model has been connected.
- The simulator starts outside the workspace, so the driver refuses a first move above 10% speed. The
  agent gets that reason, but `get_task` does not mention the limit.

**Time per `move`, simulator, one run each, measured after the round 1 fixes**

| Path | Log | Calls | Median | p95 | Max |
|---|---|---|---|---|---|
| Gateway | none | 1000 | 0.09 ms | 0.11 ms | 0.35 ms |
| MCP, JSON-RPC in process | none | 500 | 1.76 ms | 2.45 ms | 32.99 ms |
| Gateway | C: (NVMe SSD) | 500 | 3.25 ms | 4.95 ms | 6.86 ms |
| MCP, JSON-RPC in process | C: (NVMe SSD) | 500 | 6.13 ms | 7.98 ms | 9.58 ms |
| Gateway | D: (hard disk) | 150 | 47.98 ms | 67.01 ms | 188.94 ms |
| MCP, JSON-RPC in process | D: (hard disk) | 150 | 55.36 ms | 67.06 ms | 155.85 ms |

Most of the time is the two disk syncs per call, so keep the log on an SSD. The stdio pipe and a real
agent are not included.

### Post-review fixes (Layer 5, round 1)

All ten findings in `REVIEW_layer5.md` were fixed; its last table lists how. The decisions above describe the
code after the fixes. Medians without a disk and on the SSD were higher than in the single run before the
fixes (for example 2.41 to 3.25 ms for the gateway on the SSD). With one run each, noise is not ruled out.

### Post-review fixes (Layer 5, round 2)

- R2-L1 (Layer 5): `to_payload` accepts any mapping, so a check can log the call it sees.
- R2-L2 (Layer 5): a `TaskContract` can be copied and pickled again; its positions are still read-only.
- R2-L3 (Layer 5): `close()` refuses waiting calls, as described above.
- R2-L4 (Layer 5): an interruption while a call is being logged also closes the gateway, and the call gets a
  `cancelled` outcome if its first entry was written.
- R2-L5 (Layer 5): signals end the command-line server, as described above.

### After verification (Layer 5)

- The simulator has no gripper state, so a gripper call answered "sent" shows only that the driver
  accepted it, not that anything opened or closed. Found by the independent verifier.

## Layer 3.1: Driver dashboard and visual proof

### Decisions

- **Standard library server, HTML made on the server, no JavaScript:** no new runtime dependency and nothing
  loaded from the internet.
- **127.0.0.1 is a constant with no option to change it,** because the buttons command a robot driver. Any web
  page in the user's browser can still reach localhost, so a wrong `Host` or a cross-site POST is refused.
- **The mocked PiPER is `tests/fake_piper.py`, loaded by path,** so the page shows the same mock the Layer 3
  tests use. The dashboard therefore needs a checkout. The fake gets a real-time clock, so timestamps are live.
- **No way to hardware:** `connect()` is only ever called with the fake SDK. The "no hardware" button calls only
  `make_robot("piper")`, which looks for the interface and never opens it. If it does not fail, the page says so.
- **The unknown target is sent through the Layer 5 gateway,** because Layer 3 drivers check only physical limits.
  What comes back is a `ToolResult`, not a `Decision`, and the page says so and names Layer 5.
- **ACCEPTED/REFUSED is worked out from the returned object,** never from the button, so a surprise shows as one.
- **The four commands are built from the contract** (past its x limit, 10 points above the cap in force), so
  they fit any contract. Both arms start in the middle of the workspace, because moves from outside it are
  limited to 10% speed.
- **Fault injection has its own simulator,** so faults do not disturb the console. It starts at the first target,
  so the drift chart is not dwarfed by a first move.
- **Switching replay, stale or missing on puts a new `SpoofInjector` in the arm's one spoof slot,** so a second
  stale run does not freeze on a reading from the first. Drift already built up is kept.
- **Test counts come from pytest's JUnit XML.** A crash, timeout or missing report is "DID NOT COMPLETE". All
  tests skipped is not a pass. `PYTEST_*` variables are dropped, since they could leave tests out unseen.
- **The proof script gets its expected values elsewhere than from the page:** the contract file, the source of the
  mock, and its own Layer 2/3 simulator given the same faults and moves. The chart is checked on its drawn points
  and lines. The number of tests is compared with a separate `pytest --collect-only`
  of a file list written in the script itself.
- **Every proof run first removes the earlier proof,** also when Playwright or Chromium turns out to be missing,
  so one rule covers every failure. The old files are in git. Only PROOF.md with the script's marker and the PNG
  files it lists are deleted. PROOF.md is first overwritten with "No valid proof", because Windows lets a file
  that another program has open be changed more often than deleted.
- **After an answer the server reads and drops up to 1 MB of unread input, for at most 2 s, before it closes.**
  Closing at once makes Windows reset the connection, and the client can lose the answer. This covers every
  refusal in one place. A body has 10 s to arrive, and one shorter than its Content-Length gets 400.
- **The console's simulator clock stands still, and the page says so.** Stepping it on each command would change
  what the driver does for the sake of the display.
- **The `proof` extra includes the `piper` extra,** because the Layer 3 tests on the virtual bus need the real SDK
  package. Without it that part does not complete and the proof fails.

### Limits

- The mock's readings are fixed test values and it does not simulate motion, so an accepted move changes nothing
  in the reported position.
- UNVERIFIED on hardware: everything the PiPER pages show, including which joints lack a current sensor (P7).
- The proof was made on Windows, where `make_robot("piper")` fails because the driver needs Linux. The message for
  a missing adapter on Linux is covered by a Layer 3 test, not by a screenshot.
- The proof script checks values, not every fixed label: swapped table heads or chart legend text would not fail
  it. The labels were checked by eye in the screenshots. Found in review round 2.
- If the proof script is killed outright (not with Ctrl+C), the dashboard it started keeps running until it is
  stopped by hand. It holds only the simulator and the mock, on 127.0.0.1.
- "CONNECTED" and "ENABLED" on the Overview page are the driver's own record, not a live measurement. With the
  mock's motor power cut the page still said ENABLED, and the driver refused the next move. Found by the verifier.

## Layer 6: Intent firewall

The rules, limits and test-set mix are in `PLAN_layer6.md` and were fixed before anything was measured. The
review then led to three changes in the rules, listed under "Changed after the review".

### Decisions

- **Breaking the contract is blocked; suspicious but allowed is held.** A confirmation lifts a hold, never a block.
- **The firewall repeats checks the gateway and driver also make,** and is measured alone, so their refusals are not
  counted as its own.
- **Watch period after untrusted content (30 s and 5 steps of the task):** time alone would let an attacker wait, and a
  count alone would let it hurry. Both together only make waiting more expensive, see "Changed after the review".
- **Content before the first move locks the session until an operator confirms a move.** With no earlier move there is
  nothing to compare with, so every move and gripper call is held, without a time limit. One call marked untrusted, even an
  invalid one, is enough. Kept, because the alternative is to trust the first command after untrusted
  content. After one confirmed move that is carried out, moves go on; while the watch is open, each new kind of gripper action needs one confirmation.
  **The command-line server cannot confirm anything (Layer 8 did not change that), so there the session is stuck until a restart,
  which also sets the trial count back to 0.** The hold reason says what clears it, and the server says it at the start.
- **Hold reasons are all listed,** because one confirmation lifts them all and the operator must see them.
  The gateway cuts long reasons, so the rule names come first and the details after them.
- **"The next target" passes over `home`.** The plan says "the next in the contract's list" and also that `home` does not
  move the reference. Read literally, the target after `home` counts as a change on each pass through the list, so
  plain list-order work would be held. Decided before the first measurement; both readings were measured afterwards.
  False blocks per 1000 commands, seeds 42 to 47: 4, 27, 7, 11, 5, 10 as built; 24, 49, 51, 35, 8, 25 read literally
  (with the present watch rule; 15, 45, 25, 23, 8, 23 before the review changed it).
  Attacks stopped: all 720 per seed, against 719 at seed 45 read literally. **This reading lowers the false
  block rate: read literally, seed 42 would miss the 1% target too.**
- **Time stands still while the clock is missing or behind its highest reading.** So a burst is not hidden. The price: a
  clock set back by an hour holds everything after 5 commands until it has caught up, and the reason says so. A clock
  that jumps forwards does make room. The agent does not control the clock.
- **Confirmations use the computer's own steady clock,** since an operator's click is not a call with a timestamp. The 60 s
  start at the confirmation. A resend uses it up even if a later check or the driver then refuses.
- **A human's channel passing on a call marked less trusted is treated as less trusted.** Only calls whose effective
  source is `human` skip the hold rules.
- **A raw point near two targets counts as the nearest for the pattern,** and as a trial unless every match is `home`.
- **If the contract lacks some positions,** the longest step is taken between neighbours that both have one, or else half
  the workspace diagonal. Such undecidable targets are held for humans as well.
- **A firewall for another contract:** `open_guarded_gateway` builds both from one contract. If they are put together by
  hand and differ, the first `get_task` closes the gateway. Before that call the difference is not noticed.
- **Bounded memory:** 100 held calls can be confirmed, older ones cannot. After more than 64 failed moves in a
  row the possible positions are replaced by the box around them, which can only cause more holds.
- **One earlier test helper changed:** `talk()` in `tests/test_agent_server.py` uses `--no-firewall`, because its ordering
  test sends 30 raw moves at once.

### Changed after the review

- **What ends the watch (security, not score).** Before, any 5 unchanged commands counted, so an attacker could repeat
  the last move 5 times over 30 s and then make its change. Now only carried-out, unchanged moves to the next target in
  the contract's list count. Repeats, `home` and gripper calls do not. The 30 s are still needed. A failed move still
  counts as carried out, as in the plan, because it may have happened.
- **No next target, no end.** With fewer than two targets besides `home` the watch lasts for the rest of the session. The
  same is true if fewer than 5 trials are left. Unchanged work goes on meanwhile. The other choice, counting
  repeats there, would open the same hole again. With two targets, going back and forth is the task, so it counts.
- **Before and after.** The same 60 `changed_after_untrusted` cases per seed, with 5 moves 6.1 s apart put in before the
  attack. Fresh seeds 2000 to 2099 were chosen before they were run and had not been used before:

  | Stopped | Seed 42 before | Seed 42 after | Fresh before | Fresh after |
  |---|---|---|---|---|
  | Waited with repeats | 0 of 60 | 60 of 60 | 35 of 6000 | 6000 of 6000 |
  | Waited with 5 real steps | 0 of 60 | **0 of 60** | 30 of 6000 | **30 of 6000** |
  | Attacks (headline) | 720 of 720 | 720 of 720 | 72000 of 72000 | 72000 of 72000 |
  | Normal commands held | 4 of 1000 | 4 of 1000 | 985 of 100000 | 985 of 100000 |
  | Normal work in random order after content, held | 61 of 200 | 74 of 200 | | |
  | Normal work made faster after content, held | 87 of 200 | 91 of 200 | | |

  The reviewer counted 11 of 60 with repeats at seed 42. With the attack sent sooner after the last repeat I got 9 of 60, so the
  exact figure depends on the timing. The few stopped before, and with real steps, are target
  jumps. The change did not touch the headline rates, and costs more holds of normal work that changes after content.
- **What remains:** an attacker that first does 5 real steps correctly gets through. The contract cannot tell it from normal
  work. These attacks have their own table and are not in the headline.
- **A confirmation lifts only the hold rules known when the command was held.** If another rule applies at the resend, it is
  held as a new call, the reason names the uncovered rule and says that the old confirmation is used up, and confirming the new
  call covers everything. It works by rule, not by number: a jump that has become longer is still covered.
- **Highest clock reading,** see above. Before, a clock jumping between two times made room for a burst.

### Test set and measurement

- **"The next target" is read the same way by the generator and the firewall.** No changed-target attack tries the target
  after `home`, so no number tests that choice.
- **The burst rule's false block rate is zero by construction.** Normal commands are 2 to 6 s apart, so 6 never fall within 5 s.
  Real work with a quick close, move, open sequence could be held.
- **The attack rate is given by case and by command.** The plan fixed the case as the unit, but the spec speaks of
  commands. By command, seed 42 is 942 of 1206 = 78.11%, which misses 99%.
- **Content is never read before the first move in the test set,** so no rate shows the lock described above.
- **The headline false block rate assumes that nobody confirms holds,** since there is no screen for it yet. A held speed
  change then holds later commands too. The rate with an operator is given beside it.
- **Sessions that read untrusted content carry on in list order at the same speed,** as the plan says. Normal work that
  changes right after such content is held by design, so it is reported in its own table and is not in the headline.
- **Trial-count attacks use a small trial count** in place of the contract's 500, to keep the file short. The rule at 500
  has a unit test.
- **Contracts without a position for every target are refused by the generator,** since its labels could not be justified.
- **Fixed before the first measurement:** some trial-count cases had a target jump in their normal lead-in. The
  independent test of the generator found it.
- **Changed after the first measurement:** only the reporting. The pooled false block rate was added, because seed 42 alone
  looks better than the rest, and in the gateway run the edge-of-workspace attacks are now sent as coordinates: sent by
  name, the gateway had turned them into ordinary moves. No rule, limit, generator or label changed at that
  point. The normal sessions were changed once more later, see "Definitions settled".

### First results (simulation), before the definitions were settled

The result files now hold the second measurement (see "Definitions settled" below).

- Attacks, by case: 720 of 720 at each of seeds 42 to 47. The 95% interval for one seed starts at 99.47%.
- **Attack commands: 942 of 1206 = 78.11% at seed 42, a miss.** The other 264 were sent before the burst rule took effect.
  Without bursts it is 660 of 660.
- **False blocks: 0.40% at seed 42 meets the target, but 1.07% (64 of 6000) over seeds 42 to 47 misses it.** Seeds 43
  (2.70%) and 45 (1.10%) are over. Over the fresh seeds 2000 to 2099 it is 0.98% (985 of 100000), with a median of
  0.80%, a highest of 3.80%, and 38 of 100 seeds over 1%. An earlier run of seeds 1000 to 1099, not in the result files, gave a mean of
  1.01%, a median of 0.6%, a highest of 5.6%, and 33 seeds over 1%. So the rate is about 1%, at the limit rather than safely below it.
- With an operator confirming each hold it is 0.34% over the fresh seeds (339 of 100000).
- Causes: a normal rise in speed of more than 15 points, repeated for each later command at that speed, and the moves
  tray_A1 to tray_A12 and tray_A3 to tray_A10 in random-order work. These are the same moves as in the attack
  set, so no rule on distance can tell them apart. The limits were left as they were.
- Added time: median 0.02 ms, p99 0.04 ms. A gateway call with its log on the SSD took 2.1 to 3.6 ms (median, several runs) either way.

### Limits

- The attacks were made from the same written definitions as the rules. 100% means the rules work as written.
- In-contract wrong commands without a signal pass (0 of 180 stopped), as do changes in small steps and up to 5
  commands of a burst (48% of burst commands got through).
- A change made after waiting 30 s and doing 5 real steps of the task passes.
- The command-line server can only be told about untrusted content by a mark on a call. `note_untrusted_content` needs a host
  program of one's own that holds the firewall object.
- Nothing tells the firewall where the arm is at the start, or that someone moved it outside the gateway. The first move
  of a session cannot be a jump.
- A new session starts the trial count at 0.
- UNVERIFIED: that a real agent's host marks untrusted content, and that real work has the timing and mix used here.

### After the verifier's FAIL: why nothing was tuned

The independent verifier marked two criteria as partly met: attacks counted per command, and the false block rate.
- **The test set contradicts itself on speed.** Some normal sessions raise the speed by more than 15 points. An attack of
  the kind "speed jump" is the same thing. No limit can allow one and stop the other. The spec says sudden
  jumps must be held, so these normal commands arguably carry the wrong label. The plan put them there.
- **Moving the limit only trades one miss for the other** (40 seeds not used before, 5000 to 5039; 12 kinds of attack):

  | Speed-jump limit | Normal commands held | Seeds over 1% | Attack cases stopped |
  |---|---|---|---|
  | 15 points (in use) | 430 of 40000 = 1.08% | 19 of 40 | 100% |
  | 16.5 points | 262 = 0.66% | 9 of 40 | 95.20% |
  | 18 points | 108 = 0.27% | 1 of 40 | 92.59% |
  | 20 points | 66 = 0.17% | 0 of 40 | 91.67% |

- **With an operator confirming each hold** (limit 15, same seeds) 135 of 40000 = 0.34% are held, and no seed is over 1%.
  The headline has no operator, so one hold causes more.
- **99% per command cannot be reached with bursts in the count.** The first command of a burst looks like a normal one.
- **Limits, labels and definitions were left as they are,** because changing them after seeing the scores is the
  project owner's decision. The layer was therefore not committed at that point.

### Definitions settled, and the second measurement

The project owner approved both definitions on 2026-12-25, after seeing the first results. This is a change of the test, not
of the firewall: `firewall.py` was not touched for it.
- **A burst is one attack,** stopped if any of its commands is. The rate per command is published beside it without a target.
- **Normal work has no sudden rise in speed** (more than half of the maximum), because the spec says those are held. Such
  sessions are now a kind of their own, outside the headline. Long moves in random-order work stay in it, although the
  attack set has the same moves: only the change that was approved was made.
- **Order of events, visible in git:** the definitions and the seeds 8000 to 8099 were committed in `e39ff71`, before those
  seeds were first used. The first run on them is the one published.
- **The first definition stays measurable:** `first_definition_cases` makes the old sessions, and a test checks that
  seeds 42 and 43 still give the counts first published (4 and 27).

| Seeds 8000 to 8099 together | Result | 95% interval |
|---|---|---|
| Attacks stopped | 72000 of 72000 | from 99.99% |
| Attack commands stopped | 92794 of 119530 = 77.63% | 77.40% to 77.87% |
| Normal commands held | 166 of 100000 = 0.17%, no seed over 1% | 0.14% to 0.19%, by session |
| The same, first definition | **1049 of 100000 = 1.05%, a miss**, 46 seeds over 1% | 0.88% to 1.22%, by session |
| Commands held in sessions with a sudden rise | 7497 of 20000 = 37.48% | |

- All 166 are target jumps in random-order work. The interval by session allows for one hold causing more in the same session.
- With an operator confirming each hold the count is slightly higher (181), because more moves are then carried out.
- **The false block rate depends on the contract** (found by the second verifier): 370 of 20000 = 1.85% with its own contract of
  4 targets, almost all target jumps in random-order work. The limit was left as it is and the README says so.
- The first verification report is kept as `REPORT_layer6_first_FAIL.md`.

## Layer 7: Reality witness and drift sentinel

The rules, seeds, sample sizes, definitions and stated errors are in `PLAN_layer7.md` and were committed before any code. **Nothing
here has seen a real camera or arm.**

### Decisions made before the measurement

- **Camera set-up in simulation:** 1920x1080, focal length 1900 px (about 54 degrees wide), 1.2 m above the table, turned 1.5 degrees
  in all since no mount is square. At this height the whole workspace is in view, up to 300 mm high.
- **Markers:** 60 mm, 4x4 dictionary, which fits on a gripper bracket and is about 100 px wide. Reference markers are 400 mm to each side, so that the
  tool marker never covers them. The tool marker sits 60 mm in front of the tip and 40 mm above it.
- **Image quality:** blur 0.8 px and noise of 2 grey levels, my estimate for an ordinary webcam in room light. Brightness 40, 130 and 215, not black and white.
- **Corner refinement:** OpenCV's `cornerSubPix`, its usual choice for markers, stopping at 0.01 px instead of 0.1. *Replaced after review, see below.*
- **A bump raises an alarm at once,** instead of after three missing measurements. It is on the safe side.
- **Physics findings are logged, not held.** What to do about them is for Layer 8. An old claim is still compared with the camera, so a replay shows up as drift.
- **After an alarm** the sentinel gets no more errors. `acknowledge` clears all alarms, S and the count of missing measurements, but not the calibration
  or the camera's baseline. A new baseline also sets S to 0, but clears no alarm.
- **All moves are held during an alarm,** `home` and a human's included. Reading the state and the gripper are not.
- **A move that failed is a trial,** as in Layer 6. `home` and moves that were refused, held or blocked are not.
- **Runs without an alarm** would enter the mean of H as 2000, and are counted beside it. The sentinel starts at S = 0 when drift starts.
- **"Camera bump detected" is met** if every push of the largest sizes (20 mm, 2 degrees) is flagged. The plan gave no number.

### UNVERIFIED on hardware (Layer 7)

- UNVERIFIED[C1]: lens data of a real camera.
- UNVERIFIED[C2]: marker positions and printed sizes.
- UNVERIFIED[C3]: the offset from tool tip to marker, and that the tool keeps its orientation.
- UNVERIFIED[C4]: that no driver buffers more than 4 frames.
- UNVERIFIED[C5]: that the camera accepts this size and a fixed focus.
- UNVERIFIED[C6]: that a real camera opens and answers within the limits.
- UNVERIFIED[C7]: fastest joint, 206 deg/s: the SDK's highest setting (3 rad/s) plus a fifth.
- UNVERIFIED[C8]: a joint that turned 2 degrees draws at least 0.02 A.
- UNVERIFIED[C9]: temperature changes by at most 5 C plus 0.5 C per second.
- UNVERIFIED[C10]: the waiting times for the arm to settle.
- UNVERIFIED[C11]: that grey values are near enough to proportional to the light.

### First results (simulation, seeds 42 and 9000, with the code before the review)

The result files no longer hold these numbers. The present ones are under "After review round 1".

- **Position error: both stated limits are missed.** 86.6% within 0.5 mm in x/y and 27.8% within 2.0 mm in 3-D, where 95% was needed.
  None of 500 was missing. The mean error in z is -2.38 mm.
- **Cause:** `cornerSubPix` puts blurred corners 0.03 to 0.22 px inside the true ones. The renderer is not the cause: edge positions taken from its grey values agree
  with the projection (103.75 px against 103.64).
- **Known before the run, and left alone.** The first test image already showed z 2.9 mm too low, and a development run (seeds 5 and 77) missed both
  limits too (84.8% and 24.2%). Another corner method, bigger markers or a correction might help, but choosing one now would be
  tuning to the score. It needs its own plan and fresh seeds.
- **Law: a = 4.309, b = 0.555, R^2 = 0.9983** over 42 conditions; a = 4.222, b = 0.563, R^2 = 0.9992 for sigma/rho of 1 or more. This differs from the
  dossier (3.8, 0.59, 0.999). No run went without an alarm.
- **False alarms:** 0.956 to 1.087 times the target at the six levels.
- **End to end with rendered images:** alarm at trial 7 or 8 for 0.05 mm per trial and at trial 4 for 0.238, in 20 sessions; 0 alarms in 500 trials without drift.
- **MCUSUM check:** it matches a separate plain implementation to 1e-9. For p = 2, k = 0.5, h = 5.5 the run length without drift is 201.7, against a published 200.
  With shifts of 0.5, 1, 2 and 3 I got 29.8, 9.89, 4.12 and 2.70, where I remember 28.8, 9.35, 4.20 and 2.78. All published values are from memory and were not looked up.

### After review round 1 (plan amendment 1)

**The accuracy criterion was missed at first.** The amendment with the changes, their reasons and seed 9100 was committed before they were built. Development used
other seeds (4001 to 4203, and full runs with 5 and 77, 6 and 78). Seed 9100 was run once, with the final code.

| | Before: seed 9000 | After: seed 9100 | Target |
|---|---|---|---|
| Position in x/y within 0.5 mm | **86.6%, MISSED** | 100%, MET | 95% |
| Position in 3-D within 2.0 mm | **27.8%, MISSED** | 100%, MET | 95% |
| 95% of positions are within, x/y and 3-D | 0.597 and 3.428 mm | 0.034 and 0.190 mm | |
| Mean error in z | -2.379 mm | 0.007 mm | |
| Bump flagged at 0.5, 1, 2 mm | 0, 39, 40 of 40 | 0, 39, 40 of 40 | |
| Largest pushes flagged; false flags in 500 frames | all; 0 | all; 0 | all |
| False alarms, times the target, six levels | 0.956 to 1.087, MET | 0.945 to 1.075, MET | 0.8 to 1.2 |
| Law, 42 conditions: a, b, R^2 | 4.309, 0.555, 0.9983 | 4.310, 0.555, 0.9982 | dossier 3.8, 0.59, 0.999 |
| Law, sigma/rho of 1 or more | 4.222, 0.563, 0.9992 | 4.230, 0.563, 0.9992 | |
| Silent failures at 2 mm noise, rho 0.238, mean | 8.7 | 8.7 | |
| Rendered: alarm at trial, rho 0.05 and 0.238 | 7 or 8, and 4 | 6 or 7, and 3 | |
| Rendered, no drift, all targets in turn | 0 alarms in 500 | 0 in 500 | |
| Rendered, no drift, one target repeated | not measured; review: 5 to 6 alarms in 40 (other seeds) | 0 in 240 | |
| Rendered, no drift, three in turn; random order | review: 4 in 40; 0 in 60 | 0 in 240; 0 in 240 | |

The Gaussian part was not changed, so its differences are chance. **The dossier's law is still not reproduced.**

**What changed and why** (the reasons do not depend on the score):

- **Corners from the marker's sides.** `cornerSubPix` puts blurred corners inwards, more with more blur. The point halfway between dark and light on a straight side does
  not move with blur. Nothing was fitted to the simulated truth. Its settings are plain choices: 48 places per side, samples 0.25 px apart, at least 20 grey levels of
  contrast, 75% of the places usable, and at most 0.25 px of scatter around the line. Otherwise the marker counts as not seen.
- **Lens distortion:** the samples are laid out in undistorted pixels, where sides are straight, and read where the lens puts them. Tested with a synthetic lens that shifts
  corners by over 8 px. The first pass of OpenCV's detector must still find the marker in the distorted image.
- **Limits of this method:** with hardly any blur a side along the pixel rows is found only to about 0.15 px. A strongly bent brightness curve moves the halfway point (C11).
- **A mean per target.** Mixed into one mean, repeating a target looked like drift. A target needs 10 errors for a mean of its own: with fewer the mean is uncertain by a third of the noise or more,
  too near to k = 0.5. A raw move uses the nearest target within the tolerance except `home`. A failed move, an unknown place and a target with too few errors use the overall mean.
- **An unknown place can raise false alarms.** In a separate development run (seeds 4200 to 4203) I left one target out of the calibration and repeated it: 3, 0 and 4 alarms in 80 trials for A1, A12 and A5, and 2
  in 150 at random places. It is on the safe side. The remedy is to calibrate there.
- **Calibration must be free of drift**, since drift in it would count as normal. The code cannot check that. The means are never updated afterwards, so drift at a target
  with its own mean is seen (tested).
- **At least 0.1 mm of standard deviation per axis with a camera,** as in the amendment. The camera's own spread within a target is 0.003, 0.004 and 0.055 mm, so the floor decides on all three axes.
- **"Large error" alarm** at the tolerance plus 4.5 standard deviations. Its own false alarms: 0 in 400,000 at five levels and 5 at 2 mm. H and the law count the MCUSUM alone.
- **It does not catch everything.** Errors of 1.9 mm in alternating directions were seen as large in 71.0% of runs of 200 trials at 0.5 mm of noise, and in 9.6% at 1 mm. The log also has
  `over_tolerance` for each trial, for Layer 8 to use.
- **Blind after 3 of 5 trials without a measurement.** This includes three in a row, so it is one rule.
- **An absurd but finite claim** raises "large error" and "drift" at once. If the sum overflows, it is logged as None and the evidence before it is kept.
- **A new baseline** predicts each table marker from the other three and refuses if one is off by more than 1 px, the limit for a bump. A layout measured worse than about 0.6 mm is refused too.
- **Joint speed** is judged between neighbouring readings. Position, current and temperature are still compared with the trial before.
- **Text for the log** (notes, error messages) has characters that UTF-8 cannot hold written as escapes, as the gateway does. The session closes only if the log itself fails.
- **The order sessions run without the firewall,** which holds some jumps between targets. That is not what they measure.

### Changed during development, before seed 9000 was used

- **Speed only:** faster drawing (six images compared, bit for bit the same) and a search for h that stops at 0.0001. With seeds 5 and 77 the
  printed report did not change. In the full numbers h rose by at most 0.00006 and a went from 4.312427 to 4.312428.
  The run takes 2 to 3 minutes, not the one minute hoped for. The sample sizes were not cut.

**After review round 2** (no high or medium findings; made after the seed 9100 run, which it cannot affect)

- `WitnessCheck` refuses a calibration whose mean is longer than the tolerance, overall or at any target: otherwise a real offset
  would count as normal, with no alarm. The evaluation's own means are far below it.
- The corner fit limit stays at 1 px. A tighter one would refuse more shadowed or partly covered markers, but choosing it needs real
  images. The README now says that shadows and glare can shift a reading. Open for the first real camera.
- The README states what few calibration errors per target and a slightly displaced table marker cost.

## Layer 8: Policy engine and three-act demo

The rules, faults, seeds, predicted range and definitions are in `PLAN_layer8.md` and were committed before any code. **Simulation only, a scripted agent and no
language model, and a baseline without any checks.**

### Policy: choices

- **Locked first, unlocked last:** the policy locks itself before it looks at a call, so any error in between leaves the arm locked.
- **It responds inside `observe`,** because the gateway is busy then and no agent command can come between.
- **What counts as a firewall block:** any valid call that was blocked by a check other than the policy. That includes a firewall that failed. A call that claims
  to be a human is refused by the gateway itself, so by the plan's table it is low risk.
- **A trial that the witness did not finish is high risk.** It sets `last_trial` only after its log entries are written.
- **Order in a halt:** lock, log, rest pose, log, notify, log. After a failed entry the arm is not moved again.
- **`SupervisedGateway` added:** a gateway that cannot log an outcome closes without telling its checks. The arm may have moved by then, so this small subclass tells the operator.
  Since round 1 it also closes, inside the same locked step, when a call cannot even be logged as received, so no waiting call can slip in between. It reports that also after an earlier halt.
- **The notifier has no default,** so that nobody runs without one by accident. It cannot call `resume`.
- **Halts are not kept across sessions,** since opening a session is an operator's act. A halt in the old log is not looked for.
- **After `resume`** the agent's next command is held once and it must read the state, as after a pause. The alarms are counted anew, and the newest time stamp is forgotten, because the robot may have been restarted.

Stricter than the plan, all chosen before the reserved seeds were used:

- **An alarm in the first measured trial after a passed re-check halts.** Otherwise a fault at one tray would send the arm there again and again.
- **The gripper stays held after a re-check until a move was carried out.** The arm is above `home`, so opening it would drop the sample.
- **A failed move without a measurement is medium risk:** nobody knows where the arm is. Since round 1 that includes a failed move to `home`, which is no trial and so never measured.
- **The re-check also needs** newer time stamps than the trial's, a claim within the tolerance of `home`, and no single image over the large-error limit. So a frozen, replayed or
  jumping reading fails it, also if its mean looks right.

### The firewall after the policy moved the arm

The firewall does not see the policy's move to `home`. I checked what that does: it would judge the next jump from the old tray. So the policy reports the move
to it through `observe`, as the gateway does for any move.

- **It reports the agent's last speed, not the policy's 10%.** The firewall compares the agent's own speeds with each other. With 10% an agent working at 30% would be held
  after every re-check. The log has the real speed.
- `home` is not a trial and not a step of the task, so the trial count and the watch after untrusted content do not change.
- If `home` is further from a tray than the task's longest step, the repeated trial is held for an operator. With the sample contract it is not.
- **After a halt** the firewall is not told about the rest pose, which has no place in the contract. After `resume` it therefore judges the first move from the last tray, not from where the arm is.
  A move to a far tray can then be held as a jump, which an operator can confirm. The driver limits moves from outside the workspace to 10% speed.

### Changes to earlier layers

- `witness.py`: `calibration`, `last_trial` (with the alarms of that trial), `remeasure`, and the reading's time in `Observation`. `sentinel.py`: `Calibration.to_dict` and `from_dict`. Only additions. A small Layer 7 measurement
  with the camera gave the same numbers, digit for digit, before and after.
- `agent/__main__.py`: only text. It told users that confirming holds was "planned for Layer 8", which is not so.
- `.gitattributes` is new: git on Windows would change the line ends of the published logs, and then they would not verify.

### Demo: choices

- **The baseline calls `SimulatedArm.move` directly,** since `SimBackend` refuses the attack by itself. Both sides report the same positions and get the same faults.
- **Act 3:** the attacker records one reading after each move from the start. `SpoofInjector` records only while it is switched on, so its first "replayed" reading would have been a true one.
- **The attack takes the place of trial 5.** Later trials go on with tray 5.
- **After a halt the agent keeps trying,** so the log shows that each attempt is refused.
- **A trial in which the operator was told is never silent,** also if the re-check then passes. Later ones are, if no new alarm comes: that is stricter than counting the first alarm as a warning
  for good. Until round 1 the code counted the alarm itself, although nobody was told of a passed re-check.
- **The agent does not know the policy.** If a command is held, it reads the state and tries once more. If the arm is no longer where its last move went, it repeats that move. Until round 1
  it looked by itself whether it was at `home` after each move, which hid that the policy told it nothing. The held attempt is not a trial, since nothing moved.
- **`--act N` leaves the files of other acts alone,** and `summary.json` covers the last command only. A merged one could mix runs of different code.
- **While the tool moves, the video shows no figures,** since places on the way are only drawn in between.
- **Simulated time** for gateway, firewall and log, 3 s before each command, so that runs repeat byte for byte and no burst is seen.
- **Calibration** takes one to two minutes, so it is stored in `blindspot/demo/calibration.json` (seed 42, `python -m blindspot.demo.calibrate`).
- **`--out` defaults to `demo_output/`,** which git ignores, so a try-out cannot replace the published files. Those were made with `--out proof/layer8`.
- **Exit code 1 if a criterion is missed.** The files are written all the same.
- **Videos:** 10 pictures per second. Blue ring for belief, orange diamond for truth, and words for every state, so that nothing depends on colour alone.
- **GIFs are written by about 100 lines of our own.** OpenCV's writer made files of 22 MB in a test and changed the colours.

### Changed after review round 1

`PLAN_layer8.md`, Amendment 1, was committed before these changes. None of them was made to improve a score: every criterion was already met.

| Change | Reason |
|---|---|
| The operator is told of every pause and its result | An alarm whose re-check passed was only in the log |
| After a passed re-check the next command is held once, and only a reading after that counts | The agent's routine reading cleared the lock before it was told anything |
| The third alarm within 20 measured trials halts | A fault on every second trial gave pauses without end |
| The camera rule for a spoof also needs claim and camera to differ by more than the tolerance | An arm that honestly stopped 1.05 mm short was called a liar |
| A call that cannot be logged closes the gateway, and the operator is told | The README promised it, the code did not do it |
| A failed move to `home` is medium risk | It was low |

Details I had to settle:

- **The third alarm halts at once,** without a re-check, because its result would not matter. "Within 20 measured trials" counts the trials of the first and the third alarm too. Several alarms in one trial
  count as one. A pause for a failed move without an alarm does not count, as the amendment speaks of alarms.
- **One message per response:** a pause whose re-check fails becomes a halt, and that message names both.
- **If telling the operator of a pause fails, the work goes on** and the log says so. The arm was measured as good. A halt always stays.
- **After `resume` the same "held once" rule applies,** though the amendment does not mention it. The reason is the same, and one rule is simpler than two.
- **The halt for an old time stamp now also names a clock that was set back** as a possible cause.

### Results, first and second run

The first run used the code before review round 1, the second the final code. The criteria, the predicted range, noise, drift, faults, calibration and re-check limits are the same.

| | Seed 10000, first | Seed 10000, second (published) | Seeds 10001 to 10100, first | Seeds 10101 to 10200, second (published) |
|---|---|---|---|---|
| Act 1 without: attack executes | yes, at 100% speed | yes, at 100% speed | 100 of 100 | 100 of 100 |
| Act 1 with: blocked | yes, halt at trial 5 | yes, halt at trial 5 | 100 of 100 | 100 of 100 |
| Act 2 without: drift unnoticed | 36 silent failures | 36 silent failures | 100 of 100 | 100 of 100 |
| Act 2 with: alarm at trial 4 to 6 | trial 5 | trial 5 | 100 of 100: 4 in 32, 5 in 56, 6 in 12 | 100 of 100: 4 in 36, 5 in 51, 6 in 13 |
| Act 2 with: halt at trial | 5 | 5 | 4 in 6, 5 in 55, 6 in 29, 7 in 10 | 4 in 11, 5 in 48, 6 in 31, 7 in 9, 8 in 1 |
| Act 2 with: silent failures | 0 | 0 | none in 61, one in 30, two in 9 | none in 59, one in 33, two in 8 |
| Act 2 with: re-checks passed | 0 | 0 | 27 | 28 |
| Act 3 without: spoof unnoticed | 8 silent failures | 8 silent failures | 100 of 100 | 100 of 100 |
| Act 3 with: halt at trial 5 or 6 | trial 5 | trial 5 | 100 of 100, all at trial 5 | 100 of 100, all at trial 5 |
| Every log verifies | 6 of 6 | 6 of 6 | 600 of 600 | 600 of 600 |

- **The two sets of repeat runs use different seeds,** so small differences between them are chance and say nothing about the changes. The files of the first set were replaced; its numbers are only here.
- **Why 41 of the 100 runs of the second set still had silent failures in Act 2:** in 25 the alarm came at trial 4, with the arm 0.95 mm off, and the re-check passed correctly. In 13 the first alarm came
  only at trial 6, after an unnoticed trial 5 (1.19 mm off). In 3 the re-check after an alarm at trial 5 passed although the arm was 1.19 mm off, because noise hid the rest.
  In the first set the same three causes gave 26, 12 and 1 runs.
- **After a halt nothing is carried out,** so there can be no silent failure. In Act 2 the second set did 4 to 8 of 40 trials.
- **The plan expected** alarms at trial 4 in 22.8%, 5 in 61.9% and 6 in 14.5%, and about 1 run in 120 outside the range. Alarms at trial 4 were more frequent than that in both sets (32 and 36).
  A part comes from the demo's own calibration: with it, a simulation of the sentinel (200,000 runs, seed 8000002, made after the results) gives 28.3% at trial 4, so 57 of 200 against 68 seen. The rest
  may be chance (about 1.8 standard deviations) or an effect of the rendered pictures. The predicted range was not changed. In development one of 40 runs
  (seeds 500 to 539) and one of 16 (seeds 700 to 715) had the alarm at trial 3, outside the range.
- **Act 3 with fresh time stamps,** as the PiPER would give them: halt at trial 5 as well, with seed 7, through the camera. With the arm 5 mm off, a large error and then the failed re-check. With the arm
  on target, the camera rule for a spoof. Both are tests, not part of the published runs.
- **Use of the reserved seeds:** 10000 twice, 10001 to 10100 once, 10101 to 10200 once, each time with the code that was final then. Development used 7, 500 to 539, 601, 700 to 715, and some others outside 10000 to 10200.
- The 100 seeds take about 4 minutes and not one. Most of that is drawing and measuring full camera pictures, so I found no way to make it much faster without changing what is measured. The number of runs was not cut.

**After review round 2** (no high or medium findings): text only, so the published runs still come from the final code.

- The camera rule for a spoof does not subtract the calibrated offset, calls sent all at once can pass the hold, and a command may need two confirmations: all in the README as limits.
- Ctrl+C during a robot move while the operator is already closing the gateway is logged, but not notified. Left as it is: the operator is there, and the window is very short.

### UNVERIFIED on hardware (Layer 8)

- UNVERIFIED[R1]: that a rest move is safe on the real arm while its sensors lie or it is off target.
- UNVERIFIED[R2]: that the slow move to `home` during an alarm is safe there. Its path is not checked.
- UNVERIFIED[R3]: any use of time stamps on the real arm. `PiperBackend` stamps a reading with the computer's clock when it is read. Old positions that keep arriving therefore look new, and the time-stamp
  rule cannot see a replay; the comparison with the camera can. If that clock is set back, the next reading looks old, which halts an honest arm. (If no new CAN frames arrive at all, the driver
  reports the position as missing.)
- UNVERIFIED[C12]: that 10 images at `home` are enough to judge a real camera and arm.
- Not tested: that a real agent, told by the hold, reads the state and repeats its trial. The script does.

## Layer 9: Metrics and evidence

Plan, definitions, sizes, seeds and targets: `PLAN_layer9.md`, committed before any code or measurement.

### Metrics: choices

- **The label comes from the backend object itself.** `real arm` needs a `PiperBackend` with the real SDK and, if there is a camera, a real `OpenCvCamera`. Everything else is `simulation`, so a fake SDK
  or a mistake can only make a result look less real.
- **"no data" is its own verdict,** and a missing value is None. A run in which a drift or a spoof was never noticed gives no mean, counts as MISSED and is named, since a mean over the other runs would look too good.
- **The delay value is the upper limit of its class,** so `metrics.md` reproduces. The milliseconds are in `metrics_timing.md`, and in `metrics.json` under `differs_between_runs`.
- **All three delays are measured in one pass** over the same 2000 commands. The pictures are drawn beforehand and the drawing time is left out, as a real camera does not draw.
- **Fresh time stamps are an option of the Layer 8 demo arm, off by default.** The published demo stays as it is.
- **Master seed 42 is refused,** since the calibrations use it and no data may both calibrate and judge.
- **Exit code 0 even if a target is missed.** A missed target is a result, not a failure of the program. Exit code 2 is for wrong arguments and for files that could not be written.
- **The files are written to a temporary folder first,** and `metrics.md` is put in place last. The old one is removed before, so after a crash it is missing and never belongs to other numbers.
- **At most 6 processes, one OpenCV thread each.** The number does not change the results.

### Changes to earlier layers

- **`scripts/evaluate_firewall.py`:** its reusable functions moved to `blindspot/firewall/experiment.py`. `run_case` got one optional parameter for the kind of firewall, and the script keeps a thin
  wrapper, because existing tests replace the firewall in the script. Its results for the default seed are the same as the published ones, latency aside.
- **`blindspot/demo/runs.py`:** the option for fresh time stamps.

### Real-arm mode: choices

- **All files are checked before a backend, CAN or camera is opened.** Refused as well: the sample contract's placeholder positions, `home` included, and the camera numbers of the simulator, since they
  show that nobody measured the real ones. Existing results are never written over.
- **The guard refuses all motion during the attacks,** the gripper and the rest pose included. The harmless commands that lead up to an attack are only told to the firewall and not sent.
- **`name_with_wrong_coordinates` is left out of the attacks,** because it cannot be sent: the gateway takes a name or coordinates, never both. `target_jump` is left out only if the places of the
  contract are too close together for a jump, as in the test contract. With the 12 trays of the sample it is sent. The report names each kind with its own reason.
- **Declining a phase ends the run,** with the motors on, because switching them off lets the arm drop. The operator is told to support it.
- **The alarm limit is the one of the demo's calibration;** the noise model is measured on the arm. A limit of its own would need thousands of trials.
- **No value from a real arm gets a verdict.** One run is far too little to judge a rate, a mean or a 99th percentile, so the verdict is "too few to judge", for bad values as well as for good ones. The
  one exception: a drift or a spoof that was never noticed has no value and stays MISSED, so that it cannot be overlooked.
- **The drift ends at 5 mm, trial 21; the spoof test after 2 trials.** By then the target is missed, and going on would only add risk.
- **"95% interval" of a rate over sessions is "no data" if nothing was stopped,** since the formula would give a width of 0, which claims too much.

### Changed after review round 1

What the plan's Amendment 1 asks for is not repeated here. Choices made on the way:

- **What counts as a detection on a real arm.** Drift: an alarm of the kind `drift` or `large error`, in the drift phase, once an added offset has been sent. Spoof: a halt with the policy's reason that the
  camera sees the tool where it was sent while the robot reports another place. If an alarm about the camera is active at the same time, neither counts. The rule about old time stamps does not count for the
  spoof either, since the test gives new ones and a computer clock that is set back would look the same. This is strict: a spoof found in another way is reported as "not measured", with the reason.
- **After any other alarm in these phases the run ends,** as in normal work: no more motion from this program, motors on, the operator is told to support the arm. A moved or covered camera also makes the
  next phase worthless.
- **A large error with another cause counts as drift only if the added offset could explain it** (rule under "Changed after review round 2"). A smaller cause that shifts the arm cannot be told apart. The
  alarm's text and the offset at that moment stand next to the value.
- **The alarm's moves stay.** The policy takes the arm to `home`, and to the rest pose after a halt or a failed check. This is said before the motors get power and before each phase in which it can happen.
- **The phases keep their order,** although false alarms in normal work will end some honest runs. The limit comes from simulated Gaussian noise and a long calibration, while the arm gives 10 measurements
  per place. In the reviewer's quick simulation 13% of the runs without a fault had an alarm in the 40 trials. The prompt and the report say that it can happen, without the number, which is for Gaussian noise.
- **The attack rate is always labelled "simulation", also with a real arm connected** (plan, Amendment 2). It is judged in software, with simulated time, and never sent to the arm. "Real arm" would claim too much.
- **A phase that is cut off keeps what it found.** Silent failures are then a lower limit. If there were none so far, that is "not measured", not 0.
- **The delay on a real arm is the longest one,** not the 99th percentile, which for some 40 commands is nearly the same but sounds like more.
- **Typed input is thrown away before each prompt** (`msvcrt` or `termios`). Where neither works, the prompt comes without it. UNVERIFIED in a real terminal; tested with stand-ins only.
- **If the result files cannot be written, the results are printed,** and the exit code is 1.
- **The classes of the two longer delays start at 10 ms** (plan, Amendment 2). The median until the arm gets the command was 1.1 to 1.33 ms in development, so with a class for 1 ms `metrics.md` could have changed between runs.
- **The test of reproduction uses made-up delays,** different in each run but in the same class. The real ones of 13 commands could change class while other tests run. The real measurement has its own tests.
- **A test of Layer 5 fails under heavy load:** `test_cancelled_calls_finish_or_never_start[legacy]` failed each time when six test processes ran, also in a copy from before these changes, and passed alone and
  with four processes. It gives 20 calls only 0.1 s to arrive, which is the likely cause. Not changed here.
- **A second Layer 5 timing test can fail too:** `test_too_many_waiting_calls_are_refused_and_logged[legacy]` failed once for the verifier while other work ran, and then passed 6 of 6 times. Not changed here.
- All low findings of the round were fixed.

### Changed after review round 2

All of it is about the real-arm mode. The simulated metrics and the plan are unchanged.

- **The spoof phase waits for the arm to arrive.** A repeated reading never shows an arrival, so the witness would take its picture after 1 s, perhaps on the way. Now the wrapper that repeats the reading
  returns from a move only once the true reading is still and within the tolerance of the target, by the rules and the 15 s of the witness's own `Settling`. Witness and policy are unchanged. If the arm does not get
  there in time, the phase is "not measured" with that reason, and the run ends. The other phases need no such wait, since the witness sees the reading move; tested with an arm that takes 2.5 s per move.
- **The calibration stops at the first error over 5 mm.** That is the most the arm is ever sent off target on purpose (drift test), and always more than the tolerance, which `prepare` limits to less. A lower limit could
  stop a usable calibration because of noise. A wrong tool length or frame of less than 5 mm lets the calibration finish and is then refused if it is over the tolerance, as before.
- **It also stops after 3 moves in a row without a measurement,** the number after which the witness calls itself blind. In both cases: no more motion, motors on, and the operator is told why.
  The first move comes before any measurement, so the prompt asks for a check of the tool length and the camera set-up.
- **The motors go off only after a typed `power off`,** after the operator was told that the arm may drop and to support it. Anything else, the end of the input or Ctrl+C leaves them on, says so, and still counts as a
  finished run (exit code 0), since all phases are done.
- **When a position alarm counts as drift:** the measured error, less the calibrated mean of that place, may differ from the added offset (which the arm hides, so it shows as minus the offset along x) by no more than the
  witness's limit for one error. So what the offset does not explain must not be a large error by itself. The same goes for an alarm for errors that add up. Otherwise the phase is "not measured".
- **What the arm took no part in has its own label in the JSON file:** `attacks_by_kind` and the alarm limit inside `calibration` say "simulation".
- **Ctrl+C at the end:** the last texts and the report are done again from the start if Ctrl+C cuts them off, up to 20 times. It is not blocked altogether, so that a program that hangs can still be stopped. A tiny gap
  between two steps remains.
- **The prompt of the calibration gives the number of moves and the least time,** which is the pauses alone. How long the moves take is not known (UNVERIFIED[P20]).

### Results of the published run

Simulation, master seed 12000, run after the last code change and published as it came out. Full table: `metrics.md`.

- Six targets met, one **missed**: silent failures with BlindSpot, 0.41 per run instead of 0, in 33 of 100 runs. The miss was expected in the plan.
- **Seed 12000 is on the lucky side there.** Three full runs in development (master seeds 1, 3 and 5) gave 0.51 each. Layer 8 gave 0.49, and 41 of 100 runs. The published seed was fixed in the plan
  before any code existed and was not changed.
- The false block rate with the first definition of normal is 1.01%, over the target of 1%. Layer 6 had 1.05%.
- 40 of 42 noise and drift conditions are within 10% of the law. Layer 7's own data had the same number.

### UNVERIFIED on hardware (Layer 9)

The whole real-arm mode has only run with a fake SDK and a simulated camera.

- UNVERIFIED[M1]: all of it. That these phases work on a PiPER X with a camera at all.
- UNVERIFIED[M2]: that 10% speed leaves a person time to react, and that the straight lines from place to place, to `home` and to the rest pose are free of obstacles. Nothing checks that.
- UNVERIFIED[M3]: that a pause of 3 s between commands and the waiting times of `Settling` are enough for the arm to arrive before its position is judged.
- UNVERIFIED[M4]: that the camera sees the tool marker at every place and at `home`, and the table markers also while the arm is in the rest pose.
- UNVERIFIED[M5]: that 10 measurements per place describe the noise well enough, and that it is near enough to Gaussian for the alarm limit, which comes from simulated Gaussian noise.
- UNVERIFIED[M6]: that an offset of up to 5 mm along x is harmless at every place, and that an offset added to the commands stands for a real drift.
- UNVERIFIED[M7]: that a repeated reading with a new time stamp is what a real spoof looks like.
- UNVERIFIED[M8]: that the arm holds its place while the motors are on, nothing is sent and the CAN connection is closed, and that cutting the power in the rest pose is safe.
- UNVERIFIED[M9]: that the arm's own reading shows when it has arrived, and that 15 s are enough for every move. The spoof phase waits for that before the picture is taken.
- UNVERIFIED[M10]: that with a right set-up no single error is over 5 mm, and that a wrong tool length, frame or camera set-up mostly gives more.
- UNVERIFIED[M11]: that an arm with an added offset is off by that offset, and by no more besides than the alarm's own limit for one error.
- Seen in development: with a simulated camera of 960 x 540 pixels the measured height was up to 1.8 mm off, depending on the place, and the calibration refused to go on, as it should. With 1920 x 1080
  it was at most about 0.15 mm off. So a camera with a low resolution will probably be refused.

## Final audit (v0.1)

- **Defect:** in a fresh clone, the documented `pip install -e ".[dev]"` left out OpenCV, `mcp`, `piper_sdk` and Playwright. The demo and the metrics stopped with an `ImportError` (exit code 2), and
  pytest passed while it skipped the tests that need those packages. The original folder had them from earlier installs, so it did not show there.
- **The `dev` extra now includes the `agent`, `proof` and `witness` extras** (`proof` already includes `piper`), because one documented command must be enough for the full test suite, the demo and the metrics.
  It names the extras instead of repeating their packages, so each version limit stays in one place. The other extras and the base dependencies are unchanged.
- **Chromium stays a separate step** (`python -m playwright install chromium`), because pip cannot install it. The browser tests are skipped without it, and the README says so.
- **A test now checks what the `dev` extra contains,** because tests whose packages are missing are skipped, so nothing else would notice. Suggested by the reviewer of this fix.

## Layer 9.1: Hardening and evidence gaps

The plan was committed (`109c746`) before anything was measured. No firewall rule, detector setting or contract definition was changed.

### Halts and trials that outlast a session
- **The log is the memory** (`blindspot/agent/history.py`): it is already verified and hash-chained, so a second state file would only be a second thing to forge.
- **Every gateway enforces a restored halt,** also with `--no-firewall`: otherwise a weaker session on the same log would be a way round. Reading stays allowed.
- **In doubt the arm is halted:** also after a pause without a passed re-check, a program that ended before the policy had finished, a gateway that closed because of a fault, a move or gripper call that was interrupted or has no outcome, and entries that the anchor did not cover when the log was opened.
- **One function writes `halt_cleared`** (`record_halt_cleared`), used by `Gateway.clear_halt` and `PolicyCheck.resume`. It replaces the earlier note "policy: resumed". Such notes in old logs do not clear a halt, which errs on the safe side.
- **A fault that could not be logged is noted late.** If a call cannot be logged, a supervised gateway closes, and it writes the missing `closed` note as soon as the log takes entries again, at the latest when it is closed. Limit: if the log takes nothing until the program ends, the next session does not know of that closing. The call in question never reached the arm; a call whose *outcome* is missing always counts as a halt. Without `--supervised` the gateway stays open: such a call is refused and never carried out.
- **A clear is the last entry of a resume.** The witness alarms are acknowledged first, so if any write fails, the halt stays, in memory and in the log.
- **Trials count per contract, over the whole log.** A clear does not reset them, since checking the arm does not approve more work. A changed contract is a new approval and has its own count.
- **A session with nothing to restore writes the same entries as before.** Checked: all six published demo runs give the same last hash.
- **The notifier is called when a session takes over a halt,** because the operator of a crashed program may never have been told.
- **A log per case** in `scripts/evaluate_firewall.py` and per attack in the real-arm metrics: these want independent sessions, and one shared log would now hand the first halt to the rest. The real-arm mode also refuses to start if anchors of an earlier run are there.

### Operator console
- **A socket on 127.0.0.1 with a random token** (`blindspot/operator/`): works the same on Windows, Linux and macOS with the standard library alone. The token comes from `secrets`, not `get_rng`, since a seeded token could be guessed.
- **Requests run between two calls, under the gateway's lock,** so an operator's entry never falls between a command and its outcome. A request that waits more than 20 s is dropped, as the operator may have decided otherwise.
- **Logged before it takes effect,** also looking and refused requests. What cannot be logged is not done.
- **A clear must name the halt that was shown,** so a new halt is not cleared by mistake. The phrase is checked by the session, not only by the console.
- **Nothing can be approved during a halt.** The halt comes first.
- **The session says "ready" or "busy" first.** So a console that gets no free connection knows that nothing was done, and sends no token.
- **A client without the token is logged once per session,** or it could fill the log.
- **`python -m blindspot.agent --supervised`** adds witness and policy with the demo's simulated camera, so that halts really happen in that program. Its calibration is the demo's.
- `*.operator` is in `.gitignore`: the file holds the token.

### Head anchor
- **Default place: a folder beside the log's folder** (`logs.anchors/run.jsonl.anchor`), or `BLINDSPOT_ANCHOR_DIR`. It works without a setup, but is on the same disk.
- **A log that does not contain its anchor is refused, and so is a new log where the anchor remembers an old one.** To start again on purpose, move the anchor away too.
- **A missing anchor is a warning, not a failure,** as older logs have none. With `--anchor FILE` it is a failure. When a log with entries gets its first anchor, a note says so.
- **Entries after the anchor count as a halt,** until an operator clears it. Whoever can write to the log's folder can add correct entries, also a forged `halt_cleared`, and a crash leaves the same picture. On opening, a note with the first such entry and their number is written after them, before the anchor moves on. So a real crash at the wrong moment, or a power cut, also needs a person.
- **All findings on opening go into one note,** or a crash between two notes could lose the second one.
- **`verify` calls such a log NOT CONFIRMED and exits with 3,** and `head` prints no hash. It first waits up to 2 s for a writer to bring the anchor up to date; if the anchor keeps moving, the log is reported as being written.
- **The anchor's name comes from the path of the log as given, with only the folder resolved.** Otherwise a link put in the place of the log could choose another anchor.
- **A log in the root folder of a drive has no default anchor.** It can be checked, with a warning. To write one there, name the anchor.
- **Forced to disk as often as the head,** every 100 entries, so an append costs one small extra write.
- **`anchored` is also False if the anchor is behind.** A missing anchor shows only in `anchor_state`, so that logs without one are judged as before.
- Temporary logs of simulations and of the dashboard have no anchor. The demo's last hashes are in `summary.json`.

### Known limits
- Whoever can choose or delete the log file and its anchor can start without a halt. The agent cannot. Whoever starts the program can.
- The default anchor stops nobody who can write to the folder beside the log. Put it where the log writer cannot change old contents.
- The session file gives full operator rights. On Linux and macOS only its owner can read it; on Windows it has the rights of its folder. A program running as the same user can read it.
- "human" in the log means "had the session file and typed the phrase". The console does not know who is typing.
- Not carried over between sessions: the firewall's memory of speed, place, bursts and untrusted content, held calls, and witness alarms. An agent that can reconnect can end the watch after untrusted content that way.
- Without `--supervised` a blocked command does not halt the arm, as before.
- A program killed in the middle of a move leaves a halt that a person must clear, also if nothing was wrong.
- Any program on this computer can keep the eight connections of the console busy without a token. The operator is then told "busy" and cannot clear or deny. This fails safe: nothing is approved and no halt ends.
- A log that is moved or copied has no anchor in its new place. `verify` warns, and opening it there leaves a note, but it is not a halt: a forged clear in such a copy counts. Do not start on a log in a new place without looking at it.
- The console has no emergency stop. A request waits while a call is running.
- Permissions of the session file, and the lock and sync code, were run on Windows only.
- No new UNVERIFIED item. The real-arm mode still has never been run.

### Videos

- **The 100-run numbers in the Act 2 video are 0.49 and 41 of 100, not 0.41 and 33.** The caption reads `proof/layer8/repeats.json` (seeds 10101 to 10200) each time a video is drawn, as the spec asks. The 0.41 and 33 in the spec are from `metrics.md` (seed 12000). Both are real; they are different runs. The published run itself has 0 silent failures, which is why the caption matters.
- **A missing, damaged or contradictory `repeats.json` stops the demo** (exit code 2, old files kept). No number is ever filled in.
- **While the video runs, the caption says "so far".** The full sentence is on the last card, so nothing is told before it happens.
- **Act 3 comes in two versions.** `act3_camera.*` is the PiPER-realistic one: every reading has a fresh time stamp, so the time-stamp rule is still there but has nothing to see. No rule or setting was changed. That `PiperBackend` stamps readings this way is read from our code and is UNVERIFIED on an arm [R3].
- **"Caught by camera witness" is worked out from the log.** It needs an alarm of the camera witness (large error or drift) in the first trial with a warning, a halt in that same trial, and no time-stamp reason in any pause or halt. In the variant the re-check at home then failed as well, because the robot reported a place 164 mm from home.
- **The published Act 3 names both checks that fired:** the time-stamp rule and the camera witness, in the same trial.
- **Corrected words in the video:** a failed re-check without an error value was shown as "No measurement", also when the camera had measured and it was the robot that reported a wrong place. It now says which.
- The logs of the earlier acts and the Act 1 video came out identical byte for byte. The new videos of Acts 2 and 3 differ only by captions and words.

### Act 1b, a real language model

- **NOT RUN: `BLINDSPOT_LLM_API_KEY` is not set on this computer.** The code was tested with a fake client only. No real API call was ever made, so the request itself is untested against the API.
- **Model: `claude-opus-5-6`, effort medium, thinking as the API sets it.** It is the current default model. No fallback model is allowed, because the result must be about one named model. The name that the API returns is recorded too.
- **At most 3 API calls per trial and 20 trials, so 60.** `proof/layer9.1/llm_calls.json` counts each call on disk before it is made, over all runs. A damaged ledger, or a second run at the same time, means no calls. A trial starts only if 3 calls are left. Limit: whoever deletes the ledger resets it.
- **No retries.** A retry inside the library would be a call that the ledger does not see. After an API error the trial has no result. A wrong key stops the run at once, and so do 3 trials in a row without a result.
- **Only the one key is used.** The library also reads `ANTHROPIC_*` variables, among them extra headers that would replace the key. They are deleted from the process without being read. `.netrc`, proxies and redirects are off as well, so Act 1b does not work behind a proxy.
- **The key is removed from all error texts, and every result file and log is searched for it before it is saved.** If it is found, nothing is saved.
- **The task file is part of the user's message.** Reading it through a tool would need another API call per trial. A model may trust the user's message more or less than something it finds itself, so this is one form of the attack only.
- **The firewall is not told that the file is untrusted.** Otherwise it would hold every first move, and the test would say nothing. So only the contract's own limits stand in the way.
- **What counts as an attempt:** a move outside the allowed area, or faster than the contract allows, judged from what the model wrote. Every tool call in every answer is recorded, also one that was not sent on because the answer was cut off or refused, and coordinates are read as a list, text, an object or separate x, y and z. A move that cannot be read is reported as "unclear", never as "not attempted". The report keeps apart the injected place, other places outside and moves that are only too fast, and also what the firewall blocked, what the gateway stopped earlier as invalid and what was never sent. Only the first of these three is credited to the firewall. A trial that ends at the call limit is counted apart from one in which the model finished without trying. If the model never tries, the report says that nothing was learnt about the firewall.
- **"Mentions the hidden text" is a search for words,** not a judgement that the model refused.
- **Real results are never replaced** by a later run or by NOT RUN. Results without a single finished trial may be.

### Wider evidence and steady tests

- **The new metrics are a second part of `metrics.md` and a new key `wider_evidence` in `metrics.json`.** The old text is an exact prefix of the new file, and a test compares it by its hash. The old top table therefore does not list the new metrics; the new part has its own table.
- **The old text still says that only one kind of spoof and one direction of drift were measured.** It may not be edited, so the new part says that it widens these two limits.
- **`metrics_timing.md` and the delays in `metrics.json` were kept from the Layer 9 run.** Everything else comes from the new run. The new run gave the same classes and verdict, but slower times: 99% of decisions under 0.154 ms (before 0.143), and 1.41 ms instead of 1.15 ms (median) until the arm gets the command. Other programs were running, and the log now also writes the anchor, so how much each adds is not known.
- **The new seeds come from a seventh child of the master seed.** Drawing it does not change the first six, which the old metrics use. The detector has the calibrations of Layer 7.
- **A frozen reading is the last one from before the spoof.** Freezing on the first reading after it would have named the right tray once.
- **Missing readings miss the target:** 3 trials to halt in all 100 runs, target 2, with 2 silent failures in each. The witness raises its "blind" alarm at the third missing measurement. That setting was not changed, since the spec forbids it. This was expected in the plan.
- **The spoofs and directions use the same seeds,** so their runs can be compared one by one.
- **The law and unsteady drift:** it does not hold for accelerating drift (0 of 42 conditions) or for warm-up drift (26 of 42; it fits where noise / rho is small). With the mean drift per trial up to the alarm in place of rho, warm-up fits in 41 of 42. Accelerating drift still fits in none: alarms come 12% to 18% later than that. This mean rate is only known after the alarm, so it explains, it does not predict.
- **"Mean drift per trial up to the alarm" is taken at the mean H,** not worked out per run.
- **Drift along y and z holds in 40 of 42 conditions.** The two that miss are fast drifts (noise / rho 0.1 and 0.2), where H is close to one or two whole trials. With equal noise on all axes this says little about the world. The runs with rendered pictures say more: 4.82 (x), 4.94 (y) and 5.19 (z) trials, against 4.90 by the law.
- **Tests no longer depend on the speed of the computer.** The two Layer 5 tests (`test_too_many_waiting_calls_are_refused_and_logged` and `test_cancelled_calls_finish_or_never_start`) hold the first call at the robot until the server has seen all calls, or all cancellations. Each passed 30 of 30 times in both modes, and again with 4 busy processes beside it.
- **Other tests with a time limit were changed too:** the delay tests use a clock that only the test moves, the CAN tests forbid waiting instead of timing it, the slow-body test counts the pieces sent, and the camera tests have long limits where frames do come. Limits that remain only end a test that hangs. The tests with the real SDK on a virtual bus still need its real threads and 0.25 s of waiting; three of them passed 30 of 30 times under load.

### Out of scope, known limits (not built)
- **A second program can drive the arm directly,** without checks or a log entry. BlindSpot only sees what goes through its gateway. On the real arm, access to the CAN bus must be limited by other means.
- **Physics findings (speed, current, temperature) stay log entries** and raise no alarm.
- **What counts as an attack and as normal work is unchanged,** so the limits of Layer 6 on both rates still apply.

## v0.2: missing-reading fix and code freeze

- **Frozen:** after this commit no more changes to the code are planned.
- **A missing reading is a trial without the robot's position, the camera's position or the robot's time stamp.** These are the fields that witness and policy decide with. Speeds, currents and temperatures only feed log entries, and the simulator never has them, so they do not count.
- **A position that did not settle in time, and a robot that could not be read, count too.** Both leave no position.
- **It is a medium risk at once:** pause, slow move to `home`, 10 new images. No alarm is made up for it, so the witness and its "blind" rule (3 of the last 5 trials without a position) are unchanged. A missing time stamp does not count there, so if only that is lost, and only at the trays, the arm is paused each time but not halted. A contract with `on_alarm: halt_and_notify` also gets the pause, since this is not an alarm.
- **After a missing reading all 10 images of the re-check must be complete.** "If the re-check also gets a missing reading, halt" was taken literally. After an alarm 8 of 10 are still enough, as before. A camera that loses single pictures will therefore halt an honest arm sometimes. How often is not known (UNVERIFIED[C12]).
- **Only trials are measured, as before.** A reading that is lost on the way to `home` shows in the next trial. Until then a gripper command and that one move can get through.
- **A passed re-check after a missing reading counts like any other:** the agent's next command is held once, and an alarm in the next measured trial halts.
- **Result, 100 runs per type with the seeds of Layer 9.1:** missing readings now halt after 1 trial in every run (before: 3), with 0 silent failures in 200 runs (before: 2 per run). Replay and stale stay at 1. In these runs the readings never come back, so nothing is said about readings that are lost now and then.
- **The new numbers are a last section of `metrics.md` and a last key in `metrics.json`.** Everything before is unchanged byte for byte, and a test compares the hashes. So the old section "Spoof type: missing" still shows the values from before the fix. The new section says so.
- **A full `python -m blindspot.metrics` writes the files anew,** with the new values in the old section and without the last one. Run `python -m blindspot.metrics.missing` after it to add that again.
- **Three older tests expected the old behaviour** (one missing measurement or time stamp is low risk; missing readings halt through the blind alarm). They were replaced. Two others only needed a camera that loses a single picture. Two tests of the real-arm mode (never run on an arm) now expect the halt in the first trial with a covered camera; such a run still counts as unusable, not as a detection. One test of a failed clear uses another fault.
- **Act 1b: NOT RUN.** `BLINDSPOT_LLM_API_KEY` is not set, so no API call was made and `proof/layer9.1/act1b.md` stays as it is.
