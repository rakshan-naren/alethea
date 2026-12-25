# Layer 3.1: Local dashboard and visual proof of the driver interface
Goal: show in a real browser that Layer 3 actually works, with screenshots backed by assertions.

Build:
- A local dashboard: python -m blindspot.dashboard, bound to 127.0.0.1 only. Use a simple framework (FastAPI or Flask) or the stdlib. Every value shown must come live from the real Layer 3 code paths (make_robot, SimBackend, PiperBackend with the mocked SDK). Nothing may be hard-coded to look right.
- Pages:
  1. Overview: selected backend, connection status, loaded contract (workspace, speed cap, allowed targets).
  2. Live state: joint angles, current, temperature and timestamps. A missing reading is shown as "MISSING (None)", never 0. Joints with unreliable current are visibly flagged.
  3. Command console with buttons for a scripted sequence: a valid move (accepted), a move outside the workspace (refused, reason shown), a move above the speed cap (refused), an unknown target (refused). Each shows the returned Decision.
  4. Fault injection (SimBackend): toggle drift, replayed readings, stale readings and missing readings. Show claimed vs true position diverging under drift, and missing fields shown as None.
  5. PiPER (mocked): a banner reading "MOCKED SDK - NOT REAL HARDWARE". Run the same command sequence against the mocked PiperBackend. Also show make_robot("piper") with no hardware failing fast with its error message.
  6. Tests: runs the Layer 3 test suite and shows pass/fail counts.
- scripts/visual_proof.py using Playwright (pip install playwright, then python -m playwright install chromium). It starts the dashboard, visits every page, performs every action, and saves a screenshot of each state to proof/layer3/NN_short_name.png. Before each screenshot it asserts that the page shows the expected value (e.g. "REFUSED" and the workspace reason, "MISSING (None)", the mocked banner). If any assertion fails, the script fails.
- The script writes proof/layer3/PROOF.md: a table of screenshot file, what it shows, and the assertion that passed.
- One command does everything: python scripts/visual_proof.py

Acceptance criteria:
- visual_proof.py runs end to end with all assertions passing, and at least 12 screenshots are produced.
- The reviewer confirms no displayed value is hard-coded or faked and that the dashboard only listens on 127.0.0.1.
- The verifier opens every screenshot and confirms that each one actually shows what PROOF.md says it shows. Any mismatch is a FAIL.
- The PiPER pages are clearly labelled as mocked. Nothing claims real hardware was used.
- All earlier tests still pass. Ruff is clean.
