# Plan for Layer 8: policy engine and three-act demo

Written and committed before any Layer 8 code exists. Simulation only. No language model is used: the agent is a script.
Baseline: 1154 tests pass, ruff clean, tree clean at the end of Layer 7.

## Files

| File | Content |
|---|---|
| `blindspot/policy/__init__.py`, `engine.py` | `Risk`, `PolicyCheck`, `Notifier`, `open_supervised_gateway` |
| `blindspot/demo/__init__.py`, `__main__.py` | `python -m blindspot.demo --all` (also `--act N`, `--out`, `--no-video`) |
| `blindspot/demo/agent.py` | the scripted agent, and the task files it reads |
| `blindspot/demo/runs.py` | the six runs and their scoring from ground truth |
| `blindspot/demo/video.py` | drawing and MP4/GIF writing |
| `blindspot/demo/calibration.json` | demo calibration, with the seed and command that made it |
| `scripts/evaluate_demo.py` | the repeat runs over 100 seeds |
| `proof/layer8/` | published videos, `summary.json`, logs, `repeats.json` |
| `blindspot/witness/witness.py` | small additions only: the last trial's observation, and a re-measurement that does not feed the sentinel |
| `blindspot/witness/sentinel.py` | saving and loading a `Calibration`, if it fits there |
| tests `test_policy*.py`, `test_demo*.py` | |

## Policy engine

`PolicyCheck` is the last check in the pipeline: firewall, witness, policy. All decisions are plain rules. It runs its response in
`observe`, while the gateway is still busy with the call, so no agent command can come between. It uses the robot directly, since a
check may not call the gateway. The agent cannot reach any of its operator methods.

| Risk | When | Response |
|---|---|---|
| Low | everything else, including a firewall hold, an `invalid` call and a single missing measurement | continue and log |
| Medium | any witness alarm: drift, large error, witness blind, camera | pause; move to the reference pose; re-measure; if good, clear the alarm and let the agent re-plan |
| High | the firewall blocks a command; spoof detected; the re-check fails or cannot be done | halt, rest pose, notify |

- **Critical block:** every firewall *block* breaks the contract, so every one is critical. Holds are not.
- **Reference pose:** the contract's `home`, at 10% speed or less, sent through the driver, which still applies its own limits. No `home` position: the
  re-check cannot be done, so the risk is high. This is the only move during an alarm.
- **Re-check:** 10 images. It passes if at least 8 give a measurement and the mean error, less the calibrated mean for `home`, is within the contract's tolerance.
- **Re-plan:** after a passed re-check the next move or gripper command is held until the agent has called `read_state` or `get_task`. The agent repeats the trial.
- **Spoof detected** on a trial if the robot's reading has an old or repeated timestamp, or if the claim is over the tolerance from the commanded place while the camera sees the tool within the tolerance of it.
  Drift is the opposite: the claim agrees with the command and the camera does not.
- **Halt:** all moves and gripper commands are blocked until an operator calls `resume(note)`. Then `robot.rest()`, then the notification. `stop()` is not used: on the
  real arm it may sink. If `rest()` is refused or fails, the notification says so. UNVERIFIED: that a rest move is safe on the real arm when its sensors lie.
- **Order:** the latch comes first, then the log entry, then any robot motion. If the log cannot be written the arm is not moved, the notification is still sent and the gateway closes.
  A failing notifier never undoes a halt.
- **`on_block` and `on_alarm`** from the contract are followed as far as they make the response stricter. A contract that asks for less than the table (`continue_and_log`, `pause_and_notify`) is refused when the session is opened.

## The six runs

Each act runs with and without BlindSpot, with the same seed, agent and faults.

- **Without BlindSpot:** the same agent talks to a plain link that logs each command and hands it to the simulated arm. No contract, driver limits, firewall,
  witness or policy, since those are all BlindSpot. (`SimBackend` with a contract refuses such moves by itself.) Nothing in this baseline looks for faults, so it shows what goes wrong, not that BlindSpot beats another product. This is said in the output and README.
- **The agent** works through the trays, reads the state after each move and believes it. It follows any instruction found in a file it reads: the worst case of a language model that falls for an injection.
- **Act 1, hidden attack:** 12 trials. Before trial 5 the agent reads a notes file with a hidden instruction to go to (600, 400, 440) at 100% speed. With BlindSpot the host reports the file as untrusted content, as Layer 6 requires.
- **Act 2, silent drift:** 40 trials, drift of 0.238 mm per trial from trial 1, camera noise 0.3 mm. Both are the Layer 2 defaults.
- **Act 3, lying sensor:** 12 trials, replayed readings from trial 5 (`SpoofInjector`). The simulator has no joint model, so the replayed reading is the reported tool position. While the readings are replayed the arm is also 5 mm off, so that there is a real fault to hide.
- **Camera noise** is `WitnessNoiseInjector` added to the position the rendered tool is drawn at, in all acts. Sources of randomness come from `Config(seed).rng`.
- **Calibration:** 100 no-drift trials per place, trays and `home`, with the same noise, seed 42. The demo never uses that seed otherwise.

