Calibration change is clean: no outstanding high or medium issues.

# Review round 2: per-sigma CUSUM calibration change

Scope: the uncommitted diff (`blindspot/sim/calibration.py`, `blindspot/sim/injectors.py`,
`scripts/run_calibration.py`, `tests/test_calibration.py`, `calibration_results.csv`, `DECISIONS.md`,
`README.md`) and the untracked `calibration_thresholds.csv` and `calibration_seed_spread.csv`.

What I checked myself:
- `python scripts/run_calibration.py` writes `calibration_results.csv` with sha256 `5d423e5f...780f2`
  and `calibration_thresholds.csv` with sha256 `9dd6ad14...c5b1`. Both match the expected hashes and
  are byte-identical to the files that were already there. The output reports a=5.4029, b=0.4790,
  R^2=0.8815, n=28. It also reports 28 true detections, 2 drift false alarms, 5/5 controls and 7/35
  rows in total, and the false-alarms-included fit 5.4399/0.4843/0.8843 (n=30). The run took 27.6 s
  on this machine.
- `calibration_seed_spread.csv` was not modified by the headline run, as intended (sha256 unchanged).
- `python -m pytest -q`: 92 passed. `python -m ruff check .`: all checks passed.
- Scratch scripts lived only in the session scratchpad, outside the repo.

## Round 1 verification

| Finding | Status | Evidence |
|---|---|---|
| M1: b from a single seed, and seed 42 is a low outlier | **FIXED** | `run_pipeline` and `--seed-spread N` added. The 20-seed CSV (42..61) is present. I recomputed its stats: a min 5.0319, median 5.3524, mean 5.3071, max 5.6243; b min 0.4714, median 0.5701, mean 0.5609, max 0.5995; R^2 0.8815 to 0.9633 (median 0.9456); n 28 to 30; drift false alarms 0 to 2 (median 1); 0 undetected. These match DECISIONS.md and README exactly. The claims "seed 42 has the lowest R^2 and the second-lowest b; only seed 59 is lower; the other 18 lie in 0.538 to 0.600" are all correct. The "lower than 0.59" claim is gone; it now appears only in the post-review note that records its removal. |
| L1: wrong statistical justification in the two-sigma test | **FIXED** | The comment now uses sd ~9.1, Poisson plus h-estimation error, and the bounds are [13, 67] = 40 +/- 3*9.1. That bound is justified by the round-1 measurement over 300 cases. The current seeded values are 37 (sigma=0.1) and 61 (sigma=1.0), so they pass. 61 sits about 2.3 sd high, so there is less margin above than below. That only matters if the seed or the draw order changes. |
| L2: off-by-one test did not test the fix | **FIXED** | k=0, h=0 forces an alarm at index 0, and the test asserts `trials_to_detection == 1` and `twin_alarm_trial == 1`. The old 0-based code would return 0 and fail. |
| L3: reset test would pass without the reset | **FIXED** | It now asserts exact counts: `[3]*3` -> 1 and `[3]*4` -> 2. I traced the no-reset version by hand and it gives 2 and 3, so the test would fail on that bug. |
| L4: stale k=0.5 rationale | **FIXED** | The `injectors.py` comment was rewritten. The DECISIONS.md `DEFAULT_SIGMA_MM` reason (b) and the `DEFAULT_K`, `DEFAULT_H`, grid, cap, fit, old-result and old-review entries all carry `[Superseded by ...]` markers. The marker inside the `DEFAULT_SIGMA_MM` sentence is placed awkwardly but reads correctly. |
| L5: `max(1, round(n*rate))` silently raises the rate | **PARTIALLY** | `n_trials * target_rate < 1` now raises a ValueError, and a test covers n=100 and n=499. Two problems remain. For 1 <= n*rate < ~20 the result is still silently coarse; for example n=749 calibrates to 1 alarm, an effective 1/749. `round` is still banker's rounding (n=750 -> 2). The shipped n=50 000 is unaffected. Residual is Low. |
| L6: CSV booleans read back as strings | **NOT FIXED (accepted)** | Documented in DECISIONS.md as a known trap. No caller reads the CSV back. This is acceptable for a Low. |

### `run_pipeline` RNG behaviour (task item 2)

- **Held-out streams are drawn even when the check is skipped.** With `check_holdout=False` the loop
  still calls `child_rng(rng)` once per sigma, in the same order: all calibration streams, then all
  held-out streams, then the sweep. The draw order is therefore identical to `check_holdout=True`.
- **The test guards it.** I wrote a mutant that skips the held-out draws. Its sweep rows differ from
  the headline rows on `SMALL_GRID` (`False` equality), so
  `test_run_pipeline_sweep_is_independent_of_holdout_check` would catch a regression.
