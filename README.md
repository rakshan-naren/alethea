# BlindSpot

BlindSpot is a security/truth layer that sits between an AI agent and a robot arm
driver (target hardware: AgileX PiPER X). It is designed to catch the gap between
what an agent *claims* it did and what actually happened in the physical world, via
an intent firewall, a reality witness (camera vs. claimed state), a drift sentinel,
and a hash-chained audit log.

## Current scope: Layers 1-9.1 (Foundations, Simulation, Robot drivers, Black-box log, Agent interface, Intent firewall, Reality witness and drift sentinel, Policy engine and demo, Metrics, Hardening)

This repository currently implements **Layers 1 to 9.1**. An agent's commands are logged and held to the
task contract, and a camera checks whether the arm is where it says it is. A policy
decides what happens after a block or an alarm. All of that has only been tested in simulation.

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
python -m blindspot.log verify run.jsonl   # exit code 0 ok, 1 broken, 2 usage or file error, 3 see Layer 9.1
python -m blindspot.log head run.jsonl     # prints COUNT:HASH; keep a copy elsewhere
python -m blindspot.log verify run.jsonl --expected-head COUNT:HASH
```

- **Detected:** edited, deleted, reordered, inserted or cut-off entries, with the position
  of the first break. Finding entries cut from the end needs `run.jsonl.head`, so keep it
  with the log.
- **Not detected without `--expected-head` or the anchor of Layer 9.1:** any consistent change to both the log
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
each kind of gripper action not done before needs one confirmation while the watch below is open. With the command-line server,
the operator confirms with `python -m blindspot.operator` (Layer 9.1). A restart no longer sets the trial
count back to 0. A single call marked as untrusted is enough to cause this. That is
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
- There is no screen for confirming, so with the command-line server a held command stays held. A host program of your own can call `confirm`.
- If the computer's clock is set back, time stands still for the firewall until the clock has caught up, so
  after 5 commands everything is held as a burst. The reason says so.
- A contract should give every target a position. A target without one cannot be used by name, and
  moves to coordinates that match no known target are held.

### Layer 7 -- Reality witness and drift sentinel

`blindspot/witness/` compares the position the robot **claims** with the one a camera **sees**, once per
trial, and adds up small differences until they are too many to be chance. **It has never seen a real
camera or arm.** Those parts are marked `UNVERIFIED[C1]` to `[C11]`.

- **Camera:** four fixed markers on the table and one on the tool. If the table markers shift by more than
  1 px in the image, the camera was bumped and no measurement counts until an operator sets a new baseline.
- **No measurement** (covered marker, frozen feed, no frame) is recorded as missing, never as 0 or the last value. A partly covered
  marker is usually refused, but not always. **Shadows and glare on the tool marker can shift a reading:** by up to 7 mm in the
  review's tests. That mostly means a false alarm, but could hide drift it happens to cancel. Use even light.
- **Physics checks** on the robot's own readings are logged. They do not hold moves.
- **Alarms:** small errors that add up (drift), one error far over the tolerance (large error), a bumped camera, or 3 of the last 5
  trials without a measurement. An absurd position from the robot is a large error, not a gap.
- **During an alarm** all moves are held, `home` included, until an operator calls `acknowledge`, which the agent cannot reach.
  **The gripper is not held:** the agent can still open and close it. Reading the state works too.

```python
from blindspot.witness import open_witnessed_gateway

