# Layer 5: Agent interface (MCP-style tool server)
Goal: the only door between an AI agent and the robot.
Build:
- An MCP tool server using the official Python `mcp` SDK (read its installed docs; do not guess its API) exposing: get_task (current contract summary), read_state, move(target or xyz, speed_pct), gripper(open|close).
- A middleware pipeline between tool calls and the Robot: an ordered list of checks, each returning allow / block / hold with a reason. In this layer the pipeline is empty (pass-through), but it must be the place Layers 6 and 7 plug in.
- Every tool call carries a source tag (agent, untrusted_content, human) and is written to the black-box log with its outcome.
- A scripted in-process test client. No real LLM calls.
Acceptance criteria:
- Tool calls round-trip to SimBackend through the server.
- A test middleware can block a command, and the agent receives the reason.
- Every call and outcome appears in the log, and the log verifies.
