"""A scripted MCP client, for tests and demos. No language model is involved."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
from mcp import Client
from mcp.server import Server

from blindspot.agent.server import SOURCE_META_KEY


@dataclass(frozen=True)
class Step:
    """One tool call to make. `source` is what the agent's host claims, if anything."""

    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    source: str | None = None


@dataclass(frozen=True)
class StepResult:
    """What the client received."""

    step: Step
    is_error: bool
    data: dict[str, Any]
    text: str


async def call(client: Client, step: Step) -> StepResult:
    """Make one call on an open client."""
    meta: Any = None if step.source is None else {SOURCE_META_KEY: step.source}
    result = await client.call_tool(step.tool, step.arguments, meta=meta)
    text = "".join(getattr(block, "text", "") for block in result.content)
    return StepResult(step, bool(result.is_error), dict(result.structured_content or {}), text)


def run_script(server: Server[Any], steps: Sequence[Step], mode: str = "auto") -> list[StepResult]:
    """Connect in process, make the calls in order, and return what came back.

    `mode` is the SDK's: "legacy" goes through JSON-RPC messages and the
    handshake, "auto" uses the SDK's direct in-process connection.
    """

    async def main() -> list[StepResult]:
        async with Client(server, mode=mode) as client:
            return [await call(client, step) for step in steps]

    return anyio.run(main)