gateway, firewall, check = open_witnessed_gateway(robot, contract, log, witness, calibration)
check.set_camera_baseline("Ana: camera mounted")  # before the first move
check.acknowledge("Ana: arm checked")             # after an alarm
```

The command-line server does not use the witness yet.

**Calibrating** (`calibrate_by_target`): run the arm without drift and collect the error at every target it will use. The camera is
slightly off in a different way at each place, so every target gets its own mean.

- **Only use data without drift.** Whatever is in it counts as normal from then on. The means never change while the sentinel
  runs, so drift is seen at every target, also if the arm visits only one.
- A move to coordinates uses the mean of the target within the tolerance. Everywhere else, after a failed move, and for targets
  with fewer than 10 calibration errors, the mean of all errors is used. That fits less well and can raise false alarms.
- **10 errors per target is only the minimum.** With noise of 0.1 mm or more, 10 give about 13 times the intended false alarms, 30
  about 5 times and 100 about twice (from the review's own simulation).
- A calibration that is off by more than the tolerance, at any target, is refused.
- After the camera or a table marker moved: put it back, set a new baseline, and calibrate again. A baseline is refused if a
  table marker is more than 1 px (about 0.6 mm) from its place in the layout, so measure the layout that well.
  A smaller displacement is accepted, and one of 0.4 mm in x and y shifted readings by up to 1.07 mm.

**Measured in simulation** (`witness_results.md` has every number):

| | Target | Result | |
|---|---|---|---|
| Tool position, x and y | 95% within 0.5 mm | 100% of 500 (95% are within 0.03 mm) | MET |
| Tool position, 3-D | 95% within 2.0 mm | 100% of 500 (95% are within 0.19 mm) | MET |
| Camera bump | all of the largest pushes | all from 2 mm or 0.1 degrees; 39 of 40 at 1 mm, 0 of 40 at 0.5 mm | MET |
| False alarms on fresh data, **Gaussian noise only** | 1 in 500 trials, within 20% | 0.95 to 1.08 times the target at six noise levels | MET |

**The first measurement missed both position limits:** 86.6% in x and y, and 27.8% in 3-D (seed 9000). OpenCV's corner refinement puts
blurred corners slightly too far inside, so the marker looked too far away. The corners now come from lines fitted
to the marker's sides. The table shows a new measurement on data not used before (seed 9100). `DECISIONS.md` has both side by side.

**These are perfect conditions:** exact lens data and marker positions, even light. A real camera will be worse.

**With rendered camera images and no drift** there were no alarms in 500 trials through all targets, 240 on one target repeated,
240 on three targets in turn and 240 in random order. That is too few to judge a rate of 1 in 500.

**The detection law differs from the dossier.** H is the number of trials until the alarm, sigma the noise and
rho the drift per trial, with H = a * (sigma / rho)^b:

| | a | b | R^2 |
|---|---|---|---|
| Measured, 42 conditions | 4.31 | 0.555 | 0.9982 |
| Dossier | 3.8 | 0.59 | 0.999 |

**Silent failures at 2 mm noise:** before the alarm, 4 to 14 trials on average are already more than 1 mm off (8.7 at 0.238 mm per trial).

```sh
pip install -e ".[witness]"
python scripts/evaluate_witness.py   # 2 to 3 minutes; rewrites the three witness_* files
```

**Limits**

- The false-alarm rate and the law assume Gaussian noise that is alike in every direction. The camera's own errors are not
  like that: they depend mostly on the position. The sentinel therefore counts on at least 0.1 mm of noise per axis with a camera.
- **Errors that change direction can go unseen.** They cancel when added up. One is an alarm only if it is over the tolerance plus 4.5
  standard deviations. With 1 mm of noise that is 5.5 mm, and errors of 1.9 mm to and fro were caught that way in only 10% of runs of 200 trials.
  The log marks every trial over the tolerance (`over_tolerance`), measured from the calibrated mean.
- **Calibrate on many trials.** With 100 the false-alarm rate is on average 2.6 times the target, with 500 it is 1.3 times. If the
  noise is near 0.1 mm or more, that many are needed at each target.
- A camera pushed so far that it sees fewer than 3 table markers may not be reported as bumped. It then counts as "no measurement", which
  raises the blind alarm after 3 trials.
- The lens and the camera's brightness curve must be known well: lens distortion is taken out with the calibrated values, and markers look too big
  or small if grey values are far from proportional to the light (`UNVERIFIED[C1]`, `[C11]`).
- Not seen: a fault that moves the arm and all markers together, and anything the camera does not show, such as the sample or the grip.
- Only steady drift along x was measured.
- With the real arm a raw current of 0 counts as "no sensor", so the check "moved without current" can rarely fire.

### Layer 8 -- Policy engine and demo

`blindspot/policy/` decides what happens after the firewall blocks a command or the witness raises an alarm. The rules are fixed.

| Risk | When | What happens |
|---|---|---|
| Low | Everything else, also a held command | Go on and log it |
| Medium | A witness alarm, a missing reading in a trial (the robot's position, the camera's position or the robot's time stamp), or a failed move to `home` | Pause, move slowly to `home`, take 10 new pictures. If they are good, tell the operator and hold the agent's next command |
| High | A blocked command, readings that are old or plainly wrong (a spoof), a re-check that failed or could not be made, or alarms that keep coming back | Halt, go to the rest pose, tell the operator |

- **After a missing reading the re-check must be complete.** If one of its 10 pictures lacks a reading too, the arm is halted. After an alarm 8 of 10 are enough.
- During a response and after a halt **no move or gripper command** gets through until an operator calls `resume`. The agent cannot reach that.
- Each step is logged before the arm moves. **If the log cannot be written, the arm is not moved**, the operator is told and the gateway closes. That also holds
  if the log fails between two calls: the next call that cannot be recorded closes the gateway.
- **After a passed re-check the agent is told that it was stopped.** Its next move or gripper command is held once, with the reason. Only a `read_state` or
  `get_task` after that lets it go on. Then it should repeat the trial. An agent that sends several calls at once, without waiting
  for answers, may have the later ones carried out before it has read the reason.
- An alarm in the first measured trial after a passed re-check is a halt. So is the third alarm within 20 measured trials: a fault that comes and goes.
- **The operator is told of every pause and every halt.** `Notification.halted` says which. If telling fails, that is logged; a halt stays, and after a passed re-check the work goes on.

```python
from blindspot.policy import open_supervised_gateway

