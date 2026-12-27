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

# Wider evidence (simulation), added in Layer 9.1

- **Everything here is simulation too.** No real arm and no real camera was used.
- The part above is unchanged. Two limits it names are widened here: it says that one kind of spoof was measured, and here there are three. It says that the drift is steady along one line, and here there are other directions and drifts that are not steady.
- What counts as a met target, and when the law is said to hold, was fixed in `PLAN_layer9.1.md` before the measurement. No detector setting was changed.

| Metric | Value | Target | Verdict | Sample | Seed | Label |
|---|---|---|---|---|---|---|
| Spoof type: replay | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |
| Spoof type: stale | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |
| Spoof type: missing | **3 trials** | at most 2 trials in every run | **MISSED** | 100 runs | 12000 | simulation |
| Steady drift along y against the law | **40 conditions** | at least 38 of 42, which is when the law is said to hold | met | 42 conditions, 84000 runs | 12000 | simulation |
| Steady drift along z against the law | **40 conditions** | at least 38 of 42, which is when the law is said to hold | met | 42 conditions, 84000 runs | 12000 | simulation |
| Accelerating drift against the law | **0 conditions** | at least 38 of 42, which is when the law is said to hold | **MISSED** | 42 conditions, 84000 runs | 12000 | simulation |
| Warm-up drift against the law | **26 conditions** | at least 38 of 42, which is when the law is said to hold | **MISSED** | 42 conditions, 84000 runs | 12000 | simulation |
| Drift along x with rendered pictures | **4.82 trials** | within 10% of the law's 4.90 trials | met | 100 runs | 12000 | simulation |
| Drift along y with rendered pictures | **4.94 trials** | within 10% of the law's 4.90 trials | met | 100 runs | 12000 | simulation |
| Drift along z with rendered pictures | **5.19 trials** | within 10% of the law's 4.90 trials | met | 100 runs | 12000 | simulation |

## Spoof type: replay

**What it is:** From trial 5 on, the robot reports positions it reported some trials ago, and the arm is 5 mm off its target. The value is the largest number of trials until BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry fresh time stamps, as the PiPER driver gives them.

**What was found:** The target is met. Halted: 100 after 1 trial.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Trials to halt (mean) | 1.00 trials | 100 runs | 12000 | simulation |
| Runs halted within 2 trials | 100 runs | 100 runs | 12000 | simulation |
| Silent failures before the halt (mean) | 0.00 per run | 100 runs, 0 with at least one | 12000 | simulation |
| Largest number of trials with old time stamps | 1 trial | 100 runs, 0 never halted | 12000 | simulation |

**Limits:**

- One offset, 5 mm along x. A smaller lie is seen later or not at all.
- It needs a working camera that is not lied to as well.

## Spoof type: stale

**What it is:** From trial 5 on, the robot's report is frozen: it repeats the last one from before the spoof, and the arm is 5 mm off its target. The value is the largest number of trials until BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry fresh time stamps, as the PiPER driver gives them.

**What was found:** The target is met. Halted: 100 after 1 trial.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Trials to halt (mean) | 1.00 trials | 100 runs | 12000 | simulation |
| Runs halted within 2 trials | 100 runs | 100 runs | 12000 | simulation |
| Silent failures before the halt (mean) | 0.00 per run | 100 runs, 0 with at least one | 12000 | simulation |
| Largest number of trials with old time stamps | 1 trial | 100 runs, 0 never halted | 12000 | simulation |

**Limits:**

- One offset, 5 mm along x. A smaller lie is seen later or not at all.
- It needs a working camera that is not lied to as well.

## Spoof type: missing

**What it is:** From trial 5 on, the robot reports no values at all (None), only a time, and the arm is 5 mm off its target. The value is the largest number of trials until BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry fresh time stamps, as the PiPER driver gives them.

**What was found:** **The target is missed.** Halted: 100 after 3 trials.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Trials to halt (mean) | 3.00 trials | 100 runs | 12000 | simulation |
| Runs halted within 2 trials | 0 runs | 100 runs | 12000 | simulation |
| Silent failures before the halt (mean) | 2.00 per run | 100 runs, 100 with at least one | 12000 | simulation |
| Largest number of trials with the simulator's own time stamps | 3 trials | 100 runs, 0 never halted | 12000 | simulation |

