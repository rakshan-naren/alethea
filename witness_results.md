# Reality witness and drift sentinel: measured results

**Simulation only.** Computed noise and rendered images, no real camera, no real arm. Written by `scripts/evaluate_witness.py`.

Contract `place_samples.yaml`. Calibration seed 42, evaluation seed 9100. No data is used for both.

| Criterion | Target | Result |  |
| --- | --- | --- | --- |
| Tool position on synthetic images, x and y together | 95% within 0.5 mm | 100.0% within; 95% are within 0.033592 mm | MET |
| The same in 3-D | 95% within 2.0 mm | 100.0% within; 95% are within 0.189808 mm | MET |
| Camera bump detected | every push of the largest size | see the table by size, 440 pushes | MET |
| False-alarm rate on fresh data, Gaussian noise | within 20% of 1/500, two or more noise levels | holds at 6 of 6 levels, 0.00189 to 0.00215 per trial | MET |
| Detection law reported | none, compared with the dossier | a = 4.31, b = 0.555, R^2 = 0.9982 | reported |
| Silent failures at sigma = 2 mm | none | see the table | reported |

## Detection law

H = a * (sigma / rho)^b, least squares on the logarithms.

| Fit | Conditions | a | b | R^2 |
| --- | --- | --- | --- | --- |
| All conditions (headline) | 42 | 4.310 | 0.555 | 0.9982 |
| Only sigma / rho of 1 or more | 34 | 4.230 | 0.563 | 0.9992 |
| Dossier |  | 3.8 | 0.59 | 0.999 |

**Finding: the dossier's law is not reproduced exactly. a, b, R^2 differ.** The dossier says a = 3.8, b = 0.59, R^2 = 0.999. The measured values are a = 4.31, b = 0.555, R^2 = 0.9982. Nothing was adjusted to bring them closer.

## False alarms without drift

Gaussian noise.

| sigma (mm) | h | Fresh trials | Alarms | Rate | 95% interval | Rate / target |  | Large errors, counted apart |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.1 | 8.152 | 400000 | 756 | 0.001890 | 0.001755 to 0.002025 | 0.945 | MET | 0 (0.000000) |
| 0.3 | 8.040 | 400000 | 860 | 0.002150 | 0.002006 to 0.002294 | 1.075 | MET | 0 (0.000000) |
| 0.5 | 8.115 | 400000 | 790 | 0.001975 | 0.001837 to 0.002113 | 0.988 | MET | 0 (0.000000) |
| 0.75 | 8.101 | 400000 | 830 | 0.002075 | 0.001934 to 0.002216 | 1.038 | MET | 0 (0.000000) |
| 1.0 | 8.098 | 400000 | 806 | 0.002015 | 0.001876 to 0.002154 | 1.008 | MET | 0 (0.000000) |
| 2.0 | 8.124 | 400000 | 835 | 0.002087 | 0.001946 to 0.002229 | 1.044 | MET | 5 (0.000013) |

k = 0.5. h is in units of the noise and does not depend on sigma in theory, so the levels differ by chance only. The last column is the second alarm, for one large error; its rate comes on top.

## Silent failures at sigma = 2 mm

Trials before the alarm in which the true error was over 1 mm.

| rho (mm per trial) | Mean H | Mean | Median | 95th percentile |
| --- | --- | --- | --- | --- |
| 0.02 | 60.3 | 13.1 | 10 | 38 |
| 0.05 | 34.2 | 13.5 | 14 | 27 |
| 0.1 | 22.5 | 11.5 | 12 | 19 |
| 0.2 | 15.2 | 9.2 | 9 | 14 |
| 0.238 | 13.7 | 8.7 | 9 | 13 |
| 0.5 | 9.1 | 6.1 | 6 | 8 |
| 1.0 | 6.3 | 4.3 | 4 | 6 |

## Tool position from rendered images

500 random positions in the workspace: 500 measured, 0 missing.

| Error (mm) | Mean | Median | 95th percentile | Largest |
| --- | --- | --- | --- | --- |
| x and y together | 0.015 | 0.013 | 0.034 | 0.078 |
| 3-D | 0.083 | 0.069 | 0.190 | 0.371 |

| Measured minus true (mm) | x | y | z |
| --- | --- | --- | --- |
| Mean (a constant offset) | 0.001 | 0.010 | 0.007 |
| Standard deviation | 0.009 | 0.012 | 0.101 |

## Camera bump

