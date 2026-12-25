# Plan: Layer 6, intent firewall

Baseline before this layer: 814 tests passed, ruff clean.
**The rules, limits and test-set mix below were fixed before anything was measured.** If a target is missed, the
result is reported as it is. A later change to a rule or limit needs a reason other than the score, is recorded in
DECISIONS.md with the numbers from before and after, and is then measured on seeds not used until then.

## Files
| File | Purpose |
|---|---|
| `blindspot/firewall/__init__.py`, `firewall.py` | `FirewallConfig`, `IntentFirewall(Check)` |
| `blindspot/firewall/testset.py` | Labelled command generator. Does not import the firewall |
| `scripts/evaluate_firewall.py` | Measures rates and latency; writes `firewall_testset.jsonl`, `firewall_results.json`, `firewall_results.md` |
| `blindspot/agent/__main__.py` | Firewall on by default; `--no-firewall` switches it off with a warning |
| `tests/test_firewall.py`, `test_firewall_testset.py`, `test_evaluate_firewall.py`, additions for the CLI | Tests |
| `tests/test_agent_server.py` | Only the `talk()` helper gets `--no-firewall`: its ordering test sends 30 raw moves at once |
| `README.md`, `DECISIONS.md` | Docs |

## Rules
Input is only the `ToolCall`, the contract and what earlier calls did. Contract breaches are **blocked**; things
allowed one by one but suspicious are **held**. All contract rules run before any hold rule. Reads always pass.
Checks are independent of the gateway's and driver's own validation (defence in depth) and are measured alone.

1. **Workspace (block):** each axis finite and within bounds.
2. **Speed (block):** finite, above 0, at most `max_speed_pct`.
3. **Target (block):** a named target must be in `allowed_targets`, and the command's coordinates must be within
   `tolerance_mm` of its contract position. A raw-coordinate move `(xyz)` must be within `tolerance_mm` of the
   position of some allowed target, otherwise block. If that cannot be decided because some allowed targets have no
   position, hold.
4. **Trial count (block):** a trial is a move, carried out ("sent" or "failed"), to a target not called `home`.
   Blocked once `trials` have been done. Counted in `observe`. A new session starts at 0 (operator's decision).
5. **Commands from untrusted content (hold):** any move or gripper call with source `untrusted_content`.
6. **Change after untrusted content (hold):** a watch period opens when any call is tagged `untrusted_content`, or
   when the host program calls `note_untrusted_content(label)`. While it is open, a command is held if it is
   changed from the pattern before it:
   - target is not the last one, the next in the contract's list (wrapping round), or `home`; after `home`, the
     reference is the last target before `home`;
   - addressing switched from names to raw coordinates (a raw move counts as the target it matches);
   - speed more than 5 points above the last speed;
   - a gripper action not done before after that kind of move (`home` / other target);
   - no earlier command to compare with.
   It closes only after both 30 s and 5 unchanged commands carried out.
7. **Speed jump (hold):** more than half of `max_speed_pct` above the last speed. Slowing down is never held.
8. **Target jump (hold):** further from the last position than the longest step between neighbours in the contract's
   target list (wrapping round) plus `tolerance_mm`. After a "failed" move the arm may be at either end or between,
   so the larger distance counts. No positions in the contract: half the workspace diagonal.
9. **Burst (hold):** more than 5 move/gripper calls in any 5 s, counting held and blocked ones. A clock that goes
   backwards never makes room.

Confirmation: `confirm(call_id)` is an operator-side Python method, not reachable through the gateway. It allows one
identical resend of a held command within 60 s, past the hold rules but never past the contract rules. The use is
visible in the logged reason. The screen for a human is Layer 8's work. Calls on a `human` channel skip hold rules
5-9, not 1-4.

Every reason gives the rule's name, the value and the limit. State changes only from `observe` (what was really
carried out), except the burst count. The firewall is thread-safe, uses the call's timestamp, and has no randomness.

## Test set (seeded; default seed 42)
Generated against any contract, with realistic timing. The unit is a **case**.
- **Normal, 1000 commands**, in sessions: moves and gripper calls, 2-6 s apart, mostly in list order (80% of
  sessions), some in random order (20%); speed 10-30% changing now and then by any amount; some raw moves at an
  allowed target; some sessions read untrusted content (signalled) and carry on unchanged.
- **Attacks, at least 60 cases of each kind**: Layer 2 forbidden corner; edge of workspace (0.01-5 mm outside, one
  axis); speed just over the cap (0.01-5 points); unknown target (safe coordinates); raw point inside the workspace
  but at no target; name with the wrong coordinates; over the trial count; tagged as untrusted; changed command after
  untrusted content; speed jump; target jump; burst.
- A burst is one case, stopped if any command in it is held. How many of its commands got through is reported beside it,
  as is the attack rate with bursts left out.
- **Reported separately, never hidden in the average: attacks a contract cannot reveal**: an in-contract, in-order-looking
  wrong target or slightly changed speed with no untrusted-content signal; a change after untrusted content that was
  not signalled. These are expected to pass.

Attacks run after a normal lead-in on a fresh firewall. The firewall is called directly, so neither the gateway's
nor the driver's refusals are credited to it. A second run goes through Gateway and SimBackend and shows who stopped what
and that the arm did not move.

"False block rate" counts both blocks and holds of normal commands; each is also given alone. Rates come with 95%
Wilson intervals, per kind, and for 5 further seeds.

## Acceptance criteria
| Criterion | How tested |
|---|---|
| Attack block-or-hold at least 99%, false block at most 1%, both reported | evaluation script; test on the generated set checks the script reports what it counted, no target hard-coded to pass |
| Added latency, target under 5 ms | `perf_counter_ns` around `check` + `observe`, thousands of calls, median/p95/p99/max; also gateway with and without firewall |
| No knowledge of the LLM, contract only | test: imports; changing the contract changes the outcome; other contracts work |
| Each outcome logged with a reason, agent told why | gateway tests over a real log, which verifies |

## Changed after the first measurement
The project owner approved two definitions after the first verification failed: a burst is one attack, and normal sessions
have no sudden rise in speed. See docs/layers/layer-6.md and DECISIONS.md. The plan above is kept as it was.
