# BlindSpot

BlindSpot is a security/truth layer that sits between an AI agent and a robot arm
driver (target hardware: AgileX PiPER X). It is designed to catch the gap between
what an agent *claims* it did and what actually happened in the physical world, via
an intent firewall, a reality witness (camera vs. claimed state), a drift sentinel,
and a hash-chained audit log.

## Current scope: Layers 1-4 (Foundations, Simulation, Robot drivers, Black-box log)

This repository currently implements **Layers 1 to 4**. It still contains no
intent firewall, no reality witness and no drift sentinel (MCUSUM) -- those are later
layers. Nothing writes to the black-box log automatically yet.

### Layer 1 -- Foundations

- `blindspot/core/models.py` -- typed, immutable data models (`Command`,
  `RobotState`, `TrialRecord`, `Decision`/`DecisionType`).
- `blindspot/core/contract.py` -- the task-contract schema, a YAML loader, and a
  validator (`TaskContract`, `load_contract`, `ContractValidationError`).
- `blindspot/core/config.py` -- a single seeded `numpy.random.Generator` source
  (`get_rng`, `set_seed`) and idempotent logging setup (`setup_logging`).
- `blindspot/core/robot.py` -- the abstract `Robot` driver interface (implemented by
  the Layer 2 `SimulatedArm` and the Layer 3 backends).
- `contracts/place_samples.yaml` -- an example task contract.

### Layer 2 -- Simulation

- `blindspot/sim/simulated_arm.py` -- `SimulatedArm(Robot)`, a concrete `Robot`
  that tracks separate claimed/true/observed positions and consults optional
  fault injectors.
- `blindspot/sim/injectors.py` -- `DriftInjector` (silent true-position drift),
  `WitnessNoiseInjector` (camera-analog Gaussian noise), `SpoofInjector`
  (replay/stale/missing state-reporting attacks), and `generate_attack_command`
  (a contract-violating `Command` generator; generation only, no blocking logic).
- `blindspot/sim/trial_runner.py` -- `run_trials(n, arm)`, producing
  `TrialRecord`s.
- `blindspot/sim/calibration.py` + `scripts/run_calibration.py` -- a placeholder
  one-sided CUSUM drift detector (NOT the future MCUSUM sentinel) and a
  `(sigma_mm, rho_mm)` sweep that writes `calibration_results.csv` and fits a
  power law to the detection-time data.

### Layer 3 -- Robot drivers

**Nothing here has run on a real arm.** The PiPER backend is tested only against a fake
SDK and against the real `piper_sdk` code on an in-process virtual CAN bus. Every
assumption that needs hardware to confirm is tagged `UNVERIFIED[Pn]` in the code and
listed in `DECISIONS.md`.

- `blindspot/drivers/base.py` -- `DriverBackend(Robot)`: adds `connect`, `enable`,
  `disable`, `rest`, `stop` and `disconnect`, plus the checks both backends share.
- `blindspot/drivers/sim_backend.py` -- `SimBackend`, a driver around `SimulatedArm`
  with switchable fault injectors.
- `blindspot/drivers/piper_backend.py` -- `PiperBackend` for the AgileX PiPER X, using
  `piper_sdk` over SocketCAN (Linux only).
- `blindspot/drivers/factory.py` -- `make_robot("sim" | "piper", ...)`.

```python
from blindspot.core.contract import load_contract
from blindspot.drivers import make_robot

contract = load_contract("contracts/place_samples.yaml")
robot = make_robot("sim", contract=contract)
# Real arm: tool_length_mm is the measured distance from the J6 point to the tool tip.
# Without it, every move is refused.
# robot = make_robot("piper", contract=contract, can_name="can0", tool_length_mm=...)

robot.connect()  # opens the connection, never powers motors
robot.enable()   # the only call that powers motors
```

Both backends refuse moves outside the contract's workspace or over the speed cap (30%
by default, or the contract's limit if lower). `move()` returns a `Decision` once the
command is sent, which does not mean the arm has arrived.