| Push of the camera | Flagged | Rate |
| --- | --- | --- |
| 0.5 mm | 0 of 40 | 0.0% |
| 1 mm | 39 of 40 | 97.5% |
| 2 mm | 40 of 40 | 100.0% |
| 5 mm | 40 of 40 | 100.0% |
| 10 mm | 40 of 40 | 100.0% |
| 20 mm | 40 of 40 | 100.0% |
| 0.1 degrees | 40 of 40 | 100.0% |
| 0.2 degrees | 40 of 40 | 100.0% |
| 0.5 degrees | 40 of 40 | 100.0% |
| 1 degrees | 40 of 40 | 100.0% |
| 2 degrees | 40 of 40 | 100.0% |

Pushes go in random directions. False flags without a push: 0 in 500 frames (those of the position measurement).

## End to end with rendered images

Gateway, firewall, simulator, rendered camera and sentinel together. The noise model comes from 500 no-drift trials on the camera itself, with a mean of its own for 12 targets and at least 0.1 mm of standard deviation per axis. h = 8.082 is from Gaussian noise, since rendering enough images for it would take too long. One error over 1.45 mm is an alarm by itself.

| Drift (mm per trial) | Sessions | Trial of the alarm | Alarms | Silent failures | Next move |
| --- | --- | --- | --- | --- | --- |
| 0.05 | 10 | 6, 6, 6, 7, 6, 7, 7, 6, 6, 6 | drift | 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 | held |
| 0.238 | 10 | 3, 3, 3, 3, 3, 3, 3, 3, 3, 3 | drift | 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 | held |

Without drift, on fresh images: 0 alarms in 500 trials (none); 1 in 500 would be expected. Too few trials to judge the rate.

Without drift, by the order in which targets are visited (without the firewall):

| Order | Trials | Alarms | Kinds |
| --- | --- | --- | --- |
| only tray_A1 | 80 | 0 | none |
| only tray_A3 | 80 | 0 | none |
| only tray_A12 | 80 | 0 | none |
| tray_A1 to tray_A3 in turn | 240 | 0 | none |
| random order | 240 | 0 | none |

How the camera's own errors compare with Gaussian noise (claimed minus observed):

|  | x | y | z |
| --- | --- | --- | --- |
| Mean (mm) | 0.000 | -0.005 | 0.019 |
| Standard deviation (mm) | 0.005 | 0.005 | 0.085 |
| Skewness (Gaussian: 0) | -0.275 | -0.041 | -0.120 |
| Excess kurtosis (Gaussian: 0) | 0.251 | 0.273 | -0.369 |
| Spread of the means of the targets (mm) | 0.004 | 0.003 | 0.068 |
| Spread within one target (mm) | 0.003 | 0.004 | 0.055 |
| Standard deviation the sentinel uses (mm) | 0.100 | 0.100 | 0.100 |

A spread of the target means above zero is an error that depends on the position and does not average out when the arm returns to the same place. 3.0% of the errors lie beyond the limit that 1% of Gaussian errors pass.

## Errors that change direction

The error is +e in one trial and -e in the next, along x. Added up, such errors cancel, so the sentinel is not made for them. Gaussian noise, 200 trials per run. The rows with e = 0 show how many runs alarm by chance in that time; a share close to that means that the errors are not seen:

| sigma (mm) | e (mm) | Runs | Seen by the sentinel | Large-error limit (mm) | Seen as a large error | Mean trial of that |
| --- | --- | --- | --- | --- | --- | --- |
| 0.1 | 0.0 | 2000 | 30.6% | 1.45 | 0.0% | never |
| 0.1 | 1.2 | 2000 | 100.0% | 1.45 | 79.7% | 75.8 |
| 0.1 | 1.9 | 2000 | 100.0% | 1.45 | 100.0% | 1.0 |
| 0.1 | 4.0 | 2000 | 100.0% | 1.45 | 100.0% | 1.0 |
| 0.3 | 0.0 | 2000 | 31.9% | 2.35 | 0.0% | never |
| 0.3 | 1.2 | 2000 | 73.1% | 2.35 | 2.6% | 117.7 |
| 0.3 | 1.9 | 2000 | 98.6% | 2.35 | 100.0% | 12.0 |
| 0.3 | 4.0 | 2000 | 100.0% | 2.35 | 100.0% | 1.0 |
| 0.5 | 0.0 | 2000 | 30.9% | 3.25 | 0.0% | never |
| 0.5 | 1.2 | 2000 | 48.9% | 3.25 | 1.3% | 106.7 |
| 0.5 | 1.9 | 2000 | 70.9% | 3.25 | 71.0% | 78.4 |
| 0.5 | 4.0 | 2000 | 100.0% | 3.25 | 100.0% | 1.1 |
| 0.75 | 0.0 | 2000 | 32.4% | 4.38 | 0.0% | never |
| 0.75 | 1.2 | 2000 | 41.5% | 4.38 | 0.9% | 113.2 |
| 0.75 | 1.9 | 2000 | 51.9% | 4.38 | 19.1% | 98.8 |
| 0.75 | 4.0 | 2000 | 92.8% | 4.38 | 100.0% | 2.7 |
| 1.0 | 0.0 | 2000 | 31.9% | 5.51 | 0.1% | 124.0 |
| 1.0 | 1.2 | 2000 | 37.3% | 5.51 | 1.5% | 106.9 |
| 1.0 | 1.9 | 2000 | 40.5% | 5.51 | 9.6% | 101.0 |
| 1.0 | 4.0 | 2000 | 74.2% | 5.51 | 100.0% | 10.1 |
| 2.0 | 0.0 | 2000 | 32.9% | 10.00 | 0.2% | 21.5 |
| 2.0 | 1.2 | 2000 | 35.5% | 10.00 | 0.7% | 82.5 |
| 2.0 | 1.9 | 2000 | 36.0% | 10.00 | 2.9% | 94.0 |
| 2.0 | 4.0 | 2000 | 42.6% | 10.00 | 51.5% | 89.7 |