- **Seed 42 reproduces the headline exactly.** `run_pipeline(42, check_holdout=False).rows` equals
  the headline `calibration_results.csv` field by field (35/35 rows). The fitted a, b and R^2 match
  the spread CSV's seed-42 row to full `repr` precision.
- **Spread runs do not depend on order.** I ran seeds 59, 42 and 50 in that non-sequential order in
  one process. All three reproduced their CSV rows bit-exactly.
- **No stray RNG or global state.** `run_pipeline` starts with `set_seed(seed)`. Every random draw
  comes either from that generator or from `Config(seed=...)` children seeded from it.
  `DriftInjector` stores `get_rng()` but never draws from it. `WitnessNoiseInjector` always gets an
  explicit child generator in this module. `SimulatedArm` and `run_trials` draw nothing themselves.
  There is no `np.random` or `random` module usage, and no cached state survives between calls.

## New High

None.

## New Medium

None.

## New Low

**N1. "Roughly consistent with 0.59" leans slightly toward the reference.** DECISIONS.md says that
across seeds "b is roughly consistent with 0.59 and seed 42 is a low draw". The second half is right.
The first half is generous:
- 17 of the 20 seeds give b < 0.59.
- The median is 0.570 and the mean is 0.561.
- The cross-seed sd is 0.033, so the standard error of the mean over 20 seeds is about 0.0074, and
  0.59 is about 3.9 SE above the mean.

A more neutral wording would be: "across seeds b is about 0.56 to 0.57, somewhat below 0.59; seed 42
is a low draw." None of this is tuning. The numbers are reported in full, and every parameter was
fixed beforehand. It is a matter of interpretive wording only.

**N2. `argparse` description is empty.** `scripts/run_calibration.py:193` uses
`__doc__.splitlines()[1]`, which is the blank line after the docstring's first line, so `--help`
shows no description. Index `[0]` was probably meant. This is cosmetic.

**N3. Runtime claims are machine-dependent and are low here.** DECISIONS.md says the "full script
runs in ~12 s". Here it took 27.6 s (16.3 s in round 1). By the same scaling, README's "about 3
minutes" for `--seed-spread 20` would be roughly 4 to 5 minutes here, at about 12 to 15 s per seed.
Consider saying "on the author's machine" or giving a range.

**N4. Two weak but harmless tests.** In `test_trials_to_detection_flags_no_drift_alarm_as_false_alarm`,
for rho=0 the twin is the run itself (`twin_idx = alarm_idx`). `false_alarm` is therefore true by
construction once `detected` is true. The test pins the rho=0 branch but cannot catch an attribution
bug in drift rows. The `run_sweep` test's `if rho == 0 and detected: assert false_alarm` is similar.
Neither test is wrong; they are just not strong guards.

## Notes

1. **The L1 bounds [13, 67] are justified.** They come from the measured sd (9.1 over 300
   seed x sigma cases), not from Poisson-only reasoning. The round-1 failing case (18 alarms) now
   falls inside the bounds.
2. **The other new or rewritten tests are real.**
   - `test_fit_power_law_recovers_exact_synthetic_parameters` checks a, b, R^2=1 and n.
   - `test_fit_power_law_excludes_false_alarms_unless_asked` checks that n goes from 6 to 7.
   - `test_trials_to_detection_rejects_threshold_from_other_sigma` and
     `test_run_sweep_requires_threshold_for_every_sigma` check the guards.
   - The two-sigma test checks k and h scale more than 5x across a 10x sigma range, and that the old
     global k/h gives a rate above 1/50 at sigma=1.0.

   None of these is trivially true.
3. **DECISIONS.md is internally consistent.**
   - The per-sigma threshold table, held-out counts, sweep counts, fits and seed-spread figures
     match the script output and the CSVs.
   - The earlier test-bounds text ("[1/1000, 1/250]") carries an explicit "since revised to [13, 67]"
     note.
   - "It was 0.05 under the global threshold" refers to the later 0.0512 result. That is consistent,
     because the original 0.0074 entry is marked superseded.
4. **Nothing was tuned toward 3.8/0.59.** k uses the 0.5-sd textbook reference, the target is 1/500,
   the cap is 2000, there are 50 000 calibration trials and the seed is the project default. The seed
   spread is a fixed contiguous range (42..61), not a selection. The headline stays at seed 42 even
   though that seed is among the furthest from 0.59.
5. **The user's requirements are met.**
   - k and h are calibrated per sigma on no-drift data at that sigma, and no global threshold remains.
   - There are 35 conditions (30 with drift), which meets the >= 29 requirement.
   - a, b and R^2 are reported, and so are the 7/35 rows that ended in a false alarm.
   - The two-sigma false-alarm test is present, and DECISIONS.md is updated.
