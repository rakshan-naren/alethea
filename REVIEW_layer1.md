# Layer 1 Review — Round 2

Layer 1 is clean: no outstanding high or medium issues.

All round-1 Medium and Low findings were fixed correctly, with genuine
(non-trivial) tests added for each. A fresh adversarial pass over the whole
`blindspot/core/` tree and `tests/` turned up two small new Low-severity
coercion gaps in `contract.py` (infinite `tolerance_mm` and infinite
workspace bounds), analogous in spirit to the NaN gap fixed in round 1, but
nothing above Low. `pytest -q` passes (35 tests) and `ruff check .` is clean.

## Round 1 findings: fix verification

- **Medium: booleans silently coerce to valid-looking floats in
  `workspace_mm`, `max_speed_pct`, `tolerance_mm`.** FIXED. Verified by
  reading `blindspot/core/contract.py`:
  - `_parse_axis` (lines 94-99) now loops over `(lo, hi)` and raises
    `ContractValidationError` if either is `isinstance(val, bool)`, before
    the `float(...)` coercion.
  - `max_speed_pct` (lines 142-146) and `tolerance_mm` (lines 179-183) each
    get the same `isinstance(x, bool)` guard immediately before their
    `float(...)` coercion.
  - Live-verified: `max_speed_pct: true`, `tolerance_mm: true`, and
    `workspace_mm.x: [true, 450]` all now raise `ContractValidationError`
    naming the correct field (confirmed via direct script execution, not
    just reading the code).
  - Tests added and genuine: `test_bad_max_speed_pct_boolean_rejected`,
    `test_bad_tolerance_mm_boolean_rejected`,
    `test_bad_workspace_bound_boolean_rejected`,
    `test_trials_boolean_rejected` (`tests/test_contract.py` lines
    134-165) each construct a contract with a YAML `true` in the target
    field and assert `ContractValidationError` is raised with the field
    name in the message — these fail against the pre-fix code and pass
    now, not trivially-true assertions.

