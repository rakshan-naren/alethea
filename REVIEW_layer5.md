# Review: Layer 5, agent interface (MCP)

Independent review of the uncommitted Layer 5 work. No code was changed.

**Result: 0 high, 2 medium, 8 low.**

- pytest: 631 passed, 0 failed (617 in the main run, 14 virtual-bus in two runs). Python 3.12.10, Windows 11, mcp 2.4.1.
- ruff check: all checks passed. (`ruff format --check` would reformat 10 files repo-wide; the project does
  not require it, so this is not a finding.)

I found no way to make the robot act without a `command` entry, without passing the pipeline, or as a forged
`human`. All attacks used the simulator, the fake Piper SDK, in-process clients (both modes) and raw JSON-RPC
over stdio.

## Medium

### R5-M1: calls sent close together can run in a different order from the one the agent sent
`blindspot/agent/server.py:39` (`_MAX_WAITING = 16`), `:130-133`; `blindspot/agent/gateway.py:160,192`

Up to 16 calls get their own thread and then compete for a plain `threading.Lock`, which does not serve
waiters in order. `DECISIONS.md` promises "one call at a time" but does not say the order can change.

- **Scenario:** an agent makes parallel tool calls: gripper `close`, move to the tray, gripper `open`. The
  gripper opens before the move, and the sample is dropped. Each call is reported as `sent`. The log shows
  the order that ran, not the order that was asked for, so it hides the swap. Layer 6 "sudden change" and
  burst checks would also judge a sequence the agent never sent.
- **Evidence:** 20 alternating gripper and move calls in "legacy" mode, with an in-memory log taking 1 ms per
  entry: 52 of 60 runs were out of order. It also happened with the real log over stdio (1 of 3 runs of 30
  pipelined moves) and in both in-process modes (1 of 3 runs each).
- **Fix:** let one call per server reach the gateway at a time (`_MAX_WAITING = 1`; `anyio.Semaphore` is
  first come, first served). With that value, 0 of 60 runs were out of order. Add a test that compares the
  order in the log with the order sent. No current test does, and all three agent test files still pass with
  the limit set to 1,000,000.

### R5-M2: a check that calls the gateway hangs the server for good
`blindspot/agent/gateway.py:160` (non-reentrant lock), `:192`, `:353`, `:386`

`check()` and `observe()` run while the gateway lock is held. If either calls `handle()` or `reject()`, the
thread waits for itself forever.

- **Scenario:** the Layer 7 witness needs the claimed position after a move, and `gateway.handle("read_state")`
  is the obvious logged way to get it. The first move then never returns. Every later call, including one from
  a human channel on the same gateway, waits with no answer and no log entry. The shield in `server.py:129`
  should also keep the process alive after the client disconnects (read from the code, not run).
- **Evidence:** reproduced from `check` and from `observe`; neither had returned after 5 s.
- **Fix:** remember the thread that holds the lock. On re-entry, raise an error at once, so the existing
  fail-closed paths block the call or close the gateway. State in the `Check` docstring that a check must use
  its own robot and log references, and add a test.

## Low

### R5-L1: a check can change the answer after it is logged, or the contract
`gateway.py:283,370-372` (`data` is a plain dict shared with `observe`); `blindspot/core/contract.py`
(`target_positions_mm` is a mutable dict in a frozen dataclass)

`ToolCall` is immutable, but `ToolResult.data` and the contract are not. An observer that edited `tool_xyz_mm`
in place made the agent receive `[250, 0, 200]` while the log said `[0, 0, 0]`. A check that edited
`target_positions_mm` changed where the next `move("tray_A1")` went. Both need a faulty check.
**Fix:** give observers a deep copy, and store the positions in a `MappingProxyType`.

### R5-L2: checks never see malformed calls, trust-raising attempts, or calls another check stopped
`gateway.py:322-342`, `:353-364`

I sent 50 malformed moves and 50 moves claiming to be `human`; the checks saw 0 of 100. A forged `human` tag is
a strong sign of injection, yet the Layer 6 firewall cannot react to it, or count these calls in its rate
limit, without changing the gateway. A check that allowed a call is also not told that a later check blocked
it. All of these are in the log. **Fix:** call `observe` for every finished call, or add an optional
`rejected(...)` hook, before Layer 6 starts.