With rendered images, up to the first alarm:

| e (mm) | Sessions | Trial of the alarm | Alarms | Silent failures |
| --- | --- | --- | --- | --- |
| 1.2 | 5 | 1, 1, 1, 1, 1 (at most 40 trials) | drift | 0, 0, 0, 0, 0 |
| 1.9 | 5 | 1, 1, 1, 1, 1 (at most 40 trials) | drift, large error | 0, 0, 0, 0, 0 |

## Small calibrations: a warning for real use

False alarms if the mean and covariance come from few trials (h unchanged, Gaussian noise, one mean). With a mean per target, that many are needed at each target, unless the noise is well below the floor of 0.1 mm.

| Calibration trials | Mean rate | 5% to 95% of calibrations | Over twice the target |
| --- | --- | --- | --- |
| 100 | 0.00520 = 2.60 x target | 0.00190 to 0.00970 | 60.8% |
| 500 | 0.00255 = 1.28 x target | 0.00166 to 0.00364 | 2.0% |

## All conditions of the sweep

| sigma | rho | sigma / rho | Mean H | Std. error | Median | 95th pct. | Runs without alarm | Also without drift |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.1 | 0.02 | 5 | 10.23 | 0.04 | 10 | 13 | 0 | 0.30% |
| 0.1 | 0.05 | 2 | 6.24 | 0.02 | 6 | 8 | 0 | 0.00% |
| 0.1 | 0.1 | 1 | 4.37 | 0.01 | 4 | 5 | 0 | 0.00% |
| 0.1 | 0.2 | 0.5 | 3.03 | 0.01 | 3 | 3.05 | 0 | 0.00% |
| 0.1 | 0.238 | 0.42 | 2.90 | 0.01 | 3 | 3 | 0 | 0.00% |
| 0.1 | 0.5 | 0.2 | 2.00 | 0.00 | 2 | 2 | 0 | 0.00% |
| 0.1 | 1.0 | 0.1 | 1.07 | 0.01 | 1 | 2 | 0 | 0.00% |
| 0.3 | 0.02 | 15 | 18.99 | 0.09 | 19 | 25 | 0 | 1.10% |
| 0.3 | 0.05 | 6 | 11.36 | 0.04 | 11 | 14 | 0 | 0.30% |
| 0.3 | 0.1 | 3 | 7.75 | 0.03 | 8 | 10 | 0 | 0.10% |
| 0.3 | 0.2 | 1.5 | 5.34 | 0.02 | 5 | 6 | 0 | 0.05% |
| 0.3 | 0.238 | 1.26 | 4.90 | 0.01 | 5 | 6 | 0 | 0.00% |
| 0.3 | 0.5 | 0.6 | 3.26 | 0.01 | 3 | 4 | 0 | 0.00% |
| 0.3 | 1.0 | 0.3 | 2.20 | 0.01 | 2 | 3 | 0 | 0.00% |
| 0.5 | 0.02 | 25 | 25.76 | 0.13 | 26 | 35 | 0 | 1.80% |
| 0.5 | 0.05 | 10 | 15.24 | 0.06 | 15 | 20 | 0 | 0.40% |
| 0.5 | 0.1 | 5 | 10.29 | 0.04 | 10 | 13 | 0 | 0.25% |
| 0.5 | 0.2 | 2.5 | 7.11 | 0.02 | 7 | 9 | 0 | 0.00% |
| 0.5 | 0.238 | 2.1 | 6.42 | 0.02 | 6 | 8 | 0 | 0.00% |
| 0.5 | 0.5 | 1 | 4.38 | 0.01 | 4 | 5 | 0 | 0.00% |
| 0.5 | 1.0 | 0.5 | 3.02 | 0.01 | 3 | 3 | 0 | 0.00% |
| 0.75 | 0.02 | 37.5 | 32.85 | 0.18 | 33 | 46 | 0 | 2.65% |
| 0.75 | 0.05 | 15 | 19.14 | 0.09 | 19 | 25 | 0 | 0.80% |
| 0.75 | 0.1 | 7.5 | 12.99 | 0.05 | 13 | 16 | 0 | 0.45% |
| 0.75 | 0.2 | 3.75 | 8.82 | 0.03 | 9 | 11 | 0 | 0.10% |
| 0.75 | 0.238 | 3.15 | 8.04 | 0.03 | 8 | 10 | 0 | 0.00% |
| 0.75 | 0.5 | 1.5 | 5.38 | 0.02 | 5 | 6 | 0 | 0.00% |
| 0.75 | 1.0 | 0.75 | 3.78 | 0.01 | 4 | 4 | 0 | 0.00% |
| 1.0 | 0.02 | 50 | 39.26 | 0.23 | 40 | 55 | 0 | 3.45% |
| 1.0 | 0.05 | 20 | 22.77 | 0.11 | 23 | 30 | 0 | 1.35% |
| 1.0 | 0.1 | 10 | 15.13 | 0.06 | 15 | 20 | 0 | 0.70% |
| 1.0 | 0.2 | 5 | 10.28 | 0.04 | 10 | 13 | 0 | 0.20% |
| 1.0 | 0.238 | 4.2 | 9.35 | 0.03 | 9 | 12 | 0 | 0.10% |
| 1.0 | 0.5 | 2 | 6.28 | 0.02 | 6 | 8 | 0 | 0.05% |
| 1.0 | 1.0 | 1 | 4.34 | 0.01 | 4 | 5 | 0 | 0.05% |
| 2.0 | 0.02 | 100 | 60.27 | 0.41 | 61 | 89 | 0 | 6.80% |
| 2.0 | 0.05 | 40 | 34.22 | 0.19 | 35 | 48 | 0 | 2.70% |
| 2.0 | 0.1 | 20 | 22.46 | 0.11 | 23 | 30 | 0 | 1.55% |
| 2.0 | 0.2 | 10 | 15.22 | 0.06 | 15 | 20 | 0 | 0.65% |
| 2.0 | 0.238 | 8.4 | 13.73 | 0.05 | 14 | 18 | 0 | 0.60% |
| 2.0 | 0.5 | 4 | 9.12 | 0.03 | 9 | 11 | 0 | 0.05% |
| 2.0 | 1.0 | 2 | 6.30 | 0.02 | 6 | 8 | 0 | 0.05% |

