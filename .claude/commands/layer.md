Build BlindSpot layer $ARGUMENTS end to end, following CLAUDE.md.

STEP 0: PRECHECK
- Read CLAUDE.md and docs/layers/layer-$ARGUMENTS.md. If the spec file does not exist, stop and say so.
- Confirm every earlier layer in the status table is Done, and that git status is clean. If not, stop and report what is missing. Do not build.
- Run the full test suite once to confirm a green baseline.

STEP 1: PLAN
Write PLAN_layer$ARGUMENTS.md: files to create or change, design choices, how each acceptance criterion will be tested. Then continue without waiting for approval.

STEP 2: BUILD, REVIEW, FIX (use sub-agents via the Agent tool)
1. Builder agent: implements the spec and its tests.
2. Reviewer agent (fresh context, no access to the builder's reasoning): reviews against the spec and CLAUDE.md hard rules: bugs, silent-failure paths (anything defaulting to 0.0), safety gaps, missing edge cases, non-determinism, unverified hardware assumptions not marked UNVERIFIED. Writes REVIEW_layer$ARGUMENTS.md with severities high / medium / low.
3. Fixer agent: fixes every high and medium finding, re-runs all tests.
4. Repeat review and fix up to 3 rounds. Stop early when a review finds no high or medium issues.

STEP 3: FINALIZE
Run ruff and the full pytest suite. Update README.md and DECISIONS.md.

STEP 4: INDEPENDENT VERIFICATION
Start a Verifier agent in a fresh context. Give it only the spec, CLAUDE.md and the repo, not the build history. It must:
- Re-run ruff and the full test suite itself and record the counts.
- Go through every acceptance criterion in the spec one by one, marking each MET / NOT MET / PARTIAL with concrete evidence (test name, command output or file and line).
- Run any scripts the spec names and check their outputs exist and are sensible.
- Flag any number that looks implausible, contradicts the spec's expected values, or looks tuned. Flag any hardware assumption left unmarked.
- List deferred issues (low-severity findings, UNVERIFIED items).
- Give a verdict: PASS (all criteria met), PASS WITH NOTES (met, but something the user must know), or FAIL (any criterion not met, or tests or ruff failing).
It writes REPORT_layer$ARGUMENTS.md in this format:
  # Layer $ARGUMENTS report
  Verdict: PASS | PASS WITH NOTES | FAIL
  Tests: X passed, Y failed. Ruff: clean / N issues
  ## Acceptance criteria (table: criterion, status, evidence)
  ## Key numbers
  ## Things the user must know (max 5 bullets, plain language)
  ## Deferred / UNVERIFIED
  ## What the next layer needs

STEP 5: COMMIT AND REPORT
- If FAIL: fix what the verifier found with one more fixer round, then re-run STEP 4 once. If it still fails, do not commit. Report the failure.
- If PASS or PASS WITH NOTES: update the status table in CLAUDE.md to Done with the commit hash, then commit with the message "Layer $ARGUMENTS: <name>".
- Finish by printing REPORT_layer$ARGUMENTS.md in full, then one line: "Layer $ARGUMENTS complete. Next: /layer <next>" or "Layer $ARGUMENTS NOT complete. Reason: ...".
