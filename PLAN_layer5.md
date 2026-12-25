# Plan: Layer 5, agent interface (MCP tool server)

Baseline: Layer 4 committed (`59b8642`), 493 tests passed, ruff clean, tree clean.
SDK: official `mcp` 2.4.1, installed source read. Version 2 renamed `FastMCP` to `MCPServer`.

## Files

| File | Change |
|---|---|
| `blindspot/core/contract.py` | Optional `target_positions_mm` (name to xyz), validated |
| `contracts/place_samples.yaml` | Example positions, marked as placeholders to be measured |
| `blindspot/agent/pipeline.py` | `ToolCall`, `Verdict` (allow/block/hold + reason), `Check`, `Pipeline` |
| `blindspot/agent/gateway.py` | `Gateway`: validate, log, check, act, log. No MCP code |
| `blindspot/agent/server.py` | MCP server over a `Gateway` |
| `blindspot/agent/scripted_client.py` | In-process scripted client |
| `blindspot/agent/__main__.py` | Run over stdio, simulator only |
| `pyproject.toml` | `agent` extra: `mcp>=2.4,<3` |
| `tests/test_pipeline.py`, `test_gateway.py`, `test_agent_server.py`, contract tests | Tests |

## Design choices

1. **Low-level `mcp.server.Server`, not `MCPServer`.** `MCPServer` rejects bad arguments before any
   of our code runs, so those calls would never be logged. It also converts types silently. With the
   low-level server we receive every tool call, including unknown tools, and validate strictly.
2. **The agent cannot promote itself to "human".** Each server has a source fixed by the operator
   (default `agent`). A call may lower its trust to `untrusted_content` but not raise it; claiming a
   higher one is blocked and logged. A human channel is a separate server on the same gateway.
3. **Log before acting.** Each call writes a `command` entry first and an outcome entry after
   (`decision`, `block` or `hold`), linked by a call id. If the first write fails, the robot is not
   touched. If the second fails, the agent is told the action was not recorded, and the gateway
   refuses all further calls.
4. **Fail closed.** A check that raises, or returns anything but a verdict, blocks the call.
5. **Unloggable arguments are still recorded**, as a bounded text form plus a hash.
6. **One call at a time**, in a worker thread, so blocking driver calls do not freeze the server and
   a cancelled request still gets its outcome logged.
7. **`move` takes exactly one of a target name or xyz.** The contract listed names without
   positions, so an optional position table is added to it: it is the human-approved document. Names
   without a position are refused.
8. **`hold` means not executed.** Confirming a held command belongs to Layer 6.
9. **Checks may also observe results** after a call. Layer 7 needs this to compare each move with
   the witness, including the last one.
10. **Results say what is known.** The driver's CONTINUE means "sent", so the result never says the arm
    arrived. Missing readings stay `null`.
11. **No lifecycle tools.** connect, enable, rest and stop stay with the operator. The command-line
    server only offers the simulator; a real-arm mode with a supervision flag is Layer 9.

## How each criterion is tested

| Criterion | Test |
|---|---|
| Round trip to SimBackend | All four tools through `mcp.Client` in process, in the direct and JSON-RPC modes, plus one stdio subprocess run |
| Middleware blocks, agent gets the reason | A test check blocks and holds; the reason reaches the client and the arm has not moved |
| Every call and outcome logged, log verifies | Two entries per call for success, refusal, block, hold, bad arguments, unknown tool, driver exception and concurrent calls; then `verify()` |
