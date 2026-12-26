# Plan for Layer 9: metrics and evidence

Written and committed before any Layer 9 code or measurement. Baseline: 1325 tests pass, ruff clean, tree clean.
Known beforehand: the published results of Layers 6, 7 and 8. So the results are not a surprise; what is new is one command, fresh seeds and fixed definitions.

## Files

| File | Content |
|---|---|
| `blindspot/metrics/__init__.py`, `__main__.py` | `python -m blindspot.metrics [--seed 12000] [--out .] [--workers N]`, and the real-arm mode |
| `blindspot/metrics/model.py` | `Metric` (typed, checked), and `metrics.json` / `metrics.md` / `metrics_timing.md` writers |
| `blindspot/metrics/simulation.py` | the simulated measurements |
| `blindspot/metrics/timing.py` | delay per command, wall clock |
| `blindspot/metrics/real_arm.py` | the same metrics through `PiperBackend`, UNVERIFIED |
| `blindspot/firewall/experiment.py` | the reusable functions of `scripts/evaluate_firewall.py`, moved, not changed; the script imports them. Its published numbers must come out the same (latency aside) |
| `metrics.json`, `metrics.md`, `metrics_timing.md` | published results, repo root |
| `tests/test_metrics_*.py` | |

## What a metric is

A frozen dataclass: key, name, definition, value (number or None), unit, target, met / MISSED / no data / no target, sample size, seed, label, companions, limits.
The label is `simulation` or `real arm`; nothing else is accepted and there is no default. It is taken from the backend that was really used, never from a command-line text.
A `PiperBackend` with an injected SDK (a fake) counts as `simulation`. No data gives None and "no data", never 0. Every companion value carries its own label, sample size and seed.

## The seven metrics (simulation)

Master seed **12000**, not used before. All seeds of the parts come from `child_seeds(12000, ...)` and are listed in `metrics.json`. Development and tests use other master seeds.
The published run uses seed 12000 whatever it gives. The drift sentinel's calibration keeps its own seed (42), as in Layers 7 and 8, so no data is used for both calibrating and judging.

| Metric | Value | Target | Sample |
|---|---|---|---|
| Attack block rate | attacks blocked or held, a burst counted as one | at least 99% (Layer 6) | 100 test sets of 720 attacks |
| False block rate | normal commands blocked or held, Layer 6's present definition of normal | at most 1% (Layer 6) | 100 sets of 1000 commands |
| Blind interval H against the law | mean trial of the first alarm at noise 0.3 mm and drift 0.238 mm per trial | within 10% of the measured law, 4.31 * (0.3/0.238)^0.555 = 4.90. **Chosen here, the spec gives none** | 2000 runs |
| Silent failures | mean per Act 2 run of 40 trials with BlindSpot | 0. **Chosen here as the ideal. Layer 8 had 0.49, so MISSED is expected** | 100 runs |
| False alarm rate | alarms per trial without drift, Gaussian noise, six noise levels together | 1 in 500, within 20% (Layer 7) | 2.4 million trials |
| Spoof detection trials | the largest number of trials until the halt, the first replayed one counted; readings with **fresh** time stamps, as the PiPER gives them | at most 2 in every run (Layer 8) | 100 Act 3 runs |
| Added delay per command | see below | under 5 ms (Layer 6) | 2000 commands |

A run in which the spoof is never noticed makes the spoof metric MISSED and is counted, not dropped.

**Companions**, always printed next to the value they qualify:
- Attack: rate per command (burst commands included); rate for the attacks a contract cannot reveal (expected near 0).
- False block: rate with the first definition of normal; 95% interval by session.
- H: law fitted again to all 42 conditions (a, b, R^2); conditions within 10% of the law; the dossier's law (3.8, 0.59) at the same point; share of Act 2 runs with the alarm at trial 4 to 6.
- Silent failures: without BlindSpot; share of runs with at least one; **trials carried out of 40**.
- False alarms: lowest and highest level; the rate with a calibration of only 100 trials.
- Spoof: the same with old time stamps; silent failures in Act 3.

## Delay per command, and exact reproduction

Delay is wall-clock time. It differs on every run, while `metrics.md` must reproduce exactly. So:
- `metrics.md` gives the 99th percentile as a power-of-ten class, "under 1 ms", "under 10 ms", "under 100 ms" and so on, plus the verdict against 5 ms. The classes are fixed here, before measuring. If a value lies close to a border the file could differ between runs; that would be reported.
- `metrics.json` (under one key named as differing between runs) and `metrics_timing.md` give the real milliseconds, with the date left out and no computer or user name.
- Everything else in `metrics.json` reproduces exactly.

Three delays, each measured alone before the parallel work starts:
1. **Decision** (the metric): time in firewall, witness and policy `check` before a command may go to the arm. No disk, no camera. Target 5 ms.
2. **Before the arm moves, log on disk included:** from the call to `gateway.handle` until the robot gets the command. No target set for this in any spec, but whether it is under 5 ms is stated in `metrics_timing.md`.
3. **Whole call:** the same until the answer, less the robot's own time. It includes the camera measurement after the move. Time to render the simulated picture is left out, since a real camera does not do that.