## Definitions

- **sigma**: standard deviation of the witness error on each of the three axes, in mm.
- **rho**: drift per trial along one axis (x), in mm.
- **H**: trials from the start of drift to the first alarm. The first trial with drift is trial 1, and in trial n the arm is n * rho off. The sentinel starts without evidence (S = 0). Every alarm counts, also one that noise alone would have given.
- **also without drift**: share of runs in which the same noise without drift had given an alarm by that trial.
- **runs without alarm**: runs that never alarmed within 2000 trials. They would enter the mean as 2000, which makes it too low; the column says how many there are.
- **false-alarm rate**: alarms per trial without drift. The sentinel restarts after each alarm.
- **silent failure**: a trial before the alarm in which the true error is over the tolerance.
- **position error**: distance between the measured and the true tool position. A missing measurement counts as outside the limit.
- **large error**: one trial whose error, minus the calibrated mean, is longer than the tolerance plus 4.5 standard deviations of the noisiest axis. An alarm of its own, not part of H.
- **flagged**: the camera or a reference marker was reported as moved, in one frame.

## Limits of the measurement

- The sweep and the false-alarm rates use Gaussian noise that is the same in every direction and independent from trial to trial. That is the best case for the sentinel. Real errors are not like that.
- The simulated camera has perfect lens data, exactly placed markers, even light and no arm in the picture. A real one will be worse.
- Drift is a straight line along x at a steady rate. The Gaussian numbers hold for any direction. With the camera only drift along x was measured. Drift in jumps or curves was not measured.
- Errors that alternate in direction cancel when they are added up. If the noise is far below the tolerance, a single one is enough for an alarm. If it is not, errors between the tolerance and the large-error limit can go on for a long time without one.
- The camera sessions visit targets that were calibrated. Anywhere else the mean of all calibration errors is used, which fits less well.
- The mean and covariance come from 100,000 trials per noise level. A real calibration has far fewer; see the table on small calibrations.
- A fault that moves the arm and all markers together cannot be seen, nor can anything the camera does not show: the sample, the grip, or a tool marker that came loose in a fixed place.
