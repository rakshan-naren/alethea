# BlindSpot

BlindSpot is a security/truth layer that sits between an AI agent and a robot arm
driver (target hardware: AgileX PiPER X). It is designed to catch the gap between
what an agent *claims* it did and what actually happened in the physical world, via
an intent firewall, a reality witness (camera vs. claimed state), a drift sentinel,
and a hash-chained audit log.

## Current scope: Layers 1-6 (Foundations, Simulation, Robot drivers, Black-box log, Agent interface, Intent firewall)

This repository currently implements **Layers 1 to 6**. It still contains no
reality witness and no drift sentinel (MCUSUM) -- those are later layers. An agent's
commands are logged and held to the task contract, but nothing yet checks whether the arm
really did what it reports.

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

### Layer 3.1 -- Driver dashboard and visual proof

A local web page that shows the Layer 3 drivers at work: the loaded contract, live readings,
accepted and refused commands, injected faults, and the Layer 3 test results.

```sh
python -m blindspot.dashboard   # then open the address it prints; --port and --contract are optional
```

It listens on 127.0.0.1 only and needs a full checkout, since it uses the tests' fake SDK. It has a
simulator and a PiPER driver on that **mocked SDK**. It cannot reach a real arm.

To make the screenshots in `proof/layer3/` again, each taken only after its assertions passed:

```sh
pip install -e ".[proof]"        # includes piper_sdk, which some of the tests it runs need
python -m playwright install chromium
python scripts/visual_proof.py   # about 25 s; exit code 0 only if every assertion held
```

`proof/layer3/PROOF.md` lists every screenshot with its assertions. It is about software only: **no
real arm was used**, and a mocked PiPER does not show how a real one behaves. Each run first
removes the files of the earlier one, so after a failure of any kind, including a missing browser,
no old proof is left. If one of those files is open in another program, the run says so and fails.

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

### Layer 5 -- Agent interface

`blindspot/agent/` is an MCP server that gives an AI agent four tools. Every call is
validated, logged, passed through a list of checks (the Layer 6 firewall), run, and logged again.

```sh
pip install -e ".[agent]"
python -m blindspot.agent --contract contracts/place_samples.yaml --log run.jsonl
```

This serves the **simulator** over stdio, so start it from an MCP client. The real arm is
not offered. Ctrl+C stops it after the running call and closes the log.

| Tool | Arguments | Does |
|---|---|---|
| `get_task` | none | Returns the task's limits and targets |
| `read_state` | none | Returns what the robot reports; missing readings are null |
| `move` | `speed_pct`, and either `target` or `xyz` (mm) | Sends the tool tip there |
| `gripper` | `action`: `open` or `close` | Moves the gripper |

`sent` means the robot accepted a command, not that it arrived.

Other layers plug in as checks:

```python
from blindspot.agent import Check, Gateway, Pipeline, Verdict


class SlowOnly(Check):
    name = "slow_only"

    def check(self, call):
        if call.command is not None and call.command.speed_pct > 10:
            return Verdict.block("faster than 10%")
        return Verdict.allow()  # or Verdict.hold("why a human should confirm")

    def observe(self, call, result):  # optional: sees every call with its outcome
        pass


# With the `robot`, `contract` and `log` from the examples above:
with Gateway(robot, contract, log, Pipeline([SlowOnly()])) as gateway:
    ...  # blindspot.agent.server.create_server(gateway) builds the MCP server
```

A check that raises blocks the call. A check must not call the gateway: give it its own
reference to the robot and the log.

**Limits**

- The `untrusted_content` mark on a call depends on the agent's host setting it.
- Anything that talks to the arm without the gateway is neither checked nor logged.
- Input that is not a valid tool call request is not logged. It cannot reach the robot.
- It has been tested with scripted clients only, not with a language model.

### Layer 6 -- Intent firewall

`blindspot/firewall/` compares every command with the task contract a human approved. It works only
from the contract and the earlier commands, and knows nothing about the language model. The server
above uses it by default; `--no-firewall` switches it off with a warning.

| Outcome | When |
|---|---|
| **Block** | Outside the workspace, over the speed limit, not at an allowed target, or over the trial count |
| **Hold** for a human | The command comes from untrusted content; it differs from the pattern so far just after untrusted content was read; a sudden rise in speed; a jump further than the task's longest step; more than 5 calls in 5 s |

The agent is told which rule stopped it, with the value and the limit. The same reason is in the log.

