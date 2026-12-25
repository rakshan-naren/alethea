# Plan: Layer 3, driver interface

Baseline before starting: 92 tests passed, ruff clean, git clean at `145a7fd`.
SDK read: `piper_sdk` 0.6.2 (installed source, `C_PiperInterface_V2`), `python-can` 4.7.0.

## Files

| File | Change |
|---|---|
| `blindspot/core/models.py` | Add optional `tool_xyz_mm` / `tool_xyz_valid` to the end of `RobotState`, default `None`/`False` |
| `blindspot/drivers/__init__.py` | Exports; must not import `piper_sdk` |
| `blindspot/drivers/base.py` | `DriverBackend(Robot)`: connect / disconnect / enable / disable / rest / stop, errors, shared command checks |
| `blindspot/drivers/sim_backend.py` | `SimBackend` around `SimulatedArm` |
| `blindspot/drivers/piper_backend.py` | `PiperBackend` around `C_PiperInterface_V2` |
| `blindspot/drivers/factory.py` | `make_robot(backend, ...)` |
| `pyproject.toml` | `piper` extra: `piper_sdk==0.6.2`, `python-can>=4,<5`, `typing_extensions` |
| `tests/test_driver_contract.py` | Shared behavioural suite, both backends |
| `tests/test_piper_backend.py`, `tests/test_sim_backend.py`, `tests/test_make_robot.py` | Backend-specific |
| `tests/test_piper_sdk_virtual_bus.py` | Real SDK code on python-can's in-process `virtual` bus |

## What the SDK source shows, and what we do about it

1. Getters return live objects whose fields start at 0, with `time_stamp == 0` until a frame
   arrives. Joints arrive in pairs (12, 34, 56) under one timestamp, so a missing pair reads as
   0 degrees with a valid timestamp (confirmed on a virtual bus). A reading is used only if
   `time_stamp > 0`, its age is under a limit, and `Hz > 0` (the SDK's `Hz` is 0 if any pair is
   missing). Otherwise it is `None`.
2. Per-motor `can_id` is 0 until that motor reports: this is the presence marker for each motor.
3. Default `arm_status` is 0, which means NORMAL. No status frame means refuse, not "normal".
4. Send failures are only logged and commands return `None`. We record the status returned by
   `GetCanBus().SendCanMessage` and refuse to report success unless every frame was sent.
5. `ConnectPort` swallows bus-open errors. `connect()` therefore also waits, with a timeout, for
   feedback newer than anything cached before the call. Instances are cached per CAN name.
6. `EnablePiper` / `DisablePiper` report the state from before the call, so poll with a timeout.
7. `ResetPiper` cuts motor power and the arm falls. It is never called.
8. The docs say 1.5 kg joint motors have no bus current sensing and always send 0. Raw 0 stays 0.0
   with `current_valid=False`. A motor that never reported is `None`.

## Design choices

- Refused moves return `Decision(HALT, "refused: ...")`, and nothing is sent. Speed over the cap is
  refused, not clamped, so the agent's request is never silently altered. The effective cap is
  min(driver cap, contract cap), with a default driver cap of 30%.
- Non-finite, non-numeric or bool values are refused. No contract loaded means every move is refused.
- `allowed_targets` and trial count are left to the Layer 6 firewall.
- Moves use MOVE L (straight line). The workspace is a convex box, so a straight path between two
  points inside it stays inside. MOVE P gives no such guarantee.
- The contract has no orientation, so the current measured one is held. No fresh pose means refuse.
- A move returns once the command is sent. The reason says arrival is not confirmed.
- `SimBackend.read_state` reports the *claimed* position (then the spoof injector), not the
  camera-like observed one. Otherwise drift would show up in the driver's own report.
- `SimBackend` has no kinematics, currents or temperatures, so these are `None`, not placeholders.
- `make_robot("piper")` checks that the CAN interface exists without opening it, then returns an
  unconnected backend. `connect()` is the only thing that opens CAN.

## How each criterion is tested

| Criterion | Test |
|---|---|
| Shared suite on both backends | `test_driver_contract.py`, parametrized over sim and a mocked piper |
| read_state shape / Decision / out-of-contract / speed cap / missing is None | One or more shared tests each |
| Mock matches the real SDK | Compare the fake's method signatures with the installed class |
| No real CAN | Autouse guard fails any `can.Bus` open that is not `virtual` |
| Import opens nothing | Subprocess import, then check that `piper_sdk` and `can` are not loaded |
| Fail fast without hardware | `make_robot("piper")` raises within a time bound; silent bus makes `connect()` time out |
| UNVERIFIED items listed | Test that every UNVERIFIED tag in the driver is also in `DECISIONS.md` |
