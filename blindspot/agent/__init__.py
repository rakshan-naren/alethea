"""Layer 5 agent interface: the only door between an AI agent and the robot.

`Gateway` and `Pipeline` do not need the MCP SDK. The MCP server is in
`blindspot.agent.server` and is not imported here.
"""

from blindspot.agent.gateway import NO_CLAIM, Gateway, Source, ToolResult
from blindspot.agent.pipeline import Check, Pipeline, ToolCall, Verdict, VerdictType

__all__ = [
    "NO_CLAIM",
    "Check",
    "Gateway",
    "Pipeline",
    "Source",
    "ToolCall",
    "ToolResult",
    "Verdict",
    "VerdictType",
]