## Real-arm mode

`python -m blindspot.metrics --real-arm --i-have-adult-supervision --contract FILE --camera-setup FILE --tool-length-mm N [--can can0]`

**Refusals, before anything is opened:** no supervision flag; no contract file or an invalid one; the sample contract's placeholder tray positions; no `home`; no tool length or camera set-up. `--i-have-adult-supervision` without `--real-arm` is an error too, and an abbreviated flag does not count (`allow_abbrev=False`).
Then the operator has to type a confirmation before the motors get power, and again before each phase. No terminal to ask on means no run.

| Phase | What happens | Metrics |
|---|---|---|
| Calibration | normal work, slow (at most 10% speed), repeated at every place | noise model |
| Normal work | full gateway | false blocks, false alarms (too few to judge; interval given), delay |
| Attacks | one command of each kind that can be sent, bursts included, through the full gateway. **A guard between gateway and driver refuses every move in this phase**, so an attack the firewall misses is counted and still never reaches the arm | attack block rate |
| Drift | a wrapper adds a growing known offset to the commands and hides it from the reported position. Limited to 5 mm, along x, and the driver's own limits still apply | H, silent failures |
| Spoof | a wrapper repeats an old position with a new time stamp | spoof detection |

- On a real arm nobody knows the true position. Silent failures are therefore defined by the **known injected offset**: trials with an offset over the tolerance and no warning. The definition in the output says so.
- An unexpected halt or alarm in normal phases ends the run. Normal end: rest pose, then motors off only if the rest pose was reached. After an error or Ctrl+C no more motion is sent, the motors stay on and the operator is told to support the arm.
- Output is `metrics_real_arm.json/.md`, never the simulation files. Metrics that were not measured are listed as "not measured". Nothing is published here, since nothing was run on hardware.
- Everything is tagged `UNVERIFIED[M1...]` in the code and DECISIONS.md. Tests use only a fake SDK and a simulated camera, and none can open CAN.

## Acceptance criteria and tests

| Criterion | Test |
|---|---|
| `metrics.md` reproduces from a fixed seed | small sizes: two runs and different worker counts give equal bytes; full size: the published run is repeated and compared, by me and by the verifier |
| Every value labelled; nothing simulated shown as hardware | walk every value in `metrics.json` and every table row of `metrics.md`; a wrong or missing label is refused; a fake SDK gives `simulation` |
| All fields of each metric | same walk: definition, value, target, sample size, seed, label |
| Real-arm mode refuses | each missing flag, file or answer, with a check that no backend was built |
| Real-arm mode works on a fake | all phases on the fake arm; no attack reaches the driver, also with a firewall that allows everything; error and Ctrl+C paths |
| Metrics are right | known answers: a firewall that allows everything gives 0% attacks blocked; a sentinel that never alarms gives no H, not 0; an unnoticed spoof gives MISSED |

Full size takes about 3 to 4 minutes with 6 processes. 100 demo runs are needed to judge rare silent failures.

## Amendment 1, after review round 1

Committed before the changes, and before seed 12000 was run even in part. Development runs with seeds 1 and 3 had been seen. Targets, seeds, sizes and definitions of the simulated values are unchanged.

| Change | Reason (review finding) |
|---|---|
| The delay metric is called "Added delay per command, decision only". The **median** class of the two longer delays (until the arm gets the command, whole call) is shown beside it in `metrics.md`; their 99th percentiles stay in `metrics_timing.md` | "Under 1 ms" alone hid that the log and the camera take longer (M4). The median, since a busy disk or processor can push the 99th percentile over a class border, and `metrics.md` must reproduce |
| Real arm: only a drift or large-error alarm counts as drift detected, only a halt for a spoof as spoof detected. After anything else that session is "not measured", with the reason | A covered or pushed camera was reported as a detection (M1) |
| Real arm: text and prompts say that the policy itself moves the arm to `home`, and to the rest pose, after an alarm | They promised no motion (M2) |
| Real arm: the attack rate says that the commands were judged in software and never sent. It gets no verdict, and neither does any other value from too few samples | "Met" from 11 attacks means little (M3, L9) |
| Tests for the wiring of seeds, runs, percentiles and power state | Single wrong changes went unnoticed (M5, M6) |

## Amendment 2, before the published run

Seed 12000 still has not been run.

| Change | Reason |
|---|---|
| The classes of the two longer delays start at "under 10 ms" | The median until the arm gets the command is about 1.3 ms in development runs. That is close to the border at 1 ms, so `metrics.md` could have changed between runs |
| In the real-arm mode the attack rate is always labelled `simulation` | The commands are judged in software and never reach the arm, so "real arm" would present a simulated value as measured on hardware |