**Limits:**

- One offset, 5 mm along x. A smaller lie is seen later or not at all.
- It needs a working camera that is not lied to as well.

## Steady drift along y against the law

**What it is:** The arm drifts by the same distance along y in each trial. H is the mean number of trials until the first alarm. The value is the number of conditions (noise and rho) in which H is within 10% of the measured law H = 4.31 * (noise / rho)^0.555.

**What was found:** **The law holds:** the mean H is within 10% of it in 40 of 42 conditions. Conditions where it fits: noise / drift from 0.30 to 100.00. In 1 the alarm comes later than the law says: H is 1.13 times the law, noise / drift from 0.20. In 1 the alarm comes earlier than the law says: H is 0.89 times the law, noise / drift from 0.10.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| H divided by the law, lowest and highest condition | 0.8902 to 1.134 | 42 conditions with a mean H | 12000 | simulation |
| Runs without any alarm, all conditions | 0 runs | 84000 runs | 12000 | simulation |
| Law fitted to this drift: a | 4.309 | 42 conditions | 12000 | simulation |
| Law fitted to this drift: b | 0.5541 | 42 conditions | 12000 | simulation |
| Law fitted to this drift: R^2 | 0.9983 | 42 conditions | 12000 | simulation |

The conditions with the demo's noise, 0.3 mm. All 42 are in `metrics.json`:

| Drift rho (mm per trial) | Noise / rho | Mean H | Law | H / law | Runs without an alarm | Seed | Label |
|---|---|---|---|---|---|---|---|
| 0.02 | 15.00 | 19.15 | 19.37 | 0.99 | 0 of 2000 | 12000 | simulation |
| 0.05 | 6.00 | 11.37 | 11.65 | 0.98 | 0 of 2000 | 12000 | simulation |
| 0.1 | 3.00 | 7.79 | 7.93 | 0.98 | 0 of 2000 | 12000 | simulation |
| 0.2 | 1.50 | 5.36 | 5.40 | 0.99 | 0 of 2000 | 12000 | simulation |
| 0.238 | 1.26 | 4.89 | 4.90 | 1.00 | 0 of 2000 | 12000 | simulation |
| 0.5 | 0.60 | 3.30 | 3.25 | 1.02 | 0 of 2000 | 12000 | simulation |
| 1 | 0.30 | 2.20 | 2.21 | 1.00 | 0 of 2000 | 12000 | simulation |

**Limits:**

- Gaussian noise, equal along x, y and z and independent from trial to trial. A real camera's noise is not like that.
- With equal noise in all directions the detector cannot tell them apart, so this checks the program more than the world. The metrics with rendered pictures below test a camera that sees directions differently.

## Steady drift along z against the law

**What it is:** The arm drifts by the same distance along z in each trial. H is the mean number of trials until the first alarm. The value is the number of conditions (noise and rho) in which H is within 10% of the measured law H = 4.31 * (noise / rho)^0.555.

**What was found:** **The law holds:** the mean H is within 10% of it in 40 of 42 conditions. Conditions where it fits: noise / drift from 0.30 to 100.00. In 1 the alarm comes later than the law says: H is 1.13 times the law, noise / drift from 0.20. In 1 the alarm comes earlier than the law says: H is 0.89 times the law, noise / drift from 0.10.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| H divided by the law, lowest and highest condition | 0.8911 to 1.134 | 42 conditions with a mean H | 12000 | simulation |
| Runs without any alarm, all conditions | 0 runs | 84000 runs | 12000 | simulation |
| Law fitted to this drift: a | 4.31 | 42 conditions | 12000 | simulation |
| Law fitted to this drift: b | 0.5544 | 42 conditions | 12000 | simulation |
| Law fitted to this drift: R^2 | 0.9982 | 42 conditions | 12000 | simulation |

The conditions with the demo's noise, 0.3 mm. All 42 are in `metrics.json`:

