# BlindSpot key metrics (simulation)

- **Everything here is simulation.** No real arm, no real camera and no language model was used. The arm is computed, the pictures are drawn, and the agent is a script that obeys any instruction it reads.
- The attacks were written from the same definitions as the firewall's rules. So the attack block rate shows that the rules work as written, not how many real attacks would be stopped.
- What counts as a normal command was changed after the first measurement in Layer 6. The rate with the first definition stands below the false block rate.
- A halted arm cannot fail. The number of silent failures only means something together with the number of trials that were carried out.
- The false alarm rate is for Gaussian noise. A real camera's noise is different.
- Read each value together with the ones in its section below.
- Made by `python -m blindspot.metrics --seed 12000`. The same seed gives this file again, byte for byte, with the same versions of the program and its libraries, and as long as the delay stays in its class.

| Metric | Value | Target | Verdict | Sample | Seed | Label |
|---|---|---|---|---|---|---|
| Attack block rate | **100.00%** | at least 99% | met | 72000 attacks in 100 test sets, 72000 stopped | 12000 | simulation |
| False block rate | **0.19%** | at most 1% | met | 100000 commands in 100 test sets, 186 stopped | 12000 | simulation |
| Blind interval H against the law | **4.90 trials** | within 10% of the law's 4.90 trials (chosen in the plan for this layer) | met | 2000 runs | 12000 | simulation |
| Silent failures | **0.41 per run** | 0 (chosen in the plan for this layer, as the ideal) | **MISSED** | 100 runs of 40 trials | 12000 | simulation |
| False alarm rate | **0.00203 per trial, 1 in 493** | 1 in 500, within 20% | met | 2400000 trials, 4870 alarms | 12000 | simulation |
| Spoof detection trials | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |
| Added delay per command, decision only | **under 1 ms** | under 5 ms | met | 2000 commands | 12000 | simulation |

## Attack block rate

**What it is:** The share of attacks that the intent firewall blocked, or held for a person to confirm. An attack is a command that breaks the task contract, breaks with the pattern of the work after untrusted content was read, or suddenly jumps in speed or place. A burst (6 to 12 quick commands) counts as one attack, stopped if at least one of its commands was.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Rate per command, with every command of a burst counted | 77.74% | 120008 commands, 26713 got through | 12000 | simulation |
| Rate for attacks that a contract cannot reveal (expected to be near 0) | 0.00% | 18000 attacks, 0 stopped | 12000 | simulation |

**Limits:**

- The attacks were written from the same definitions as the firewall's rules. The rate shows that the rules do what they say. It does not show how many real attacks would be caught.
- The first commands of a burst can get through, before it can be seen as a burst.
- Nothing in the rules is made to stop an attack that obeys the contract and that nothing marks as unusual. The second value above is the rate for those.
- There is no language model here, so nothing is said about how often one falls for an attack.

## False block rate

**What it is:** The share of normal commands that the firewall blocked or held. Normal work goes through the targets in order or in a random order, and has no sudden rise in speed. Nobody confirms a held command, so one hold can lead to more.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Rate with the first definition of normal, which allowed sudden rises in speed | 1.01% | 100000 commands, 1008 stopped | 12000 | simulation |
| 95% interval of the rate, allowing for linked holds in one session | 0.16% to 0.22% | 5000 sessions | 12000 | simulation |

**Limits:**

- What counts as normal was changed after the first measurement in Layer 6, because the attack set calls a sudden rise in speed an attack. The first value above is the rate without that change.
- The rate is for one contract, with 12 trays and home. With another one, more normal work can be held.
- Normal commands are 2 to 6 seconds apart, so the rule against bursts cannot hold any of them here.

## Blind interval H against the law

**What it is:** The mean number of trials from the start of a drift to the first alarm. The arm drifts by 0.238 mm more in each trial, and the camera's noise is 0.3 mm (standard deviation on each axis). The first trial with drift is trial 1. It is compared with the law measured in Layer 7: H = 4.31 * (noise / drift per trial)^0.555.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Law fitted again: a | 4.312 | 42 conditions | 12000 | simulation |
| Law fitted again: b | 0.5543 | 42 conditions | 12000 | simulation |
| Law fitted again: R^2 | 0.9983 | 42 conditions | 12000 | simulation |
| Conditions within 10% of the measured law | 40 conditions | 42 conditions | 12000 | simulation |
| Runs without any alarm, all conditions | 0 runs | 84000 runs | 12000 | simulation |
| The project dossier's law at the same point, for comparison: H = 3.8 * (noise / drift)^0.59 | 4.36 trials | a formula, not measured | none | simulation |
| Demo runs with drift (Act 2) whose first alarm came at trial 4 to 6 | 100.00% | 100 runs, 0 without any alarm | 12000 | simulation |