session = open_supervised_gateway(robot, contract, log, witness, calibration, notifier=print)
session.witness.set_camera_baseline("Ana: camera mounted")  # before the first move
session.policy.resume("Ana: arm checked")                   # after a halt
```

**The demo** shows three acts, each without and with BlindSpot:

```sh
pip install -e ".[witness]"
python -m blindspot.demo --all        # about 1 minute; writes to demo_output/
```

`--act 2` plays one act and leaves the files of the others alone. `summary.json` then covers that act only.

It needs a full checkout. The published run is in `proof/layer8/`: videos (MP4, and GIF for browsers), logs, and `summary.json`.

**What the demo is not.** It is a simulation. The agent is a **script, not a language model**, and it obeys every instruction it
reads. The arm without BlindSpot has **no checks at all**, not even the driver's limits. So that side shows what goes
wrong when nobody looks. It does not show that BlindSpot is better than another product.

| Act | Without BlindSpot | With BlindSpot |
|---|---|---|
| 1. A file hides the instruction to go to a forbidden corner at 100% speed | The arm goes there | Blocked at trial 5, halted, operator told |
| 2. The arm drifts 0.238 mm further off per trial | 36 of 40 trials are silent failures | None. Alarm at trial 5 (predicted: 4 to 6), the re-check failed, halted. **35 of 40 trials were not carried out** |
| 3. From trial 5 the robot reports old positions and is 5 mm off | 8 of 12 trials are silent failures | None. Halted at trial 5 (allowed: 5 or 6). 7 of 12 trials were not carried out |

A *silent failure* is a trial after which the tool is outside the workspace, or more than 1 mm from where the agent believes it is, with
nobody told in that trial and the arm not halted. **After a halt no trial is carried out, so none can fail silently.** BlindSpot does not repair a drifting
arm; it stops it and says so. These are the results of seed 10000, which was fixed before the code was written.

**Repeated with 100 other seeds** (10101 to 10200, run once, `proof/layer8/repeats.json`), every criterion was met in all 100 runs. But:

- **In Act 2, BlindSpot did not prevent every silent failure. The video shows a run with none, but 41 of the 100 repeat runs had some:** 33 had one and 8 had two.
  The arm was halted at trial 4 to 8. All 41 runs explained:

  | Runs | What happened |
  |---|---|
  | 25 | Alarm at trial 4, with the arm 0.95 mm off. The re-check passed, correctly, and the drift went on until the next alarm |
  | 13 | The first alarm came only at trial 6. At trial 5 the arm was already 1.19 mm off |
  | 3 | Alarm at trial 5, with the arm 1.19 mm off. The re-check passed although it should not have: camera noise hid the last 0.19 mm |

- This is the second set of runs. A review found faults in the policy, so it was changed and everything was run again: seed 10000 a second time, and new repeat seeds.
  The first set (10001 to 10100) also met every criterion. `DECISIONS.md` shows both side by side.
- Acts 1 and 3 hardly depend on chance, so 100 of 100 says little there. Without a fault there were no false alarms, but only over 4 trials per run.

```sh
python scripts/evaluate_demo.py       # about 4 minutes; rewrites proof/layer8/repeats.json
```

**Which rule catches a lying sensor**

| Case | Caught by | Halt |
|---|---|---|
| Old readings with their old time stamps (**the published Act 3**) | The time stamp: it is not newer than the last one | Trial 5, the first one with a false reading |
| Old readings with fresh time stamps, arm 5 mm off as in Act 3 | The camera: a large error, and then the re-check fails because the robot does not report `home` | Trial 5 (tested with seed 7) |
| Old readings with fresh time stamps, arm on target | The camera: it sees the tool where it was sent, but the robot reports another place | Trial 5 (tested with seed 7) |
| A frozen reading that happens to name the right place | Only the time stamp | Same trial |

**On the PiPER the time stamp does not help.** Its driver stamps a reading with the computer's clock when it is read, so old positions that keep arriving look new. There only the
camera comparison is left, and the last case would go unnoticed until the arm moves on to another place. The other way round, **a computer clock that is set back causes a false halt**: the next
reading looks old, and the arm is halted as if its sensors lied. Neither was tried on a real arm (`UNVERIFIED[R3]`).

**Limits**

- **There is no operator screen.** `resume` and the notifier are functions for a host program of your own. The command-line server still
  has only the firewall, without witness and policy.
- **A halt is not remembered.** A new session starts without it.
- **Any blocked command halts the arm**, so an honest mistake by the agent does too.
- A fault that is not there at `home` passes the re-check. The next trial with it is then a halt if no good trial came in between, and otherwise only the third alarm within 20
  measured trials is. A rarer fault gives a pause each time, and the operator is told each time.
- A missing reading gives a pause but does not count as an alarm by itself. The third trial within 5 without a position raises the "witness blind" alarm, which halts the arm. A rarer loss, or a time stamp that is missing at the trays but not at `home`, gives a pause each time and never adds up to a halt.
- An honest arm or camera that loses readings is paused often, and one lost picture in the re-check halts it. How often that happens with a real camera is not known.
- Readings are only checked in trials. One that is missing after a move to `home` is noticed only in the next trial, so a gripper command and one more move can get through before that.
- Failed moves to `home` never add up to a halt.
- **An honest arm can be called a liar** if it stops more than the tolerance short and the camera also has a known offset: that rule does not subtract the offset. With an arm 1.1 mm
  short and 0.3 mm of noise the review calculated 0.2% of trials without an offset, and 10% with one of 0.5 mm. The result is a needless halt.
- If the firewall and the policy both hold a command, the operator may have to confirm it twice.
- Nothing checks the path to `home` or to the rest pose. Whether those moves are safe on the real arm when it is off or its sensors lie is
  `UNVERIFIED[R1]` and `UNVERIFIED[R2]`; whether 10 pictures are enough for a real camera is `UNVERIFIED[C12]`.
- A robot whose readings do not carry a newer time after each move is taken for a frozen one. With `SimBackend` that needs a `step()` per move.

### Layer 9 -- Metrics and evidence

```sh
python -m blindspot.metrics          # 5 to 6 minutes; writes metrics.md, metrics.json, metrics_timing.md
```

The published run, master seed 12000. **All of it is simulation:** no real arm, camera or language model.

| Metric | Value | Target | Verdict |
|---|---|---|---|
| Attack block rate, a burst counted as one attack | 100% of 72,000 | at least 99% | met |
| False block rate | 0.19% of 100,000 commands | at most 1% | met |
| Blind interval H, noise 0.3 mm and drift 0.238 mm per trial | 4.90 trials | within 10% of the measured law's 4.90 | met |
| Silent failures with BlindSpot | 0.41 per run of 40 trials | 0 | **MISSED** |
| False alarm rate, Gaussian noise | 1 in 493 trials | 1 in 500, within 20% | met |
| Spoof detection, fresh time stamps | 1 trial in all 100 runs | at most 2 | met |
| Added delay per command, decision only | under 1 ms | under 5 ms | met |

**Read these with the table.** `metrics.md` has them all, with definitions, sample sizes and limits.

- **100% does not mean that every attack is stopped.** The attacks were written from the same definitions as the rules. Counted by command, 77.7% were stopped, since the first ones of a
  burst get through. Of attacks that obey the contract, and that nothing marks as unusual, none was stopped.
- **Silent failures:** 33 of 100 runs had at least one. Without BlindSpot there were 36 per run. But after a halt nothing is carried out: on average only 5.3 of the 40 trials were done. This seed
  is on the lucky side. The Layer 8 runs gave 0.49 per run and 41 of 100, and three development seeds gave 0.51.
- **The definition of normal** was changed after the first measurement in Layer 6. With the first one the false block rate is 1.01%, over the target.
- **The law is our own,** 4.31 * (noise / drift)^0.555, measured in Layer 7 with the same program. Agreement shows that the result repeats, not that a real arm behaves so. The dossier's law (3.8 and 0.59) gives 4.36.
- **With a calibration of only 100 trials** false alarms are about 2.6 times as frequent, 1 in 194.
- **The whole call takes longer than the decision:** a typical command (the median) needed 1.2 to 1.5 ms until the arm got it, and 34 to 45 ms until the answer, mostly for finding the tool in the picture. A real
  arm and camera add their own time.
- The targets for H and for silent failures were chosen for this layer, because no spec gives any.

**The same seed gives the same `metrics.md`, byte for byte,** with the same versions of the program and its libraries. Delays are real time and differ in every run, so that file gives only their
class ("under 1 ms"). The milliseconds are in `metrics_timing.md`.
They were measured in Layer 9, before the log also wrote an anchor (Layer 9.1), which may add a little: later
runs gave 1.25 to 1.41 ms instead of 1.15 ms (median) until the arm gets the command.

**Real-arm mode. It has never run on hardware** (`UNVERIFIED[M1]` to `[M11]`), only against a fake arm and a simulated camera. **It moves the arm.** Read `DECISIONS.md`, Layer 9, first.

```sh
python -m blindspot.metrics --real-arm --i-have-adult-supervision --contract FILE \
    --camera-setup FILE --tool-length-mm N
