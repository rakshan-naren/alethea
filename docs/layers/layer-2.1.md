# Layer 2.1: Calibration fix
Problem: the placeholder CUSUM used one global threshold tuned at sigma = 0.3 mm, so high-sigma rows were dominated by false alarms and the fit gave b = 0.05.
Build:
- Calibrate CUSUM slack k and threshold h separately for each sigma, from no-drift runs at that sigma, targeting about 1 false alarm per 500 trials.
- Re-run the sweep (at least 29 conditions), regenerate calibration_results.csv, refit H = a * (sigma/rho)^b, and report a, b and R^2. The reference shape from the team's earlier simulation is a ~ 3.8, b ~ 0.59, R^2 ~ 0.999, but do not tune anything toward it.
- Record per row whether detection was a true detection or a false alarm.
Acceptance criteria:
- A test shows the false-alarm rate is within about 400-650 trials per alarm at two different sigmas, measured on fresh data not used for calibration.
- The sweep has at least 29 rows, with fewer than 10% of rows ending in a false alarm.
- a, b, R^2 and the false-alarm row count are reported in DECISIONS.md and the report.
- The full MCUSUM sentinel is NOT built here (that is Layer 7).
