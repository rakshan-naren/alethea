# BlindSpot: project rules for Claude Code

## What this is
BlindSpot is a security and truth layer between an AI agent and a robot arm driver (target arm: AgileX PiPER X, six joints, piper_sdk over CAN). Core idea: attacks (prompt injection) and drift or lying sensors are the same failure, a gap between what the AI believes and what is physically true. Four parts: intent firewall, reality witness, drift sentinel (MCUSUM), black-box hash-chained log. This is a Conrad Challenge 2026-27 entry (Cyber-Technology & Security). The Innovation Stage deadline is 7 Jan 2027.

## Hard rules
- Never ask the user questions mid-run. Choose the most reasonable option and record it in DECISIONS.md with a one-line reason.
- Stay inside this repo. Network only for pip installs of standard packages.
- Exception: Layer 3.1 may download the Playwright Chromium browser.
- Exception: Layer 9.1 may call the Anthropic API, only via the BLINDSPOT_LLM_API_KEY environment variable, max 60 calls total.
- Never fabricate or tune results to hit expected numbers. Report what the data gives. If a target is missed, say so plainly.
- Anything about the real arm, camera or SDK that cannot be confirmed in this environment is marked UNVERIFIED in the code and DECISIONS.md.
- No test or script may move real hardware. Hardware code is tested only against mocks or fakes.
- Missing readings are None, never 0.0. All randomness comes from blindspot/core/config.py (get_rng/set_seed).
- Python 3.11+, typed dataclasses, pytest, ruff. All earlier tests must keep passing.
- Work on exactly one layer per /layer run. Never start the next layer.

## Layer status
Keep this table updated at the end of every /layer run.
| Layer | Name | Status |
|---|---|---|
| 1 | Foundations | Done (ba9b1bb) |
| 2 | Simulation | Done (77d093e) |
| 2.1 | Calibration fix | Done (22cf86a) |
| 3 | Driver interface | Done (9da461d) |
| 3.1 | Local dashboard + visual proof | Done (6ccd08a) |
| 4 | Black-box log | Done (59b8642) |
| 5 | Agent interface (MCP) | Done (a3b6244) |
| 6 | Intent firewall | Done (a73c116) |
| 7 | Reality witness + drift sentinel | Done (e723a82) |
| 8 | Policy engine + three-act demo | Done (d5ed020) |
| 9 | Metrics and evidence | Done (263eea1) |
| 9.1 | Hardening and evidence gaps | Done (016ae80) |

Layer specs live in docs/layers/layer-<N>.md.