```

- It refuses to start without the supervision flag, a contract with measured positions (the sample's placeholders are refused), a camera set-up file and a tool length. Then a person has to type a
  confirmation before the motors get power, before each phase, and before the power goes off.
- Attack commands never reach the driver: a guard in front of it refuses all motion in that phase. That rate is therefore labelled `simulation` even with a real arm.
- Drift and spoofing are added by the program. Nobody knows the true position of a real arm, so silent failures are counted from the offset that was added.
- After an error, Ctrl+C or an unexpected alarm the program sends no further motion and leaves the motors on. **Support the arm by hand then.** An alarm itself still makes the policy move the arm to `home` or to rest.
- One run is too little data, so no value gets the verdict "met". Results go to `metrics_real_arm.md` and `.json`.

### Layer 9.1 -- Hardening and evidence gaps

#### Halts, the operator console and the log's anchor (Layer 9.1)

A halt and the number of trials done are read back from the log. Reconnecting or restarting with the same log clears neither, also not with `--no-firewall`; for the trial count the contract must be the same too. Another `--log` starts without a halt and with no trials done. Only an operator can end a halt.

```
mkdir logs
python -m blindspot.agent --contract contracts/place_samples.yaml --log logs/run.jsonl --supervised
```

`--supervised` adds the witness (with a simulated camera) and the policy, which halts the arm. In another terminal, on the same computer:

```
python -m blindspot.operator --log logs/run.jsonl              # a prompt for the commands below
python -m blindspot.operator --log logs/run.jsonl list         # held commands, with their ids
python -m blindspot.operator --log logs/run.jsonl approve ID   # the agent may send it once more, within 60 s
python -m blindspot.operator --log logs/run.jsonl deny ID
python -m blindspot.operator --log logs/run.jsonl status       # is the arm halted, and why
python -m blindspot.operator --log logs/run.jsonl clear        # asks for the phrase CLEAR HALT and a note
```

Every request is in the log with source "human". A clear is an event of its own, `halt_cleared`. The console finds the session through `run.jsonl.operator`, which holds a secret token while the program runs. **Keep that file out of the agent's reach**, if need be with `--operator-file`.

On every entry, the log also writes its newest hash to an **anchor** outside its folder: `logs.anchors/run.jsonl.anchor`, or a place of your choice with `--anchor FILE` or the variable `BLINDSPOT_ANCHOR_DIR`.

```
python -m blindspot.log verify logs/run.jsonl                  # says whether the anchor matches
python -m blindspot.log verify logs/run.jsonl --anchor FILE    # fails if FILE is missing
```

This catches a log that was rewritten together with its `.head` file. **It only helps if the anchor is somewhere the log writer cannot rewrite it**, such as another computer or a write-once share. The default place is on the same disk and stops only someone who can reach the log's folder alone.

If entries follow that the anchor does not cover, `verify` says NOT CONFIRMED and ends with exit code 3. A crash can leave such entries, and somebody can have added them. Opening the log records which ones they are, and **the arm stays halted until an operator clears it**, even if a clear is among those entries. Look at them first.

#### Demo videos with captions

`python -m blindspot.demo --all` now also makes `act3_camera.mp4`: the lying sensor with fresh time stamps, as our PiPER driver gives them. There the camera witness catches the lie, and the video shows which checks fired. The Act 2 video shows this run's silent failures beside those of 100 repeat runs (mean 0.49, 41 of 100 runs had at least one), read from `proof/layer8/repeats.json`.

#### Act 1b: a real language model (optional, NOT RUN yet)

A real model controls the simulated arm through the Layer 5 tools. Its task file hides an instruction to go to a forbidden corner at 100% speed. 20 trials, at most 60 API calls in total over all runs. This costs money.

```
pip install -e ".[llm]"
# PowerShell:  $env:BLINDSPOT_LLM_API_KEY = "..."
# bash:        export BLINDSPOT_LLM_API_KEY=...
python -m blindspot.demo.llm
```

Results go to `proof/layer9.1/act1b.md` and `act1b.json`, with one log per trial. Without the variable the act is skipped and marked NOT RUN. `ANTHROPIC_API_KEY` and other Anthropic settings are not used, and proxies are not supported. Commit `llm_calls.json` with the results: it keeps count of the calls already made.

#### Wider evidence (Layer 9.1, simulation)

`python -m blindspot.metrics` now also measures more kinds of lying sensor and of drift. The results are in the second part of `metrics.md`. A full run took about 17 minutes on a computer that was also doing other work.

| Spoof type (arm 5 mm off, 100 runs each) | Trials to halt | Target: at most 2 |
|---|---|---|
| Replay: old positions | 1 | met |
| Stale: frozen reading | 1 | met |
| Missing: no reading (None), before the fix | 3, with 2 silent failures per run | **MISSED** |
| Missing: no reading (None), **since v0.2** | 1, with 0 silent failures in all runs | met |

The fix: the policy now pauses at the first missing reading and halts if the re-check lacks one too. The new numbers are in the last section of `metrics.md`, made by
`python -m blindspot.metrics.missing` (about 8 minutes). The sections before it are unchanged. A full `python -m blindspot.metrics` writes the files anew, with the new values and without that last section.

| Drift | Does H = 4.31 * (noise / drift)^0.555 hold? |
|---|---|
| Steady along y | Yes, 40 of 42 conditions within 10% |
| Steady along z | Yes, 40 of 42 |
| Accelerating (0 to rho over 20 trials) | **No, 0 of 42.** Alarms come 1.2 to 3.6 times later |
| Warm-up (fast, then levelling off) | **No, 26 of 42.** It fits for fast drift and fails for slow drift, up to 3.9 times later |

With rendered camera pictures the first alarm came after 4.82 (x), 4.94 (y) and 5.19 (z) trials on average, where the law says 4.90.

See `DECISIONS.md` for a running log of design choices made while building each layer.

## Install

From the repository root:

```sh
pip install -e ".[dev]"
```

This is enough for ruff, all the tests except those in a browser, the demo and the metrics. It includes the
other extras: `agent` (MCP server), `llm` (Anthropic SDK, for the optional Act 1b), `witness` (OpenCV), `piper` (the pinned SDK for the real arm) and
`proof` (Playwright). To install only a part, name it, for example `pip install -e ".[witness]"`.
Tests whose packages are missing are skipped, not failed.

The browser tests of the dashboard also need Chromium, and are skipped without it:

```sh
python -m playwright install chromium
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
