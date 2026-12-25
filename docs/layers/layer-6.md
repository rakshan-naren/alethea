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