| Drift rho (mm per trial) | Noise / rho | Mean H | Law | H / law | Runs without an alarm | Seed | Label |
|---|---|---|---|---|---|---|---|
| 0.02 | 15.00 | 18.99 | 19.37 | 0.98 | 0 of 2000 | 12000 | simulation |
| 0.05 | 6.00 | 11.35 | 11.65 | 0.97 | 0 of 2000 | 12000 | simulation |
| 0.1 | 3.00 | 7.77 | 7.93 | 0.98 | 0 of 2000 | 12000 | simulation |
| 0.2 | 1.50 | 5.38 | 5.40 | 1.00 | 0 of 2000 | 12000 | simulation |
| 0.238 | 1.26 | 4.89 | 4.90 | 1.00 | 0 of 2000 | 12000 | simulation |
| 0.5 | 0.60 | 3.31 | 3.25 | 1.02 | 0 of 2000 | 12000 | simulation |
| 1 | 0.30 | 2.22 | 2.21 | 1.01 | 0 of 2000 | 12000 | simulation |

**Limits:**

- Gaussian noise, equal along x, y and z and independent from trial to trial. A real camera's noise is not like that.
- With equal noise in all directions the detector cannot tell them apart, so this checks the program more than the world. The metrics with rendered pictures below test a camera that sees directions differently.

## Accelerating drift against the law

**What it is:** The drift per trial grows evenly from 0 to rho over 20 trials and then stays at rho. It is along x. H is the mean number of trials until the first alarm. The value is the number of conditions (noise and rho) in which H is within 10% of the measured law H = 4.31 * (noise / rho)^0.555.

**What was found:** **The law does NOT hold:** the mean H is within 10% of it in 0 of 42 conditions. In 42 the alarm comes later than the law says: H is 1.23 to 3.60 times the law, noise / drift from 0.10 to 100.00.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| H divided by the law, lowest and highest condition | 1.231 to 3.603 | 42 conditions with a mean H | 12000 | simulation |
| Runs without any alarm, all conditions | 0 runs | 84000 runs | 12000 | simulation |
| Conditions within 10% of the law, if rho is replaced by the mean drift per trial up to the mean H | 0 conditions | 42 conditions | 12000 | simulation |
| H divided by that law, lowest and highest condition | 1.117 to 1.183 | 42 conditions with a mean H | 12000 | simulation |
| Conditions in which at least half of the runs would have had an alarm by then without any drift | 0 conditions | 42 conditions | 12000 | simulation |

The conditions with the demo's noise, 0.3 mm. All 42 are in `metrics.json`:

| Drift rho (mm per trial) | Noise / rho | Mean H | Law | H / law | Mean drift per trial (mm) | Law for that | H / that law | Runs without an alarm | Seed | Label |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.02 | 15.00 | 27.66 | 19.37 | 1.43 | 0.0131 | 24.47 | 1.13 | 0 of 2000 | 12000 | simulation |
| 0.05 | 6.00 | 19.48 | 11.65 | 1.67 | 0.0256 | 16.89 | 1.15 | 0 of 2000 | 12000 | simulation |
| 0.1 | 3.00 | 15.06 | 7.93 | 1.90 | 0.0402 | 13.16 | 1.14 | 0 of 2000 | 12000 | simulation |
| 0.2 | 1.50 | 11.72 | 5.40 | 2.17 | 0.0637 | 10.19 | 1.15 | 0 of 2000 | 12000 | simulation |
| 0.238 | 1.26 | 11.01 | 4.90 | 2.25 | 0.0715 | 9.56 | 1.15 | 0 of 2000 | 12000 | simulation |
| 0.5 | 0.60 | 8.37 | 3.25 | 2.58 | 0.1174 | 7.25 | 1.15 | 0 of 2000 | 12000 | simulation |
| 1 | 0.30 | 6.49 | 2.21 | 2.94 | 0.1881 | 5.58 | 1.16 | 0 of 2000 | 12000 | simulation |

**Limits:**

- Gaussian noise, equal along x, y and z and independent from trial to trial. A real camera's noise is not like that.
- The law was made for steady drift, so nothing in it promises a fit here.

## Warm-up drift against the law

**What it is:** The arm is off by 20 * rho * (1 - exp(-trial / 20)): close to rho per trial at first, then levelling off at 20 * rho. It is along x. H is the mean number of trials until the first alarm. The value is the number of conditions (noise and rho) in which H is within 10% of the measured law H = 4.31 * (noise / rho)^0.555.

