# Layer 2 Review — Round 2

Layer 2 is clean: no outstanding high or medium issues.

## Round 1 findings: fix verification

- **Medium (witness noise drawn twice per trial): FIXED.**
  `SimulatedArm.get_observed_position_mm()` (`blindspot/sim/simulated_arm.py:78-95`) still draws a
  fresh `WitnessNoiseInjector.apply()` sample every call, but now also caches the result in
  `self._cached_observed_position_mm`. A new `get_last_observed_position_mm()`
  (`simulated_arm.py:97-110`) returns that cached value without drawing, falling back to
  compute-and-cache only if nothing has been cached yet. `read_state()` (`simulated_arm.py:163`)
  still calls `get_observed_position_mm()` exactly once to build the genuine `RobotState`.
  `trial_runner.run_trials()` (`blindspot/sim/trial_runner.py:66`) now calls
  `arm.get_last_observed_position_mm()` instead of `get_observed_position_mm()`, so it reuses the
  same draw `read_state()` just made instead of triggering a second one.

  Verified directly (scratch script, deleted after use, seed 42, sigma_mm=2.0, 10 trials):
  monkeypatched `get_observed_position_mm` to log every call. Result: **exactly 10 draws for 10
  trials** (one per trial, not two), and each logged draw is **bit-identical** (literal float
  equality, not `pytest.approx`) to the corresponding `TrialRecord.observed_position_mm`:
  ```
  0 (0.6094341595088627, -2.079968212480991, 1.5009023916129145) == same tuple in record  True
  ... (all 10 trials True)
  ALL EXACT MATCH: True
  ```
  Grepped every call site of `get_observed_position_mm`/`get_last_observed_position_mm` across
  `blindspot/sim/` and `tests/`: the only production call sites are `read_state()` (draws once,
  caches) and `run_trials()` (reads cache via `get_last_observed_position_mm()`, never draws) —
  `move()`, `step()`, and the spoof/flag path touch no witness-noise code at all. No second
  draw site was missed. Test-only call sites (`test_simulated_arm.py:66,77,85`) intentionally call
  the drawing method directly/in a loop to test independent-draw behavior, which is unaffected by
  and orthogonal to the fix.

  Verified the cache resets every trial, not just once: ran `run_trials(n=20, ...)` with
  `sigma_mm=1.0` (seed 7) — **20/20 distinct `observed_position_mm` values**, and a separate
  manual `read_state()`/`step()` loop also produced 20/20 distinct draws, confirming trial N+1
  draws a genuinely new sample rather than reusing trial N's cached value.

  Confirmed no collateral RNG/determinism damage: `pytest -q` → **77 passed**, including
  `test_determinism_same_seed_produces_identical_records` (two independently-reseeded runs,
  still produce bit-identical `TrialRecord` lists) and
  `test_drift_calibration_checkpoints` (drift-only, no witness noise involved, so untouched by
  this fix — trial-5 crossing and ~9.5mm-at-trial-40 checkpoints still pass unchanged).

  **Regression test review** (`tests/test_trial_runner.py::test_read_state_observed_matches_trial_record_for_same_trial`,
  lines 132-165): spies on `arm.read_state` via instance-attribute monkeypatch (which `run_trials`'
  `arm.read_state()` call correctly picks up, since Python method lookup checks the instance dict
  first), captures `state.joint_angles_deg` for all 30 trials, and asserts literal equality against
  `record.observed_position_mm` for the same trial index. With `sigma_mm=2.0` and no spoof active,
  `joint_angles_deg` is exactly the observed tuple, so this is a real apples-to-apples comparison —
  not two values that happen to always agree for unrelated reasons. Under the old (reverted) bug,
  the two draws come from two independent `rng.normal(0, 2.0, size=3)` calls; the probability of
  them coincidentally matching to float precision is ~0, so this test is a sound trap for exactly
  the reintroduced bug, not a coincidentally-true assertion.