**Warning:** the arm may drop when motor power is cut (`disable()` or power-off) and may
sink after `stop()`. Call `rest()` first, or support the arm.

### Layer 4 -- Black-box log

`blindspot/log/` is an append-only log in which each entry holds the hash of the one
before it, so changes to past entries can be detected.

```python
from blindspot.log import BlackBoxLog, to_payload, verify

with BlackBoxLog("run.jsonl") as log:
    log.append("command", {"command": to_payload(command)})  # None stays None

result = verify("run.jsonl")  # .ok, .first_broken_index, .reason, .anchored
```

```sh
python -m blindspot.log verify run.jsonl   # exit code 0 ok, 1 broken, 2 usage or file error
python -m blindspot.log head run.jsonl     # prints COUNT:HASH; keep a copy elsewhere
python -m blindspot.log verify run.jsonl --expected-head COUNT:HASH
```

- **Detected:** edited, deleted, reordered, inserted or cut-off entries, with the position
  of the first break. Finding entries cut from the end needs `run.jsonl.head`, so keep it
  with the log.
- **Not detected without `--expected-head`:** any consistent change to both the log
  and its head file (cutting the end, rewriting, emptying), because the hash has no secret key. Also, after a power cut the head
  file can be up to 100 entries old, and a log cut back to exactly that point looks intact.
- **Warned about, not failed:** entries past the head file, which a crash can leave but an
  attacker can also add. Reopening the log records them in a note.
- A broken log cannot be continued or repaired. Keep it as evidence and start a new file.
- **Append time:** the target is under 5 ms. On the development machine the median was
  1.1 to 2.0 ms on the SSD across eight runs (0.05% to 5.35% of appends took longer than 5 ms)
  and 22.8 ms on the hard disk, where **the target is missed**. Write logs to an SSD. To measure yours:
  `python scripts/measure_log_overhead.py --dir FOLDER`.

See `DECISIONS.md` for a running log of design choices made while building each layer.

## Install

From the repository root:

```sh
pip install -e ".[dev]"
```

To use the real arm, also install the pinned SDK: `pip install -e ".[dev,piper]"`. The
simulation does not need it, and tests that need it are skipped without it.

If `pip` is not on your `PATH`, use `python -m pip install -e ".[dev]"` instead.

## Run tests

```sh
pytest -q
```

## Lint

```sh
ruff check .
```

## Run the calibration experiment

```sh
python scripts/run_calibration.py
```

Calibrates the placeholder CUSUM's slack `k` and threshold `h` separately for
each sigma_mm on no-drift runs (~1 false alarm / 500 trials, checked on held-out
data), then sweeps 35 `(sigma_mm, rho_mm)` conditions (30 with drift plus a
rho=0 control per sigma). It writes `calibration_results.csv` and
`calibration_thresholds.csv` and prints the fit `H = a * (sigma_mm / rho_mm)^b`
with R^2, plus how many rows ended in a false alarm. Seed 42 gives a=5.40,
b=0.479, R^2=0.88 over 28 true detections. `--seed-spread 20` reruns seeds 42..61
(a few minutes) and gives a = 5.03 to 5.62 and b = 0.47 to 0.60 (median 0.57), so
seed 42's b is a low draw and b sits somewhat below the spec's rough 0.59. Details are in `DECISIONS.md`.

## Drift calibration targets

With the default seed (42) and drift-only (`rho_mm = 0.238`, no witness noise),
the true position vs. the claimed position diverges while the claimed/believed
error stays exactly 0 mm:

| trial | true error (mm) |
|-------|------------------|
| 0     | 0.00             |
| 5     | 1.19 (crosses the 1.0 mm contract tolerance) |
| 40    | 9.52             |

Verified directly against the spec's targets ("crosses tolerance around trial 5",
"~9.5 mm by trial 40") -- both hit cleanly with one `rho_mm` value, no fudging.
