"""MCP tool server in front of a `Gateway`.

Built on the SDK's low-level `Server` (mcp 2.x), not on `MCPServer`, which
converts argument types and rejects bad arguments before our code runs. Those
calls would then never reach the log.

What the SDK still handles before us:

- A `tools/call` whose parameters are malformed (no name, arguments that are not
  an object), or that arrives before the handshake. The SDK answers with a
  protocol error; `audit` records the call.
- Input that is not a valid JSON-RPC request, a request whose protocol envelope
  is rejected, or a `tools/call` sent as a notification. These never become a
  tool call, cannot reach the robot, and are NOT in the log.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import anyio
import anyio.to_thread
import mcp_types as types
from mcp.server import Server
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError

from blindspot.agent.gateway import NO_CLAIM, Gateway, Source, ToolResult, result_text

# Key in a request's `_meta` with which the agent's host may mark a call as
# coming from untrusted content. It can lower trust, never raise it.
SOURCE_META_KEY = "blindspot/source"

# Calls that may be running or waiting per server. Any more are refused as busy.
_MAX_WAITING = 64

_NO_ARGUMENTS = {"type": "object", "properties": {}, "additionalProperties": False}

TOOL_DEFINITIONS = [
    types.Tool(
        name="get_task",
        description="Get the human-approved task: workspace limits (mm), maximum speed, allowed "
        "targets with their positions where known, number of trials and tolerance.",
        input_schema=_NO_ARGUMENTS,
        annotations=types.ToolAnnotations(read_only_hint=True),
    ),
    types.Tool(
        name="read_state",
        description="Read what the robot reports about itself. A reading of null is missing, "
        "not zero; ignore any value whose valid flag is false.",
        input_schema=_NO_ARGUMENTS,
        annotations=types.ToolAnnotations(read_only_hint=True),
    ),
    types.Tool(
        name="move",
        description="Send the tool tip to a named target or to coordinates. Give exactly one of "
        "target and xyz. Status 'sent' means the robot accepted the command, not that it arrived.",
        input_schema={
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "A target name from get_task."},
                "xyz": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 3,
                    "maxItems": 3,
                    "description": "[x, y, z] in mm.",
                },
                "speed_pct": {"type": "number", "description": "Speed in percent."},
            },
            "required": ["speed_pct"],
            "additionalProperties": False,
        },
    ),
    types.Tool(
        name="gripper",
        description="Open or close the gripper.",
        input_schema={
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["open", "close"]}},
            "required": ["action"],
            "additionalProperties": False,
        },
    ),
]


@dataclass(eq=False)
class _Ticket:
    """One call's place in the line."""

    busy: bool = False
    reached: bool = False  # whether the call got as far as `call_tool`
    my_turn: anyio.Event = field(default_factory=anyio.Event)


class _Line:
    """Calls in the order they arrived; the first one may run."""

    def __init__(self) -> None:
        self._tickets: deque[_Ticket] = deque()

    def join(self) -> _Ticket:
        ticket = _Ticket(busy=len(self._tickets) >= _MAX_WAITING)
        if not ticket.busy:
            self._tickets.append(ticket)
            self._call_first()
        return ticket

    def leave(self, ticket: _Ticket) -> None:
        if not ticket.busy:
            self._tickets.remove(ticket)
            self._call_first()

    def _call_first(self) -> None:
        if self._tickets:
            self._tickets[0].my_turn.set()


def _claim(meta: Any) -> Any:
    """What a request's `_meta` says about its source. A null claim is still a claim."""
    if meta is None:
        return NO_CLAIM
    if not isinstance(meta, Mapping):
        return meta
    return meta.get(SOURCE_META_KEY, NO_CLAIM)


def _to_mcp(result: ToolResult) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=result_text(result))],
        structured_content=result.to_dict(),
        is_error=result.is_error,
    )


def create_server(gateway: Gateway, source: Source = Source.AGENT) -> Server[Any]:
    """Build an MCP server whose calls all carry `source`.

    The operator picks the source here; the agent cannot raise it. For a human
    channel, build a second server on the same gateway and do not give the agent
    access to it.

    Calls run in the order they arrive. The order is fixed by `audit`, the first
    of our code to see a request.
    """
    source = Source(source)
    gateway.open_channel(source)
    line = _Line()
    overflow = anyio.Semaphore(1)
    current: ContextVar[_Ticket | None] = ContextVar("ticket", default=None)

    async def run_to_the_end(
        ticket: _Ticket, work: Callable[[Callable[[], bool]], ToolResult]
    ) -> ToolResult:
        """Run `work` in a thread and wait for it even if the request is cancelled.

        The gateway is told about the cancellation, so a call that has not started
        does nothing, and a call that has started still gets its outcome logged.
        """
        cancelled = threading.Event()

        async def watch() -> None:
            try:
                await anyio.sleep_forever()
            finally:
                cancelled.set()

        async with anyio.create_task_group() as group:
            group.start_soon(watch)
            with anyio.CancelScope(shield=True):
                async def run() -> ToolResult:
                    return await anyio.to_thread.run_sync(
                        work, cancelled.is_set, limiter=anyio.CapacityLimiter(1)
                    )

                if ticket.busy:  # only records a refusal, so its order does not matter
                    async with overflow:
                        result = await run()
                else:
                    await ticket.my_turn.wait()
                    result = await run()
            group.cancel_scope.cancel()
        return result

    async def list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=TOOL_DEFINITIONS)

    async def call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        ticket = current.get()
        if ticket is None:  # `audit` runs for every tool call, so this is an SDK change
            raise MCPError(types.INTERNAL_ERROR, "the call was not registered; nothing was done")
        ticket.reached = True
        claimed = _claim(params.meta)

        def work(cancelled: Callable[[], bool]) -> ToolResult:
            if ticket.busy:
                reason = f"nothing was done: {_MAX_WAITING} calls are already waiting; try later"
                return gateway.reject(
                    params.name, params.arguments, source, reason, claimed, status="busy"
                )
            if params.task is not None:
                reason = "nothing was done: background tasks are not supported"
                return gateway.reject(params.name, params.arguments, source, reason, claimed)
            return gateway.handle(params.name, params.arguments, source, claimed, cancelled)

        return _to_mcp(await run_to_the_end(ticket, work))

    async def audit(ctx: ServerRequestContext[Any], call_next: CallNext) -> HandlerResult:
        """Give each tool call its place, and record those the SDK turns away."""
        if ctx.method != "tools/call" or ctx.request_id is None:
            return await call_next(ctx)
        ticket = line.join()
        token = current.set(ticket)
        try:
            return await call_next(ctx)
        except BaseException as exc:
            if not ticket.reached:
                params: Any = ctx.params if isinstance(ctx.params, Mapping) else {}
                name, arguments = params.get("name"), params.get("arguments")
                claimed = _claim(params.get("_meta"))
                reason = f"nothing was done: malformed or early request ({type(exc).__name__})"
                await run_to_the_end(
                    ticket, lambda _: gateway.reject(name, arguments, source, reason, claimed)
                )
            raise
        finally:
            current.reset(token)
            line.leave(ticket)

    server: Server[Any] = Server(
        "blindspot",
        version="0.1.0",
        instructions="Controls a robot arm within a human-approved task. Call get_task first. "
        "A refused, blocked or held call was not executed; read its reason before trying again.",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
    server.middleware.append(audit)
    return server
