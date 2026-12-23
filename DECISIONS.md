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
