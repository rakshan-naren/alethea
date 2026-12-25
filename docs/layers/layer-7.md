# Layer 7: Reality witness and drift sentinel
Goal: compare what the robot claims with what an independent witness observes, and accumulate evidence across trials.
Build:
- Camera abstraction with a SimCamera (rendered synthetic frames) and a real-camera backend (OpenCV VideoCapture). The real camera is UNVERIFIED and only tested via mocks or synthetic frames.
- ArUco tool-position measurement with OpenCV, plus fixed table reference markers. If the reference markers move, flag camera bumped.
- Physics consistency checks using only the signals each joint actually provides. Skip current checks on joints flagged unreliable.
- One witness error per trial: claimed vs observed position.
- MCUSUM sentinel over witness errors, with thresholds calibrated per noise level on separate calibration data for about 1 false alarm per 500 trials.
- Re-run the sigma/rho sweep with the real sentinel and fit H = a * (sigma/rho)^b. Report a, b, R^2 honestly.
Acceptance criteria:
- ArUco measurement on synthetic frames recovers known positions within a stated error.
- A camera-bump test is detected.
- The false-alarm rate holds on fresh no-drift data at two or more noise levels.
- The detection-law fit is reported. If it differs from the dossier's 3.8, 0.59 and R^2 0.999, that is stated plainly as a finding.
- Silent failures (out-of-tolerance trials before alarm) are reported at sigma = 2 mm.