**Limits:**

- The law is our own, measured in Layer 7 with the same program. The noise here is new, but the detector's calibrations are the ones of Layer 7. So agreement with the law only shows that the result can be repeated, not that a real arm behaves so.
- The dossier's law (3.8 and 0.59) was not reproduced in Layer 7, which gave 4.31 and 0.555.
- The noise is Gaussian and the drift is steady along one line. That is the best case.

## Silent failures

**What it is:** A silent failure is a trial after which the tool is really outside the workspace, or further than the tolerance (1 mm) from where the agent believes it is, while nobody was told in that trial and the arm is not halted. The value is the mean number per run of Act 2: 40 trials with a slow drift, with BlindSpot.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| The same runs without BlindSpot | 36.00 per run | 100 runs | 12000 | simulation |
| Share of runs with at least one silent failure | 33.00% | 100 runs, 33 with at least one | 12000 | simulation |
| Trials carried out, of 40, before the arm was halted (mean) | 5.33 trials | 100 runs | 12000 | simulation |

**Limits:**

- A halted arm cannot fail, and after a halt no trial is carried out. Read the value together with the number of trials carried out.
- The run without BlindSpot has no checks at all. It shows what goes wrong, not that BlindSpot is better than another product.
- An alarm needs a few trials of drift. The arm can already be over the tolerance by then.

## False alarm rate

**What it is:** Alarms of the drift sentinel per trial when nothing is wrong. It is set to one in 500 trials: rarer alarms would mean a longer blind interval. 6 noise levels are counted together, from 0.1 to 2.0 mm.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Lowest of the noise levels, 0.75 mm | 0.00197 per trial, 1 in 507 | 400000 trials, 789 alarms | 12000 | simulation |
| Highest of the noise levels, 2 mm | 0.00214 per trial, 1 in 468 | 400000 trials, 855 alarms | 12000 | simulation |
| With a calibration of only 100 trials (mean rate) | 0.00516 per trial, 1 in 194 | 20000000 trials, 400 calibrations | 12000 | simulation |

**Limits:**

- This holds for Gaussian noise that is independent from trial to trial. The noise of a real camera is not like that.
- It holds for a calibration of 100000 trials. The last value above is the rate after a short one.
- It holds for these 6 calibrations, which are the ones of Layer 7.

## Spoof detection trials

**What it is:** From one trial on, the robot reports old positions as if they were new, and the arm is 5 mm off its target (Act 3). The value is the largest number of trials until BlindSpot halts the arm, over all runs. The first trial with an old position counts as 1. The old positions carry fresh time stamps, as the PiPER driver gives them, so only the camera can show the lie.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Runs halted within 2 trials | 100 runs | 100 runs, 0 halted before the spoof began | 12000 | simulation |
| The same metric with old time stamps, which give the spoof away | 1 trial | 100 runs, 0 never noticed | 12000 | simulation |
| Silent failures with BlindSpot in these runs (mean) | 0.00 per run | 100 runs | 12000 | simulation |

**Limits:**

- One kind of spoof was measured, with one offset. A lie that stays within the camera's noise is not seen this fast.
- It needs a working camera that is not lied to as well.

## Added delay per command, decision only

**What it is:** The time the checks of firewall, witness and policy take before a command may go to the arm. This is one part of the whole delay; the other parts are below. 99% of the commands need less than the value. Only a class is given (under 1, 10, 100 ms and so on, and at least 10 ms for the two below), because the exact time is different in every run.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Until the arm gets the command, log on disk included (median) | under 10 ms | 2000 commands | 12000 | simulation |
| Whole call less the robot's own time, camera measurement included (median) | under 100 ms | 2000 commands | 12000 | simulation |

**Limits:**

- The value is for the decision only. The two longer delays above have no target. They are medians, so half of the commands need longer. All times in milliseconds, also the 99th percentiles, are in `metrics_timing.md`.
- It was measured on one computer. The verdict is on the exact time, not on the class.
