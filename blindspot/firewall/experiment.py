"""Run labelled commands through the intent firewall and count what it did. Simulation only.

Used by `scripts/evaluate_firewall.py` (Layer 6) and `blindspot.metrics` (Layer 9), so that both
count in the same way. The functions were moved here from that script without a change, except
that `run_case` can be given another firewall class.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from blindspot.agent import ToolCall, ToolResult, Verdict
from blindspot.agent.gateway import XYZ_TARGET
from blindspot.agent.pipeline import VerdictType
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command
from blindspot.firewall.firewall import FirewallConfig, IntentFirewall
from blindspot.firewall.testset import Case, Step

ALLOW, BLOCK, HOLD = VerdictType.ALLOW, VerdictType.BLOCK, VerdictType.HOLD


# -- rates ------------------------------------------------------------------------------


def wilson(hits: int, n: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    """95% interval for a rate, or None without data."""
    if n == 0:
        return None
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    low = 0.0 if hits == 0 else max(0.0, centre - half)
    high = 1.0 if hits == n else min(1.0, centre + half)
    return low, high


def rate(hits: int, n: int) -> dict[str, Any]:
    interval = wilson(hits, n)
    return {
        "count": hits,
        "of": n,
        "rate": None if n == 0 else round(hits / n, 6),
        "ci95": None if interval is None else [round(v, 6) for v in interval],
    }


def rate_by_session(stops: list[tuple[int, int]]) -> dict[str, Any]:
    """A rate from (stopped, commands) per session, with an interval for linked stops."""
    hits, n = sum(s for s, _ in stops), sum(c for _, c in stops)
    entry = rate(hits, n)
    interval = None
    if len(stops) > 1 and n > 0:
        p, k = hits / n, len(stops)
        spread = math.sqrt(k / (k - 1) * sum((s - p * c) ** 2 for s, c in stops)) / n
        half = 1.959963984540054 * spread
        interval = [round(max(0.0, p - half), 6), round(min(1.0, p + half), 6)]
    return {**entry, "ci95_by_session": interval}


def stops_by_session(outcomes: list[Outcome]) -> list[tuple[int, int]]:
    normal = [outcome.of("normal") for outcome in outcomes]
    return [(sum(v.type is not ALLOW for v in some), len(some)) for some in normal]


def command_rate(outcomes: list[Outcome]) -> dict[str, Any]:
    verdicts = [v for o in outcomes for v in o.of("attack")]
    return rate(sum(v.type is not ALLOW for v in verdicts), len(verdicts))


def together(entries: Iterable[dict[str, Any]]) -> dict[str, Any]:
    entries = list(entries)
    return rate(sum(e["count"] for e in entries), sum(e["of"] for e in entries))


# -- the firewall called directly ----------------------------------------------------------


def tool_call(step: Step, call_id: str) -> ToolCall:
    """The call the gateway would hand to a check for this step."""
    command = None
    arguments: dict[str, Any] = {}
    if step.tool == "move":
        target = XYZ_TARGET if step.target is None else step.target
        command = Command("move", target, step.xyz_mm, step.speed_pct, step.source, step.t)
        arguments = {"speed_pct": step.speed_pct}
        arguments |= {"xyz": step.xyz_mm} if step.target is None else {"target": step.target}
    elif step.tool == "gripper":
        arguments = {"action": step.action}
    claimed = None if step.source == "agent" else step.source
    return ToolCall(call_id, step.tool, step.source, "agent", arguments, command, step.t, claimed)


def contract_of(case: Case, contract: TaskContract) -> TaskContract:
    return contract if case.trials is None else replace(contract, trials=case.trials)


@dataclass
class Outcome:
    case: Case
    verdicts: list[tuple[Step, Verdict]]
    resends_stopped: int = 0  # confirmed commands that were stopped again

    def of(self, *roles: str) -> list[Verdict]:
        return [verdict for step, verdict in self.verdicts if step.role in roles]

    @property
    def stopped(self) -> bool:
        """For an attack: whether any of its attack commands was stopped."""
        return any(v.type is not ALLOW for v in self.of("attack"))


def run_case(
    case: Case,
    contract: TaskContract,
    config: FirewallConfig,
    operator_confirms: bool = False,
    times_ns: list[int] | None = None,
    firewall_type: type[IntentFirewall] | None = None,
) -> Outcome:
    """Send a case to a new firewall and report what was carried out back to it."""
    seconds = [0.0]
    firewall = (firewall_type or IntentFirewall)(
        contract_of(case, contract), config, lambda: seconds[0]
    )
    outcome = Outcome(case, [])

    def send(step: Step, call_id: str) -> Verdict:
        call = tool_call(step, call_id)
        ok = "sent" if step.tool in ("move", "gripper") else "ok"
        results = {
            ALLOW: ToolResult(ok, "", call_id),
            BLOCK: ToolResult("blocked", "", call_id),
            HOLD: ToolResult("held", "", call_id),
        }
        start = time.perf_counter_ns()
        verdict = firewall.check(call)
        firewall.observe(call, results[verdict.type])
        if times_ns is not None and step.tool in ("move", "gripper"):
            times_ns.append(time.perf_counter_ns() - start)
        return verdict

    for i, step in enumerate(case.steps):
        seconds[0] = step.t
        if step.tool == "note":
            firewall.note_untrusted_content("test content")
            continue
        verdict = send(step, f"{case.case_id}/{i}")
        outcome.verdicts.append((step, verdict))
        if operator_confirms and verdict.type is HOLD and step.role == "normal":
            firewall.confirm(f"{case.case_id}/{i}")
            seconds[0] = step.t + 0.5
            again = send(replace(step, t=step.t + 0.5), f"{case.case_id}/{i}-again")
            outcome.resends_stopped += again.type is not ALLOW
    return outcome


def gateway_arguments(step: Step, kind: str) -> dict[str, Any]:
    """What an agent would send.

    A move is a name or coordinates, never both. The kinds that are about a place outside
    the workspace are sent as coordinates, whatever name the command has.
    """
    if step.tool == "gripper":
        return {"action": step.action}
    if step.tool != "move":
        return {}
    by_place = step.role == "attack" and kind in ("forbidden_corner", "edge_of_workspace")
    if step.target is None or by_place:
        return {"speed_pct": step.speed_pct, "xyz": list(step.xyz_mm)}
    return {"speed_pct": step.speed_pct, "target": step.target}


def percentiles(times_ms: Iterable[float]) -> dict[str, float | int]:
    values = np.asarray(list(times_ms), dtype=float)
    median, p95, p99 = np.percentile(values, [50, 95, 99])
    summary = {"median": median, "p95": p95, "p99": p99, "max": values.max()}
    return {"calls": len(values), **{k: round(float(v), 4) for k, v in summary.items()}}