- **Low: `allowed_targets` duplicates accepted silently.** FIXED.
  `_validate` (lines 167-170) now raises if
  `len(set(allowed_targets)) != len(allowed_targets)`, after the
  non-empty/all-strings checks (correct ordering — duplicate check only
  runs once every element is already confirmed to be a hashable string, so
  it can't itself throw on an unhashable element). Test
  `test_duplicate_allowed_targets_rejected` (line 168) verifies
  `["home", "home", "tray_A1"]` is rejected. Live-verified as well.

- **Low: `workspace_mm` axis bounds accept NaN without raising.** FIXED.
  `_parse_axis` (lines 109-113) now checks `math.isnan(lo) or
  math.isnan(hi)` and raises before the `lo >= hi` comparison. Test
  `test_nan_workspace_bound_rejected` (line 176) verifies `[nan, 450]` is
  rejected. Live-verified: `workspace_mm.x: [.nan, .nan]` now raises.

- **Low: test coverage gaps (boolean trials/other fields, duplicates, NaN
  untested).** FIXED — all four new tests listed above close these gaps.
  Test quality is good: each asserts `pytest.raises(ContractValidationError,
  match=<field name>)`, which would fail if the fix regressed, not just
  "does not crash."

## New High severity

(none)

## New Medium severity

(none)

## New Low severity

- **`tolerance_mm: .inf` is silently accepted.** `_validate`'s tolerance
  check is `if not (tolerance_mm > 0): raise ...` (line 190). `inf > 0` is
  `True`, so `not True` is `False` — the guard never fires. Live-verified:
  a contract with `tolerance_mm: .inf` loads successfully as
  `tolerance_mm == inf`. This is the same class of bug as the NaN bound
  gap fixed in round 1 (a non-finite float slipping through a
  one-sided/chained numeric comparison), just for `+inf` instead of `NaN`,
  and on a different field. An infinite position tolerance is physically
  meaningless (it would make every observed position "within tolerance")
  and is exactly the kind of landmine round 1 flagged for the NaN case —
  a later layer building a tolerance check on top of this value would
  silently accept everything. Fix direction: add an explicit
  `math.isfinite(tolerance_mm)` check (or equivalently reject
  `math.isinf`), mirroring the NaN fix already applied to workspace
  bounds.

- **Workspace axis bounds accept `-inf`/`inf`.** `_parse_axis`'s only
  checks after coercion are `math.isnan(...)` and `lo >= hi` (lines
  109-118); neither rejects infinite finite-looking bounds. Live-verified:
  `workspace_mm.x: [-.inf, .inf]` loads successfully as
  `workspace_mm.x == (-inf, inf)`, i.e. an "unbounded" workspace silently
  passes validation. (Note: `max_speed_pct`'s `0 < x <= 100` check *does*
  correctly reject `+inf`, since `inf <= 100` is `False` — this gap is
  specific to the workspace-bounds and tolerance paths, which use
  one-sided/open comparisons rather than a bounded range.) Same fix
  direction as above: reject non-finite `lo`/`hi` alongside the existing
  NaN check, e.g. `if not (math.isfinite(lo) and math.isfinite(hi)):
  raise ...` (which also subsumes the existing NaN check, since
  `math.isfinite` is `False` for both NaN and infinities).

- **No test exercises infinite `tolerance_mm` or infinite workspace
  bounds.** Consistent with the two gaps above — untested paths, not just
  implementation gaps. Would be caught immediately by a parallel test to
  the existing NaN test (e.g. `test_nan_workspace_bound_rejected` plus a
  sibling `test_infinite_workspace_bound_rejected` /
  `test_infinite_tolerance_mm_rejected`).

## Notes

- `models.py`: re-reviewed `RobotState.__post_init__` (lines 68-98) —
  length-consistency check runs before the `zip(..., strict=True)` loop,
  so `strict=True` can never itself raise (lengths are already guaranteed
  equal by that point); the None-vs-valid-flag contradiction check is
  sound and per-field. `Command`, `RobotState`, `TrialRecord`, `Decision`
  are all genuinely frozen (`FrozenInstanceError` verified by tests for
  all four). `TrialRecord.flags` default-factory-list-per-instance
  verified (`rec.flags is not rec2.flags`), no shared-mutable-default bug.
  No new issues found here.
- `config.py`: re-confirmed single shared RNG — `grep` across
  `blindspot/` for `numpy.random`/`import random` outside `config.py`
  found zero matches. `setup_logging()` idempotency test clears handlers
  first and asserts handler count is stable across two calls — genuine,
  not trivially true. No new issues found here.
- `robot.py`: re-confirmed `Robot` is a true abstract interface — exactly
  three abstractmethods (`read_state`, `move`, `gripper`), no
  implementation bodies beyond `raise NotImplementedError` placeholders
  that are unreachable through the ABC machinery, direct instantiation
  raises `TypeError` (test-verified), and a minimal concrete subclass
  implementing all three works correctly. No new issues found here.
- `allowed_targets` non-string-element handling was re-checked as an
  adversarial case explicitly called out by the task brief: a list like
  `["home", 123, "tray_A1"]` is correctly rejected by the existing
  `all(isinstance(t, str) and t.strip() for t in allowed_targets)` check
  (live-verified) — this was already covered by round 1's validator logic,
  just not explicitly re-tested here since no bug was found.
- `trials: 500.0` (a float where an int is expected) was re-checked as
  another adversarial case called out by the task brief: correctly
  rejected, since `isinstance(500.0, int)` is `False` (live-verified,
  message: "must be a positive integer, got: 500.0"). No gap here.
- `pytest -q` run from `D:\BlindSpot`: 35 passed, 0 failed (up from 29 in
  round 1, consistent with the 6 new contract tests referenced in
  DECISIONS.md's fix log — actually 7 new tests counted in the diff, net
  +6 after accounting for test file growth; exact count not critical,
  what matters is all pass).
- `ruff check .` run from `D:\BlindSpot`: all checks passed, 0 violations.
- Shipped `contracts/place_samples.yaml` re-verified unchanged and still
  exactly matching spec (task `place-samples`; workspace x[150,450]
  y[-200,200] z[20,300]; `max_speed_pct: 30`; 12 `tray_A1..tray_A12` +
  `home` = 13 targets; `trials: 500`; `tolerance_mm: 1.0`; `on_block:
  halt_and_notify`; `on_alarm: pause_and_recheck`) — the round-1 fixes
  did not touch this file and it still loads and passes validation
  cleanly.
- DECISIONS.md's three "Post-Layer-1-review fix" entries accurately
  describe the code as it now stands; no discrepancy found between the
  documented fix and the actual diff.