### R5-L3: the log does not say which contract or robot a session used
`blindspot/agent/__main__.py:37-42`, `gateway.py:145`

The first entry is the first tool call. If one log is continued with an edited contract, nothing shows that the
limits changed or where the new session began. **Fix:** at start-up, write a `note` with the contract contents
or its SHA-256, the backend name and the channel source. Refuse to start if that write fails.

### R5-L4: some claimed behaviour has no test
I changed one line at a time in a private copy and ran the three agent test files. These changes were not
caught:
- `server.py:165` catching only `ValidationError`: `tools/call` before the handshake is then no longer logged.
  `DECISIONS.md` says those calls are logged and that "the tests would show" an SDK change. (It works today; I
  checked over stdio.)
- `server.py:159` without the `request_id is None` guard.
- `gateway.py:212`: `reject` without the lock.
- `gateway.py:356`: only the first check's verdict written to the log. No gateway test uses two checks.

**Fix:** add a test for each.

### R5-L5: an interruption can leave two contradicting outcomes, or an unclear one
`gateway.py:254-260`

If `observe` raises something that is not an `Exception` (such as `SystemExit`), the log holds `sent` and then
`failed` for the same call id. If an exception from a check cannot be turned into text, the call ends as "the
action may or may not have happened", although the robot was never used. Both close the gateway, so this is
only about accuracy. **Fix:** record whether an outcome was already written and whether the robot was reached,
and word the entry to match. Make the `{exc}` formatting safe.

### R5-L6: the stored hash is not always of the full arguments
`gateway.py:99-103,112-117`

When `ascii()` fails, the record is `<dict that cannot be shown: ValueError>` plus the hash of that sentence.
Two moves, to `tray_A1` and `tray_A9`, each with a 5000-digit speed, left identical records. `DECISIONS.md`
says the hash is "of the full text". The robot is not reached. Over stdio the SDK refuses such input first, so
this affects only in-process callers. **Fix:** describe each argument separately, or correct the sentence.

### R5-L7: two gateways on the same log and robot give duplicate call ids and no shared lock
`gateway.py:160-164`

Two `Gateway` objects created on one new log both issued `0-1`. They also have separate locks, so "one call at a
time" no longer holds. The documented set-up (one gateway, two servers) is correct, but nothing enforces it.
**Fix:** use a random or per-log session prefix, and refuse a second gateway on an open log.

### R5-L8: the claimed source is lost in two cases
`server.py:147,166-170`

- A malformed call that claims `human` is logged with `claimed_source: null`, although `gateway.reject` accepts
  the value. The evidence of the forgery is lost.
- `"blindspot/source": null` counts as no claim, so the call runs as `agent`, while any other unknown value is
  blocked. A host with a bug that sends null loses the untrusted mark without notice.

**Fix:** pass the raw `_meta` value to `reject`, and treat a present but null key as an unknown source.

## What held up

- **Bad input over stdio:** NaN, `1e999`, 4000-digit integers, 90 levels of nesting, 20 MB strings, invalid
  UTF-8, repeated keys, missing or wrong `name`, `arguments` and `_meta`, and background tasks. Each got an
  answer, and none reached the robot except the repeated-key call, which was a valid move once parsed.
- **Not logged, as `DECISIONS.md` says:** notifications, null ids, batches, wrong envelopes and unparseable JSON.
  That last group includes lone surrogates, 5000-digit integers and 3000 levels of nesting. None moved the arm.
- **Exposed methods:** `ping`, `tools/list`, `tools/call` and the handshake. `resources`, `prompts`, `tasks`,
  `logging`, `completion` and `subscriptions` returned errors.
- **Log failures:** closing the log while the robot acted gave `not_recorded`, closed the gateway, and the next
  call did nothing.
- **Cancellation and disconnects:** queued calls were logged as `cancelled`. A call already on the robot
  finished and was logged. End of input right after a move ended the process in about 0.2 s.
- **Command line:** a second start on an open log exits with 2. After a kill, the log reopened, verified and
  continued with new ids.
- **Fake Piper backend:** results read "arrival is not confirmed", and stale feedback gave `null` and invalid,
  never 0.0.
- **SDK claims:** the `FastMCP` rename, `MCPServer` converting `"10"` to `10.0` and rejecting bad values before
  the tool runs, and middleware being provisional all match the installed source.
- **UNVERIFIED tags:** I found none missing. The sample positions are tagged, and the command line offers only
  the simulator.