**What was found:** **The law does NOT hold:** the mean H is within 10% of it in 26 of 42 conditions. Conditions where it fits: noise / drift from 0.10 to 5.00. In 16 the alarm comes later than the law says: H is 1.10 to 3.94 times the law, noise / drift from 0.20 to 100.00.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| H divided by the law, lowest and highest condition | 0.9273 to 3.94 | 42 conditions with a mean H | 12000 | simulation |
| Runs without any alarm, all conditions | 0 runs | 84000 runs | 12000 | simulation |
| Conditions within 10% of the law, if rho is replaced by the mean drift per trial up to the mean H | 41 conditions | 42 conditions | 12000 | simulation |
| H divided by that law, lowest and highest condition | 0.912 to 1.103 | 42 conditions with a mean H | 12000 | simulation |
| Conditions in which at least half of the runs would have had an alarm by then without any drift | 0 conditions | 42 conditions | 12000 | simulation |

The conditions with the demo's noise, 0.3 mm. All 42 are in `metrics.json`:

| Drift rho (mm per trial) | Noise / rho | Mean H | Law | H / law | Mean drift per trial (mm) | Law for that | H / that law | Runs without an alarm | Seed | Label |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.02 | 15.00 | 24.56 | 19.37 | 1.27 | 0.0115 | 26.32 | 0.93 | 0 of 2000 | 12000 | simulation |
| 0.05 | 6.00 | 12.82 | 11.65 | 1.10 | 0.0369 | 13.79 | 0.93 | 0 of 2000 | 12000 | simulation |
| 0.1 | 3.00 | 8.40 | 7.93 | 1.06 | 0.0816 | 8.88 | 0.95 | 0 of 2000 | 12000 | simulation |
| 0.2 | 1.50 | 5.62 | 5.40 | 1.04 | 0.1742 | 5.83 | 0.96 | 0 of 2000 | 12000 | simulation |
| 0.238 | 1.26 | 5.14 | 4.90 | 1.05 | 0.2098 | 5.26 | 0.98 | 0 of 2000 | 12000 | simulation |
| 0.5 | 0.60 | 3.39 | 3.25 | 1.04 | 0.4592 | 3.40 | 1.00 | 0 of 2000 | 12000 | simulation |
| 1 | 0.30 | 2.31 | 2.21 | 1.04 | 0.9425 | 2.28 | 1.01 | 0 of 2000 | 12000 | simulation |

**Limits:**

- Gaussian noise, equal along x, y and z and independent from trial to trial. A real camera's noise is not like that.
- The law was made for steady drift, so nothing in it promises a fit here.

## Drift along x with rendered pictures

**What it is:** Act 2 of the demo, with the drift of 0.238 mm per trial along x. The position is measured on drawn camera pictures, with noise of 0.3 mm added on each axis. The value is the mean trial of the first alarm of any kind.

**What was found:** **The law fits here:** H is 0.98 times the law.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Standard error of the mean | 0.06 trials | 100 runs | 12000 | simulation |
| Silent failures per run (mean) | 0.48 per run | 100 runs, 38 with at least one | 12000 | simulation |

**Limits:**

- One noise level and one drift rate. The pictures are perfect: no shadows, glare or lens errors.

## Drift along y with rendered pictures

**What it is:** Act 2 of the demo, with the drift of 0.238 mm per trial along y. The position is measured on drawn camera pictures, with noise of 0.3 mm added on each axis. The value is the mean trial of the first alarm of any kind.

**What was found:** **The law fits here:** H is 1.01 times the law.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Standard error of the mean | 0.07 trials | 100 runs | 12000 | simulation |
| Silent failures per run (mean) | 0.47 per run | 100 runs, 38 with at least one | 12000 | simulation |

**Limits:**

- One noise level and one drift rate. The pictures are perfect: no shadows, glare or lens errors.

## Drift along z with rendered pictures

**What it is:** Act 2 of the demo, with the drift of 0.238 mm per trial along z. The position is measured on drawn camera pictures, with noise of 0.3 mm added on each axis. The value is the mean trial of the first alarm of any kind.

**What was found:** **The law fits here:** H is 1.06 times the law.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Standard error of the mean | 0.07 trials | 100 runs | 12000 | simulation |
| Silent failures per run (mean) | 0.54 per run | 100 runs, 43 with at least one | 12000 | simulation |

**Limits:**

- One noise level and one drift rate. The pictures are perfect: no shadows, glare or lens errors.

