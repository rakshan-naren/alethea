# Layer 3 report
Verdict: PASS WITH NOTES

Tests: 332 passed, 0 failed. Ruff: clean

Layer 3 gives the rest of BlindSpot one way to talk to a robot, with two interchangeable drivers ("backends"): `SimBackend` (simulated arm) and `PiperBackend` (real PiPER X, through AgileX's `piper_sdk` library over the CAN cable bus). All acceptance criteria are met, but nothing has run on a real arm.

## Acceptance criteria

| Criterion | Status | Evidence |
|---|---|---|
| One shared test suite passes on SimBackend and a mocked PiperBackend | MET | `tests/test_driver_contract.py` runs every test on both |
| - `read_state` shape | MET | `test_read_state_shape` |
| - move returns a Decision | MET | `test_move_in_contract_is_accepted` |
| - out-of-contract move refused | MET | `test_bad_coordinate_refused`, `test_layer2_attack_command_refused`. Removing the check made tests fail |
| - speed cap enforced | MET | `test_bad_speed_refused` and two cap tests. Removing the check made tests fail |
| - missing reading is None | MET | `test_missing_reading_is_none`. Trusting stale SDK data made tests fail |
| No test touches real CAN or hardware | MET | `tests/conftest.py` fails any test that opens a real bus. My own monitor of a full run saw 27 bus openings, all "virtual" (in memory), and no network sockets |
| Every UNVERIFIED assumption is in DECISIONS.md | MET | All 19 tags (P1-P19) are in both the code and DECISIONS.md. One further assumption deserves a tag: see "Deferred" |

| Build item | Status | Evidence |
|---|---|---|
| SimBackend with switchable fault injectors | MET | `set_injector_enabled`, `tests/test_sim_backend.py` |
| PiperBackend uses the real SDK API | MET | All 14 SDK methods used exist in the installed 0.6.2 source. Units and command codes I checked match its documentation |
| Importing never opens CAN; only `connect()` does | MET | Importing the drivers loaded neither `piper_sdk` nor `can` |
| Speed cap, workspace check, explicit `enable()`, disable/rest path, drop warning | MET | `piper_backend.py`; `test_nothing_happens_implicitly`, `test_docstring_warns_about_dropping` |
| Unavailable readings are None; zero current kept but flagged | MET | `test_zero_current_kept_raw_but_flagged_unreliable` |
| Every state reading is timestamped | MET | `test_state_units_and_timestamp`, `test_timestamp_follows_simulated_clock` |
| `make_robot`; piper without hardware fails fast | MET | Failed in under 0.1 ms on this machine with a clear message |

The spec names no scripts to run. I ran `make_robot("sim")` from connect to stop, and it behaved as specified.

## Key numbers
- 332 tests: 92 from before this layer (the count recorded in the plan) and 240 new.
- Default speed cap: 30%. The lower of the driver's cap and the task contract's limit applies. Faster requests are refused, not slowed down.
- `make_robot("piper")` failure time: 0.02-0.04 ms. It is this fast because Windows is rejected immediately. The Linux checks were tested only with a faked operating system.
- With CAN up but the arm silent, `connect()` gives up after 3 s by default.
- I broke 8 safety checks one at a time in a temporary copy. Tests caught all 8.
- No number looked tuned or contradicted the spec. This layer produces no experimental results.

## Things the user must know (max 5 bullets, plain language)
- **Nothing has been proven on a real arm.** The SDK never mentions the "PiPER X", only "Piper", so even basic compatibility is unconfirmed.
- **The arm may fall or sink.** It may drop when motor power is cut and may sink after `stop()`. The driver also sends that stop by itself if a move is only partly transmitted. Support the arm during first tests.
- **The real arm needs Linux and a measured tool length** (`tool_length_mm`). It will not connect from this Windows machine, and without the length every move is refused.
- **The first move is often limited to 10% speed.** This applies whenever the arm starts outside the workspace, as the simulator does by default. A 20% first move was refused in my run.
- **The simulator reports only tool position.** Joint angles, currents and temperatures are always None, because the simulation does not model them.

## Deferred / UNVERIFIED
UNVERIFIED means "cannot be confirmed without the arm". The full list, P1-P19, is in DECISIONS.md. The most important:
- P1: the SDK works with the PiPER X.
- P2, P3: the workspace coordinates and tool geometry match the real arm.
- P4, P5, P17: moves follow a straight line, one send is enough, and a mode change alone causes no motion.
- P9, P10, P13: the rest pose is safe, and how the arm behaves on power cut and stop.
- P15, P18: the rest of the arm clears the table and itself. The driver checks only the tool tip and the last joint.

Not tagged, and should be: that the real arm obeys the speed percentage in straight-line moves, and what 30% means in mm/s. The SDK documents the field, but the speed cap depends on it.

Other open points:
- The cap can be raised up to 100% through `speed_cap_pct`, but never above the contract's limit.
- Target names, trial counts and command sources are not checked here. That is Layer 6.
- The work is uncommitted, and the status table in CLAUDE.md still says "Not started".

## What the next layer needs
- Layer 4 (black-box log) can record the `Command`, `Decision` and `RobotState` objects. It must keep None as None and keep the validity flags.
- "CONTINUE" from the real driver means "sent", not "arrived". The log should not record it as completed.
- "HALT" reasons start with "refused:" (command not sent) or "failed:" (trouble while sending or waiting). Log the full reason.
- Simulator timestamps are step counts, while real ones are clock time. The log needs its own timestamp.
- For Layer 8: both drivers block the attack move, so the "without BlindSpot" demo cannot use `SimBackend` with the normal contract. DECISIONS.md gives two options.

## After verification
Added by the build session, not the verifier: the missing speed tag is now P20 in the code and DECISIONS.md (comment and documentation only). Tests and ruff were re-run before committing.
