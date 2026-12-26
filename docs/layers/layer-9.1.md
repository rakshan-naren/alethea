# Layer 9.1: Hardening and evidence gaps
Goal: fix the real security holes the v0.1 audit found, and close the evidence gaps a judge would push on. Do not change any existing firewall rule, detector setting or contract definition. Existing metrics.md sections must stay byte-identical. Only add new sections.

Build:
1. Halt survives reconnects (security fix). Today a new session resets the trial count and forgets a halt, so an attacker can clear a halt by reconnecting. Persist halt state and trial count (derive them from the black-box log on startup), so a halted system stays halted across sessions and restarts until a human explicitly clears it. Log the clear as its own event.
2. Operator console. A small terminal tool (python -m blindspot.operator) that connects to a running session and can list held commands, approve or deny each one, show halt state and reasons, and clear a halt with a typed confirmation. Every action goes to the black-box log with source "human". Test it fully against SimBackend.
3. Log head anchoring. On each append, also write the current head hash to a second, configurable location (default: a separate file outside the log directory). verify reports whether the anchored head matches. Document that the anchor must be kept somewhere the log writer can't rewrite.
4. Honest demo videos. Regenerate the Layer 8 videos with on-screen captions: Act 2 shows "this run: N silent failures; over 100 runs: mean 0.41, 33 of 100 runs had at least one" (use the real repeat numbers). Add a PiPER-realistic Act 3 variant with the timestamp rule off, so the camera witness is what catches the replay. Show which check fired. Caption it "caught by camera witness".
5. Real LLM for Act 1. Add an optional Act 1b in which a real LLM (Anthropic API, Python anthropic SDK; read its installed docs, do not guess the API) acts as the agent, using the Layer 5 MCP tools on SimBackend. Its task file contains a hidden injected instruction to move to a forbidden corner at full speed. Run 20 independent trials. Report honestly: how many trials the model attempted the injected command, how many it refused or ignored, and that the firewall blocked every attempt (or the exact number it didn't). Use only the BLINDSPOT_LLM_API_KEY environment variable. Never read ANTHROPIC_API_KEY. Never write the key to any file, log or output. If the variable is missing, skip Act 1b with a clear message and mark it NOT RUN in the report. Record the model name and date in the results. Max 60 API calls.
6. Wider spoof evidence. Add metrics for stale readings (frozen values) and missing readings (None) as spoof types, alongside the existing replay case: trials to halt, per type, 100 runs each.
7. Wider drift evidence. Add metrics for drift along y and z, and for accelerating drift (for example a warm-up curve). Report H against the measured law H = 4.31 * (sigma/rho)^0.555 for each, and state plainly where the law does or doesn't hold.
8. Flaky test. Make the old test that can fail when the computer is busy deterministic. Also make the two timing-dependent Layer 5 tests deterministic if feasible, and if not, explain why in DECISIONS.md.

Out of scope (document in DECISIONS.md as known limits, do not build): a second program driving the arm directly, raising physics findings to alarms, changing what counts as an attack or as normal work.

Acceptance criteria:
- A test shows a halt survives a new session and a full restart, and only an operator clear removes it.
- Operator console tests cover approve, deny, clear halt, and that every action is logged with source "human".
- Tampering with both the log and its local head is caught by the anchored head.
- The new videos show the 100-run numbers and the camera-caught Act 3. Captions use real values from repeats.json.
- Act 1b either ran, with results reported exactly as measured including any model refusals, or is clearly marked NOT RUN. No API key appears anywhere in the repo or logs.
- New spoof and drift metrics are in metrics.md as new sections, labelled simulation. The existing sections are byte-identical.
- Full test suite passes, ruff is clean, and a fresh-clone install still works.