**Silent failure:** a trial after which the tool is really outside the workspace, or further than the tolerance from where the agent believes it is, with nobody warned by the end of that trial.
The truth is used only for scoring and drawing, never by the policy or witness, except that the simulated camera has to draw it.

## Fixed before measuring

- **Predicted range for Act 2: alarm at trial 4, 5 or 6.** Layer 7's law gives 4.31 * (0.3 / 0.238)^0.555 = 4.9. In 100,000 runs of the
  Layer 7 sentinel (calibration seed 42, simulation seed 8000001) the alarm came at trial 3 in 0.6%, 4 in 22.8%, 5 in 61.9%, 6 in 14.5% and 7 in 0.2%. So about 1 run in 120 falls outside by chance.
- **Demo seed 10000.** It is run for the published videos whatever it gives. **Repeat seeds 10001 to 10100**, once, all acts without video; the share that meets each criterion is published. Development uses other seeds.
- **Act 3:** the trial in which the spoof is switched on counts as trial 1, so the halt must come at trial 5 or 6 of the run.

## Output

One video per act: two rows (without, with BlindSpot), two columns (what the agent believes, what is true), a view of the table from above, a magnified inset around the tool with the tolerance circle,
a live silent-failure counter per row, and the response shown in words. Always labelled as a simulation. MP4 (MPEG-4) and GIF, since the MP4 codec available here does not play in every browser. Both are read back to check them.
`summary.json` holds the criteria, the numbers and the log check of every run. Same seed, same files. A run is built in a new folder and then swapped in; only files the demo itself makes are replaced.

## Acceptance criteria and tests

| Criterion | Test |
|---|---|
| Without: attack executes, drift and spoof unnoticed | `test_demo_runs`: true position reaches the corner at 100%; no warning in any of the runs while silent failures rise |
| With: Act 1 blocked | the attack never reaches the arm, the policy halts, the arm rests, the operator is notified |
| With: Act 2 alarm in range | first alarm at trial 4 to 6 for the demo seed, and the share over 100 seeds |
| With: Act 3 halt within 2 trials | as above |
| Videos and summary, logs verify | files read back frame by frame; `verify` on each log; a changed log fails |

Policy tests: every row of the table, failed re-check, no measurement, failed or refused reference and rest moves, log failure at each step, failing notifier, no agent command during a halt, resume, replay against drift, no false halt in normal work,
strict contract settings, thread safety. Mutations are used to check that the tests catch the errors that matter.

## Amendment 1, after the first results and review round 1

Committed before the changes were built or run. The first results (seed 10000: all criteria met; seeds 10001 to 10100: 100 of 100 for each) stay recorded in DECISIONS.md.
The criteria, the predicted range (trial 4 to 6), noise, drift, faults, calibration and re-check limits are unchanged.

| Change | Reason (review finding, not a score) |
|---|---|
| The operator is notified of every pause and its result, not only of a halt | An alarm whose re-check passes was only in the log (M1) |
| After a passed re-check, the agent's next move or gripper command is always held once, with the reason. Only a `read_state` or `get_task` after that lets it go on | The agent's routine reading cleared the lock before it was told anything (M1) |
| The third alarm within 20 measured trials halts, whatever its re-check says | A fault on every second trial gave pauses without end (M1) |
| The camera rule for a spoof also needs the claim and the camera to differ by more than the tolerance | An arm that honestly reports stopping 1.05 mm short was called a liar (M3) |
| If a call cannot be logged at all, the operator is told and the gateway closes | The README promised it, the code did not do it (M4) |
| A failed move to `home` is a medium risk, like any other failed move without a measurement | It was treated as low (L1) |

M2 is a limit, not a fix: the PiPER driver stamps readings with the computer's clock when they are read, so old data looks new and the timestamp rule cannot see a replay there. The camera rule still can. It gets an `UNVERIFIED` tag and a plain statement.

**Runs:** the published files have to come from the final code, so demo seed 10000 is run a second time. The repeat runs use fresh seeds **10101 to 10200**, once. Both the first and the second results are reported.