## Can Layers 6 and 7 plug in?

**Layer 6: mostly yes.** Contract checks, rate limits and source tags fit in `check`. I ran a hold, an approval
given directly to the check object, and a retry that then went through. Fix R5-L2 first if the firewall should
react to forged sources.

**Layer 7: yes.** A check with its own robot and log references compared positions in `observe`, wrote a
`witness_error` and blocked the next move. Two things to plan for:
- `observe` runs as soon as the command is sent. On the real arm the check must wait for arrival itself, and all
  other calls wait meanwhile.
- Its finding cannot change the answer to the move just made, only later ones.

R5-M2 is the main trap.

## Round 1 resolution

Added by the fixer. The findings above are unchanged. Each fix has a test in `tests/test_gateway.py` or
`tests/test_agent_server.py` that failed when the fix was undone in a throwaway copy, except where noted.

| Finding | Status | What changed |
|---|---|---|
| R5-M1 | Fixed | Calls take a place in line on arrival and run in that order, including calls the SDK rejects. The gateway lock also serves waiters in order. More than 64 waiting calls get "busy", which is logged. Tested in default, legacy and stdio modes. |
| R5-M2 | Fixed, one limit | A call from inside a check, an observer or the driver is refused and logged at once. The outer call is blocked, or the gateway closes if the robot step had begun. A check that waits for a plain new thread which calls the gateway still hangs; the `Check` docstring says so. |
| R5-L1 | Fixed | Each observer gets its own copy of the result. Contract positions are read-only, and the gateway keeps its own copy of the target list. |
| R5-L2 | Fixed | Observers see every recorded call with its outcome, `valid` and `claimed_source`. Not included: calls refused by a closed gateway or made from inside it. |
| R5-L3 | Fixed | A `session_start` note holds the contract, backend and check names; a `channel_open` note holds the source. The gateway does not open if the first cannot be written. |
| R5-L4 | Fixed | Tests added for all four. Removing the `request_id is None` guard still passes, because the SDK already ignores such notifications; the test checks that they do nothing and are not logged. |
| R5-L5 | Fixed | No second outcome after an interruption, wording that says whether the robot was used, and safe exception text. |
| R5-L6 | Fixed | Each part of the arguments is described separately, and `text_is_complete` says if any part is missing from the hash. |
| R5-L7 | Fixed | A second open gateway on the same robot or log object is refused. Ids start with the session's position in the log. |
| R5-L8 | Fixed | Malformed calls keep their claimed source in the log. A null source is blocked. |

## Round 2

Independent second review of the uncommitted work, after the round 1 fixes. No code was changed.

**Result: 0 high, 0 medium, 5 low.**

- pytest: 667 passed, 0 failed, in four parallel runs: 144 (agent server and gateway), 509 (the rest) and
  14 virtual-bus tests (7 + 7). Python 3.12.10, Windows 11.
- `ruff check .`: all checks passed.

### Round 1 fixes

I checked R5-M1, M2, L1, L2, L3, L5, L6, L7 and L8 with my own scripts, and all hold. For R5-L4 I read the
new tests and ran them, but did not repeat the mutations. R5-M2 keeps its documented limit: a check that
waits for a plain new thread which calls the gateway still hangs.

### Low

#### R2-L1: a check cannot log the arguments of the call it is judging
`blindspot/agent/gateway.py:486,619` (`_freeze`), `blindspot/log/blackbox.py:199` (`to_payload`)

`ToolCall.arguments` is a `MappingProxyType`. The log refuses that type, and `to_payload` does not convert it.

- **Scenario:** a Layer 6 or 7 check uses its own log reference, as the `Check` docstring advises, and appends
  `call.arguments`, `to_payload(call.arguments)` or `to_payload(call)`. Each raises `LogPayloadError`. From
  `observe` that closes the gateway after the first call (reproduced for all three). From `check` it would
  block the call. It fails closed, so this is a trap for the next layers, not a safety hole.
- **Fix:** let `to_payload` accept any `Mapping`, and add a test that logs a whole `ToolCall`.

#### R2-L2: a contract can no longer be deep-copied or passed to `dataclasses.asdict`
`blindspot/core/contract.py:70`