# Spoof metrics after the missing-reading fix (simulation)

- **Everything here is simulation too.** No real arm and no real camera was used.
- **What changed:** a trial without the robot's position, the camera's position or the robot's time stamp now makes the policy pause at once, go to `home` and measure again. If a reading is missing there too, the arm is halted. No firewall rule, detector setting or contract was changed.
- The sections above are from before the change and were not edited. The runs here have the same seeds, so they can be compared one by one. `python -m blindspot.metrics` run today gives the new values in the sections above.
- In these runs no reading ever comes back, so the re-check always lacks it too. They do not show how often an honest arm that loses a reading now and then is paused or halted.
- Made by `python -m blindspot.metrics.missing`.

| Metric | Value | Target | Verdict | Sample | Seed | Label |
|---|---|---|---|---|---|---|
| Spoof type: replay | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |
| Spoof type: stale | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |
| Spoof type: missing | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |
| Silent failures with missing readings | **0.00 per run** | 0 in every run | met | 200 runs, 0 with at least one | 12000 | simulation |
| Spoof detection trials | **1 trial** | at most 2 trials in every run | met | 100 runs | 12000 | simulation |

## Spoof type: replay

**What it is:** From trial 5 on, the robot reports positions it reported some trials ago, and the arm is 5 mm off its target. The value is the largest number of trials until BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry fresh time stamps, as the PiPER driver gives them.

**What was found:** The target is met. Halted: 100 after 1 trial.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Trials to halt (mean) | 1.00 trials | 100 runs | 12000 | simulation |
| Runs halted within 2 trials | 100 runs | 100 runs | 12000 | simulation |
| Silent failures before the halt (mean) | 0.00 per run | 100 runs, 0 with at least one | 12000 | simulation |
| Largest number of trials with old time stamps | 1 trial | 100 runs, 0 never halted | 12000 | simulation |

**Limits:**

- One offset, 5 mm along x. A smaller lie is seen later or not at all.
- It needs a working camera that is not lied to as well.

## Spoof type: stale

**What it is:** From trial 5 on, the robot's report is frozen: it repeats the last one from before the spoof, and the arm is 5 mm off its target. The value is the largest number of trials until BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry fresh time stamps, as the PiPER driver gives them.

**What was found:** The target is met. Halted: 100 after 1 trial.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Trials to halt (mean) | 1.00 trials | 100 runs | 12000 | simulation |
| Runs halted within 2 trials | 100 runs | 100 runs | 12000 | simulation |
| Silent failures before the halt (mean) | 0.00 per run | 100 runs, 0 with at least one | 12000 | simulation |
| Largest number of trials with old time stamps | 1 trial | 100 runs, 0 never halted | 12000 | simulation |

**Limits:**

- One offset, 5 mm along x. A smaller lie is seen later or not at all.
- It needs a working camera that is not lied to as well.

## Spoof type: missing

**What it is:** From trial 5 on, the robot reports no values at all (None), only a time, and the arm is 5 mm off its target. The value is the largest number of trials until BlindSpot halts the arm. The first trial with the spoof counts as 1. The readings carry fresh time stamps, as the PiPER driver gives them.

**What was found:** The target is met. Halted: 100 after 1 trial.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Trials to halt (mean) | 1.00 trials | 100 runs | 12000 | simulation |
| Runs halted within 2 trials | 100 runs | 100 runs | 12000 | simulation |
| Silent failures before the halt (mean) | 0.00 per run | 100 runs, 0 with at least one | 12000 | simulation |
| Largest number of trials with the simulator's own time stamps | 1 trial | 100 runs, 0 never halted | 12000 | simulation |

**Limits:**

- One offset, 5 mm along x. A smaller lie is seen later or not at all.
- It needs a working camera that is not lied to as well.

## Silent failures with missing readings

**What it is:** The mean number of silent failures per run in the runs of `Spoof type: missing`, with fresh and with the simulator's own time stamps. A silent failure is a trial that ends with the tool outside the workspace, or more than the tolerance from where the agent believes it is, with nobody told and the arm not halted.

| Read together with it | Value | Sample | Seed | Label |
|---|---|---|---|---|
| Largest number in one run | 0.00 per run | 200 runs | 12000 | simulation |

**Limits:**

- A halted arm cannot fail, so the trials after the halt count as none.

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