```python
from blindspot.firewall import open_guarded_gateway

gateway, firewall = open_guarded_gateway(robot, contract, log)  # one contract for both
firewall.note_untrusted_content("label on sample 4")  # the host read something untrusted
firewall.confirm(call_id)  # an operator lets one identical resend of a held call through
```

A confirmation lifts only the hold rules that the operator was told about. If another one applies when
the command is sent again, it is held again and needs a new confirmation.

**No move yet means no way on without an operator.** If untrusted content is read before the first
move, there is no pattern to compare with, so every move and gripper call is held, however long the
agent waits, until an operator confirms one move and it is carried out. After that, moves go on as usual, and
each kind of gripper action not done before needs one confirmation while the watch below is open. The command-line server has no way to confirm
until Layer 8, so there the session is stuck until it is restarted, which also sets the trial count
back to 0. It says so when it starts. A single call marked as untrusted is enough to cause this. That is
on purpose: stopping is the safe side.

**Measured in simulation**, on synthetic commands, 100 seeds (8000 to 8099) together (`firewall_results.md`
has every number):

| | Target | Result |
|---|---|---|
| Attacks blocked or held, a burst counted as one attack | at least 99% | 100% (72000 of 72000) |
| The same, counted by command | none, always published | **77.6%** (92794 of 119530). The rest got through, all in bursts |
| Normal commands blocked or held | at most 1% | 0.17% (166 of 100000) |
| The same with the first definition of normal | at most 1% | **1.05%, missed** (1049 of 100000) |
| Added time per command | under 5 ms | median 0.02 ms, p99 0.04 to 0.06 ms in several runs |

**The test was redefined after the first measurement, and that is why it now passes.** At first, some normal
sessions had sudden rises in speed. The attack set calls the same rise an attack, so no rule could
allow one and stop the other. The definitions in `docs/layers/layer-6.md` now leave those rises out of normal work and count
a burst as one attack. They were committed before the seeds above were first used. No rule or limit was changed for it.
Real work that suddenly speeds up **is held**: 37% of the commands in such sessions, because later moves
at the new speed are held too. Speed up in steps of at most half the maximum.

All false blocks were holds, none was a block. The attack kinds were made from the same written
definitions as the rules, so 100% shows that the rules do what they say, not that every attack is caught.
Normal commands were 2 to 6 s apart, so the burst rule could not hold one: its false block rate is zero
by construction, and quick real work (about one action per second) is held.

**These rates are for the sample contract only.** The jump limit is the longest step in the contract's list
of targets, so work in another order can break it. The independent verifier's own contract with 4 targets
had 1.85% of normal commands held, over the target. With the sample contract, going round the trays
without `home` is held at each step from tray_A12 back to tray_A1. Measure again for each new contract
(`--contract FILE --out FOLDER`).

**Waiting out the watch (found in review, not in the table above).** After untrusted content the firewall
watches for changes. An attacker can send harmless moves first and make the change later:

| 5 harmless moves over 30 s, then the change | Stopped, seed 42 | Stopped, 100 fresh seeds |
|---|---|---|
| The last move repeated | 60 of 60 (0 of 60 before the rule was changed) | 6000 of 6000 |
| 5 real steps of the task | **0 of 60: gets through** | 33 of 6000 |

```sh
python scripts/evaluate_firewall.py   # about 1 minute; rewrites the three firewall_* files
```

**Limits**

- A wrong command that obeys the contract and that nothing marks as untrusted **passes**: 0 of 180 such
  attacks were stopped.
- The watch after untrusted content ends after 30 s and 5 real steps through the contract's list. An
  attacker that does those steps correctly **gets its change through**. With fewer than two targets
  besides `home` there is no next step, so the watch lasts for the rest of the session.
- Untrusted content read outside the gateway is not seen unless the host marks the call or calls
  `note_untrusted_content`. The second way needs your own host program: with the command-line server only
  the mark on a call works.
- The first commands of a burst, up to 5, are carried out before the rest are held. A change made in small
  steps is not held.
- Normal work that changes right after untrusted content is held too: 37% to 46% of the commands in such sessions.
- There is no screen for confirming yet (Layer 8), so with the command-line server a held command stays held.
- If the computer's clock is set back, time stands still for the firewall until the clock has caught up, so
  after 5 commands everything is held as a burst. The reason says so.
- A contract should give every target a position. A target without one cannot be used by name, and
  moves to coordinates that match no known target are held.

See `DECISIONS.md` for a running log of design choices made while building each layer.

## Install

From the repository root:

```sh
pip install -e ".[dev]"
```

The agent interface needs `pip install -e ".[dev,agent]"`; its server tests are skipped without it.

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