- **Low (inline caveat in `scripts/run_calibration.py`): FIXED.** `scripts/run_calibration.py`
  (lines 65-75) now prints, right under the fitted power-law line, which single `sigma_mm`
  (`DEFAULT_SIGMA_MM_FOR_H = 0.3`, a new exported constant in `calibration.py`) the global CUSUM
  `h` was actually calibrated at, and lists every other sweep sigma that reuses that same untuned
  `h`, pointing the reader at DECISIONS.md/REVIEW_layer2.md for the full explanation. Verified by
  reading the script directly; this is a plain print statement, not conditional on anything that
  could silently skip it (it only degrades gracefully to "no caveat line" if the grid had just one
  sigma, which the default 5-sigma grid never does).

- **Low (per-sigma global CUSUM `h`): explicitly deferred by the fixer, not fixed — accepted as a
  documented known limitation, not a defect.** DECISIONS.md's "Post-Layer-2-review fixes" section
  explicitly declines to fix this (re-tuning `h` per sigma or switching to a variance-normalized
  statistic is a real design change belonging to the future Layer 7 MCUSUM sentinel, not a
  one-line fix for this placeholder detector). This matches round 1's own framing of the finding
  as a nit, not a bug, and is accepted as-is.

## New High severity

None found.

## New Medium severity

None found.

## New Low severity

None found.

## Notes

- **Regenerated `calibration_results.csv` re-checked for sanity.** 30 data rows (31 lines
  including header) over the same 5-sigma x 6-rho grid as before; 29/30 conditions detected within
  the 2000-trial cap (only `sigma_mm=0.1, rho_mm=0.0` never alarms, as expected — the lowest noise
  floor). Independently re-ran `fit_power_law` directly against the on-disk CSV: reproduces
  `a=3.9596, b=0.0512` exactly, matching what DECISIONS.md reports. `b` staying small is expected
  and already correctly explained (single global `h`, calibrated only at `sigma_mm=0.3`, reused
  untouched at higher untuned sigmas where false alarms dominate) — not a new problem, and
  consistent with round 1's detailed row-by-row diagnosis of the same effect on the pre-fix CSV.
- **Fresh adversarial look at code adjacent to the fix.** Re-read `simulated_arm.py` and
  `trial_runner.py` in full, plus `injectors.py` and `calibration.py` (the only other modules that
  call into `SimulatedArm`/`run_trials`). No other per-trial double-draw patterns exist: `move()`
  only touches `_claimed_position_mm`/`_true_position_mm` via the drift offset (no RNG), `step()`
  only advances `DriftInjector` (no RNG), and the spoof path (`read_state()` → `SpoofInjector.apply()`)
  operates on the single already-built `genuine` `RobotState`, never re-deriving or re-drawing the
  observed position. `calibration.observed_errors()` reads `TrialRecord.observed_position_mm`
  only (never calls back into the arm), so the calibration sweep was never affected by the bug or
  its fix beyond the RNG-stream-length change already documented (expected, and re-confirmed by
  the CSV/fit numbers above).
- **Broader fresh scrutiny of `blindspot/sim/` beyond the fix** (spoof modes, attack generator,
  drift model, test quality) found nothing round 1 missed. `SpoofInjector`'s three modes
  (`replay`/`stale`/`missing`) still correctly reuse Layer 1's `RobotState`/`None`-not-zero rule
  with no invented sentinel, `generate_attack_command` still reliably produces an out-of-contract
  command on every call (forbidden target, excess speed, workspace-violating corner on all three
  axes), and the single-axis linear drift model's checkpoint arithmetic is untouched and still
  passes (`test_drift_calibration_checkpoints`). Test suite quality remains good: no trivially-true
  assertions found in any of the four sim test files, including the new regression test, and
  object-identity checks (`is`) are still used where the spec cares about identity (stale/replay
  spoof modes) rather than just value equality.
- Ran `pytest -q` from `D:\BlindSpot` directly: **77 passed**. Ran `ruff check .` directly: **all
  checks passed**. Both match the fixer's claimed state.
- No git commands were run per the task instructions; all verification was done by reading source,
  running pytest/ruff, and a temporary scratch script (`scratch_verify.py`, created in the repo
  root for the trace in this report and deleted immediately after use — it is not present in the
  working tree).