- **Scenario:** `copy.deepcopy(contract)` and `dataclasses.asdict(contract)` now raise `TypeError: cannot pickle
  'mappingproxy' object`, even if the contract has no positions. Sending a contract to a worker process needs
  pickling, so it should fail the same way (not run). Nothing in the repo does any of this today; Layer 9
  trial runs might.
- **Fix:** add `__reduce__`/`__deepcopy__`, or store the positions as a tuple of pairs with a lookup method.

#### R2-L3: `close()` lets calls that were already waiting move the robot first
`blindspot/agent/gateway.py:323-332` (`close`)

`close()` joins the end of the first-come-first-served lock and only then marks the gateway closed. Its
docstring says it "waits for a running call".

- **Scenario:** six threads called `gateway.handle("move")` and the operator then called `close()`. All six moves
  ran, five of them after `close()` was called, and it returned after 1.16 s. Through one MCP server only
  the running call finished and the other seven were blocked, because the server passes on one call at a
  time. From the code, each further server on the same gateway could add one more move.
- **Fix:** set the closed reason before waiting for the lock, then release the robot and log after getting it.
  Otherwise, say in the docstring that waiting calls still run.

#### R2-L4: an interruption while the `command` entry is written does not close the gateway
`blindspot/agent/gateway.py:429` (`_log_call` runs before the `try` that calls `_interrupted`)

- **Scenario:** Ctrl+C lands in the main thread of a program that calls `handle()` directly, just after the
  `command` entry is written. The log keeps a `command` with no outcome, and the gateway stays open: the next
  move was `sent`. `DECISIONS.md` says an interruption closes the gateway, and the module docstring says every
  call leaves two entries. The robot was not used for the interrupted call. The MCP server is not affected
  by Ctrl+C here, since it runs calls in worker threads.
- **Fix:** cover `_log_call` with the same handler: close the gateway and, if the entry was written, add a
  `cancelled` outcome.

#### R2-L5: after Ctrl+C the server process waits until its input is closed
`blindspot/agent/__main__.py:57-62`

- **Scenario:** I raised SIGINT inside the process while a move was running and kept standard input open. The
  running move finished and the waiting calls were logged as `cancelled`, but the process was still alive
  12 s later. Until the client closes the pipe, `gateway.close()` and `robot.disconnect()` do not run and the
  log stays locked. After end of input it exited with 130 and the log verified. The likely cause is the SDK's
  blocked read of standard input (not traced). I did not test a real console Ctrl+C. Simulator only.
- **Fix:** close the gateway and disconnect as soon as the interruption arrives, or document that the client
  must close the pipe.

### What held up

- **Order and completeness over stdio:** 80 calls sent at once gave 68 `sent` and 12 `busy`. With 50 calls, 17 of
  them cancelled, exactly those 17 did nothing and the rest ran in order. 1500 calls at once each got a reply,
  a `command` and an outcome (1290 were `busy`).
- **Disconnects:** end of input with 80 calls outstanding left 80 calls and 80 outcomes. In process, in both
  client modes, 90 calls abandoned midway were all logged, and the same server then served a new client.
- **Slow calls:** later calls wait behind a slow one, as intended. Cancelled ones keep their place and do nothing.
- **Re-entry:** 120 concurrent calls from an agent and a human server, with a check that itself used worker
  threads, gave no false positive. A context copied during a call and used after it was also accepted.
- **Registry:** released by `close()` and by a failed start. A gateway dropped without `close()` can block a
  new one until Python's garbage collector runs; the documented rule is to close it first.
- **Observers:** saw malformed, forged, null-source, rejected and cancelled calls with the right status.
- **Interruption after the outcome:** one outcome, then a `closed` note.

### Round 2 resolution

Each fix has a test that fails when the fix is removed (checked in throwaway copies).

| Finding | Status | How |
|---|---|---|
| R2-L1 | Fixed | `to_payload` accepts any `Mapping`. A test check logs the arguments and the whole call from `check` and `observe` |
| R2-L2 | Fixed | Positions are held in a small read-only mapping that can be copied and pickled |
| R2-L3 | Fixed | `close()` marks the gateway closed before it waits, so waiting calls are refused and logged |
| R2-L4 | Fixed | Interruptions while the first entry is written close the gateway and add a `cancelled` outcome if it was written |
| R2-L5 | Fixed | A signal cancels the server, closes the gateway, robot and log, then exits with 130. Not tested: Ctrl+C typed in a console, SIGTERM on Linux or macOS |
