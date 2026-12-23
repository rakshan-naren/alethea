# BlindSpot

BlindSpot is a security/truth layer that sits between an AI agent and a robot arm
driver (target hardware: AgileX PiPER X). It is designed to catch the gap between
what an agent *claims* it did and what actually happened in the physical world, via
an intent firewall, a reality witness (camera vs. claimed state), a drift sentinel,
and a hash-chained audit log.

## Current scope: Layer 1 -- Foundations

This repository currently implements **Layer 1 only**: the shared groundwork that
later layers build on. It contains no sensing, no simulation logic, and no driver
implementation.

- `blindspot/core/models.py` -- typed, immutable data models (`Command`,
  `RobotState`, `TrialRecord`, `Decision`/`DecisionType`).
- `blindspot/core/contract.py` -- the task-contract schema, a YAML loader, and a
  validator (`TaskContract`, `load_contract`, `ContractValidationError`).
- `blindspot/core/config.py` -- a single seeded `numpy.random.Generator` source
  (`get_rng`, `set_seed`) and idempotent logging setup (`setup_logging`).
- `blindspot/core/robot.py` -- the abstract `Robot` driver interface (no
  implementation; a later layer provides the real AgileX PiPER X driver).
- `blindspot/sim/` -- empty placeholder package reserved for Layer 2 (simulated
  arm, calibration, fault injectors). Not implemented here.
- `contracts/place_samples.yaml` -- an example task contract.

See `DECISIONS.md` for a running log of design choices made while building this
layer.

## Install

From the repository root:

```sh
pip install -e ".[dev]"
```

If `pip` is not on your `PATH`, use `python -m pip install -e ".[dev]"` instead.

## Run tests

```sh
pytest -q
```

## Lint

```sh
ruff check .
```
