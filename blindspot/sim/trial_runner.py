"""Layer 2 trial runner.

Runs `n` trials against a `SimulatedArm` and produces a list of
`TrialRecord`s (the Layer 1 dataclass, unmodified).

Exact semantics (see DECISIONS.md for the full reasoning):

- Each trial first *reads* the arm's current claimed/true/observed
  positions (and, via `read_state()`, drives the spoof injector's
  bookkeeping and flag for this trial) and records a `TrialRecord`, THEN
  advances the arm by one step (`arm.step()`), which is what the drift
  injector (if any) uses to push true position further from claimed.
  Trial 0 is therefore recorded *before* any drift step has been applied.
- Witness noise is drawn exactly ONCE per trial, inside `read_state()`'s
  call to `get_observed_position_mm()`. `TrialRecord.observed_position_mm`
  is then populated from `arm.get_last_observed_position_mm()` -- the
  CACHED result of that same draw -- rather than calling
  `get_observed_position_mm()` again, which would silently draw a second,
  different noise sample for the same trial (see DECISIONS.md). This keeps
  "the observed reading for trial i" a single well-defined value that
  `read_state()`'s genuine `RobotState` and `TrialRecord.observed_position_mm`
  always agree on.
- `TrialRecord.error_mm` holds the TRUE error:
  ``distance(true_position_mm, claimed_position_mm)``. This is what the
  drift-calibration checkpoints in DECISIONS.md / `test_trial_runner.py`
  reference.
- The "believed" error (what the claimed channel alone would say) is NOT
  a separate stored field -- `TrialRecord` is a Layer 1 dataclass and is
  not modified here. It is derivable from the fact that, in a pure
  drift-only run (no `move()` calls in between), `claimed_position_mm` is
  identical across every returned record -- i.e. the claimed-vs-claimed
  distance is always exactly 0, by construction, never touched by drift.
- `flags` gets the spoof flag (e.g. `"missing_reading"`, `"stale_reading"`,
  `"replayed"`) for trials where the arm's spoof injector fired, else an
  empty list.
"""

from __future__ import annotations

from blindspot.core.models import TrialRecord
from blindspot.sim.simulated_arm import SimulatedArm


def _distance(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b, strict=True)) ** 0.5


def run_trials(n: int, arm: SimulatedArm) -> list[TrialRecord]:
    """Run `n` trials against `arm`, returning one `TrialRecord` per trial."""
    if n < 0:
        raise ValueError(f"run_trials: n must be >= 0, got {n}")

    records: list[TrialRecord] = []
    for i in range(n):
        arm.read_state()  # drives spoof bookkeeping/flag for this trial
        flag = arm.consume_last_flag()

        claimed = arm.get_claimed_position_mm()
        true = arm.get_true_position_mm()
        # Reuse the SAME observed reading that read_state() just drew above
        # (cached by get_observed_position_mm()) instead of drawing a fresh
        # one -- see module docstring and DECISIONS.md.
        observed = arm.get_last_observed_position_mm()
        error_mm = _distance(true, claimed)

        records.append(
            TrialRecord(
                trial_index=i,
                claimed_position_mm=claimed,
                true_position_mm=true,
                observed_position_mm=observed,
                error_mm=error_mm,
                flags=[flag] if flag else [],
            )
        )
        arm.step()

    return records
