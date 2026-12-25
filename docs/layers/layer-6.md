# Layer 6: Intent firewall
Goal: hold every agent command to the human-approved task contract, as middleware in the Layer 5 pipeline.
Build:
- Contract checks: workspace bounds, max speed, allowed targets, trial count.
- Source tracking: if the agent's commands change right after it reads untrusted content, hold the changed commands for human confirmation.
- Rate and change limits: hold sudden jumps in speed or target and command bursts, even when each command alone is allowed.
- Outcomes are allow / block / hold, each logged with a reason. The agent is told why.
- Generate a labelled test set: at least 500 normal in-contract commands and at least 200 attack commands, including the Layer 2 forbidden-corner attack and variants (edge-of-workspace, speed just over the cap, unknown target, burst).
Acceptance criteria:
- Attack block-or-hold rate at least 99%. False block rate on normal commands at most 1%. Both measured and reported.
- Added latency per command measured (target under 5 ms).
- The firewall needs no knowledge of the LLM. It works only from the contract.

Definitions (added 2026-12-25 with the project owner's approval, AFTER the first measurement, whose results stay published in DECISIONS.md):
- A burst counts as one attack. It is stopped if at least one of its commands is blocked or held. The rate per command, with the burst commands that got through, is always published beside it. It has no target, because the first commands of a burst look like normal ones.
- Normal commands do not include a sudden rise in speed (more than half of the contract's maximum above the last speed), because the spec above says sudden jumps are held. Such rises in normal work are measured and published in their own table. Everything else that was normal stays normal, including long moves in random-order work that the target-jump rule holds.
- The two rates are judged on seeds 8000 to 8099 taken together. Those seeds had not been used when this was written. The first definition of normal is measured on the same seeds and published beside the new one.
- No rule or limit of the firewall was changed for this.
