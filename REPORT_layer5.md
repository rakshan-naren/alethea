# Layer 5 report
Verdict: PASS WITH NOTES

Tests: 674 passed, 0 failed. Ruff: clean

Layer 5 is the only door between an AI agent and the robot. It is a small server offering four tools: `get_task`, `read_state`, `move` and `gripper`. It uses MCP, the standard protocol that lets AI agents call tools. All three acceptance criteria are met. The notes: nothing judges whether a command is harmful yet, only the simulator is connected, and the log should be kept on the SSD.

Terms used below:
- **Gateway:** the code that logs a call, checks it, runs it, and logs the outcome.
- **Check:** a plug-in that answers allow, block or hold. Hold means "a human should confirm first".
- **stdio:** the server runs as its own program and talks to the agent through standard input and output.

## Acceptance criteria

I wrote my own script and called the server with a real MCP client: four runs inside one process and three through stdio. Each run made 45 calls, and all gave the expected result.

| Criterion | Status | Evidence |
|---|---|---|
| Tool calls round-trip to SimBackend through the server | MET | All four tools answered. After an accepted move, `read_state` showed a new position. Also run through `python -m blindspot.agent`. Test: `test_all_tools_round_trip_to_the_simulator` |
| A test middleware can block a command, and the agent receives the reason | MET | My blocking check and my holding check both stopped a move. The client got my exact reason text and the arm position did not change. Over stdio I used a small wrapper to add the checks, because the command line has no option for it. Test: `test_check_can_stop_a_move_and_the_agent_gets_the_reason` |
| Every call and outcome appears in the log, and the log verifies | MET | In all seven logs, each of the 45 calls had one request entry and one outcome entry, matching what the client was told. `python -m blindspot.log verify` returned OK each time |

| Build item | Status | Evidence |
|---|---|---|
| Server uses the official `mcp` SDK | MET | Installed version 2.4.1; `blindspot/agent/server.py` imports its `Server` |
| Exactly the four tools, with the specified arguments | MET | The client's tool list held exactly those four. Bad arguments, both `target` and `xyz` together, and an unknown tool were all refused with a reason |
| Ordered checks returning allow, block or hold with a reason | MET | `blindspot/agent/pipeline.py`. A check that crashes blocks the call (`test_a_broken_check_blocks`) |
| No checks by default, but Layers 6 and 7 can plug in | MET | The command-line server's log records an empty check list; my checks plugged in without changing the repo |
| Source tag on every call, logged with its outcome | MET | `agent` and `untrusted_content` were logged. A call falsely claiming to be `human` was blocked and the arm did not move |
| Scripted in-process test client, no real LLM calls | MET | `blindspot/agent/scripted_client.py`. The code contains no LLM or network calls. While my stdio runs were monitored, the only socket was one that Python opens to itself |

## Key numbers

Time for one `move` in the simulator. "Median" is the typical value; 95% of calls were faster than "p95".

| Path | Log on | Calls | Median | p95 | Max | Documented median |
|---|---|---|---|---|---|---|
| Gateway only | no log | 1000 | 0.10 ms | 0.12 ms | 0.53 ms | 0.09 ms |
| MCP, in process | no log | 1000 | 1.64 ms | 2.46 ms | 38.39 ms | 1.76 ms |
| Gateway only | C: (SSD) | 500 | 3.04 ms | 3.75 ms | 5.71 ms | 3.25 ms |
| MCP, in process | C: (SSD) | 500 | 5.80 ms | 6.78 ms | 9.30 ms | 6.13 ms |
| MCP, stdio | C: (SSD) | 300 | 7.96 ms | 9.00 ms | 45.02 ms | not given |
| Gateway only | D: (hard disk) | 150 | 44.67 ms | 66.90 ms | 155.92 ms | 47.98 ms |
| MCP, in process | D: (hard disk) | 150 | 55.19 ms | 67.57 ms | 144.77 ms | 55.36 ms |
| MCP, stdio | D: (hard disk) | 100 | 62.76 ms | 77.20 ms | 158.83 ms | not given |

- The documented figures are plausible: my medians are close to them. These are single runs.
- Tests: 493 from before this layer and 181 new. No earlier test file was changed.

## Things the user must know (max 5 bullets, plain language)
- **There is no protection against harmful commands yet.** Only the robot driver's own workspace and speed limits stop a move. An injected but in-limits move is carried out and logged. Blocking those is Layer 6.
- **The `untrusted_content` tag is a hint, not proof.** It works only if the program hosting the agent sets it. Otherwise the call is logged as `agent`. A call can lower its own trust but not raise it.
- **"sent" does not mean "done".** It means the robot accepted the command. The simulator also has no gripper state, so `gripper` returns "sent" but nothing shows that it opened or closed. DECISIONS.md does not mention the gripper part.
- **Keep the log on C:, not D:.** Each call takes about 6 to 8 ms on the SSD and about 55 to 63 ms on the hard disk.
- **The tray positions are invented** (tag A1 below). Measure every one on the real table before using a real arm.

## Deferred / UNVERIFIED
- **UNVERIFIED[A1]:** the target positions in `contracts/place_samples.yaml`. It is tagged there and in DECISIONS.md. The 20 older tags (P1 to P20), about the real arm, still stand. I found no untagged hardware assumption in the new code.
- **Real arm not connected.** The command line offers only the simulator. I made four calls through the server to the real-arm driver with the repo's fake SDK, and they worked, but no Layer 5 test covers this.
- **No language model has been connected,** only scripted clients.
- **Not tested, and DECISIONS.md says so:** Ctrl+C typed in a console, and stopping the server with SIGTERM on Linux or macOS.
- **Not logged:** input that never becomes a valid tool call, such as broken JSON. It cannot reach the robot.
- **Can be bypassed:** a second program could drive the arm directly, without checks or a log entry.
- **Known hang:** a check that waits for a plain new thread which calls the gateway will hang.
- **SDK risk:** logging of calls that the SDK itself rejects relies on an SDK feature marked provisional. Re-run the tests after updating `mcp`.
- **First move limit:** the simulated arm starts outside the workspace, so a first move above 10% speed is refused. The agent gets the reason, but `get_task` does not mention the limit.
- The work is uncommitted, and CLAUDE.md still lists Layer 5 as "Not started".

## What the next layer needs
Layer 6 is the intent firewall, which decides whether a command fits the approved task.
- Write it as a `Check` and pass it in with `Pipeline([...])`. README.md has an example.
- `python -m blindspot.agent` always starts with no checks, so it must be changed to include the firewall.
- Decide whether moves by raw coordinates are allowed. They carry the label `(xyz)` instead of a target name.
- Use `call.source` to treat `untrusted_content` more strictly, but do not rely on it alone.
- `check` sees only valid calls. Malformed and forged ones arrive in `observe`, after they are logged.
- A check must not call the gateway. Give it its own reference to the robot and the log.
- A held call is not queued: the agent must send it again. How a human confirms is left to Layer 8.

## After verification
Added by the build session, not the verifier: DECISIONS.md now states that the simulator has no gripper state. No code changed. Tests and ruff were re-run before committing.
