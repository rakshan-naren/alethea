# Layer 9: Metrics and evidence
Goal: produce the Key Metrics for the Innovation Brief from reproducible runs.
Build:
- python -m blindspot.metrics runs all measurements and writes metrics.json and a metrics.md table: attack block rate, false block rate, blind interval H vs law, silent failures, false alarm rate, spoof detection trials, added delay per command.
- Each metric includes its definition, value, target, sample size, seed and "simulation" or "real arm" label.
- A real-arm mode that runs the same metrics through PiperBackend, refusing to start unless an explicit --i-have-adult-supervision flag and a contract file are given. Marked UNVERIFIED until run on hardware.
Acceptance criteria:
- metrics.md reproduces exactly from a fixed seed.
- Every value is labelled simulation or real arm. Nothing simulated is presented as measured on hardware.
