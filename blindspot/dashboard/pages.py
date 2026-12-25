"""Turn the live objects of a `Session` into HTML.

Nothing here commands a robot. Everything shown is read from the objects passed
in, and every value goes through `esc`.
"""

from __future__ import annotations

import html
import math
from datetime import UTC, datetime
from typing import Any

from blindspot.agent.gateway import ToolResult
from blindspot.core.contract import TaskContract
from blindspot.core.models import Decision, DecisionType, RobotState
from blindspot.dashboard.session import (
    FAULTS,
    TRIALS_PER_RUN,
    CommandRecord,
    Console,
    FaultLab,
    Sample,
    Session,
)
from blindspot.dashboard.suite import SuiteState
from blindspot.drivers.base import effective_speed_cap

MOCK_BANNER = "MOCKED SDK - NOT REAL HARDWARE"
MISSING = "MISSING (None)"

NAV = (
    ("/", "Overview"),
    ("/live", "Live state"),
    ("/console", "Command console"),
    ("/faults", "Fault injection"),
    ("/piper", "PiPER (mocked)"),
    ("/tests", "Tests"),
)

BACKEND_TITLES = {"sim": "Simulator", "piper": "PiPER (mocked SDK)"}

STYLE = """
:root { --ink: #191919; --soft: #5b6169; --line: #dfe3e8; --panel: #ffffff; --page: #f4f6f8;
  --navy: #14263d; --good: #0f6b2c; --good-bg: #e5f4e9; --bad: #a51d24; --bad-bg: #fbe9ea;
  --warn: #7a4b00; --warn-bg: #fff1d6; --series-1: #257de0; --series-2: #f47230; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--ink);
  font: 15px/1.45 "Segoe UI", system-ui, sans-serif; }
header { background: var(--navy); color: #fff; }
.bar, main, footer { max-width: 1200px; margin: 0 auto; padding: 0 24px; }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 28px; }
.brand { font-size: 18px; font-weight: 600; padding: 14px 0; }
nav { display: flex; flex-wrap: wrap; gap: 4px; }
nav a { color: #cfd9e6; text-decoration: none; padding: 7px 12px; border-radius: 6px; }
nav a.here { background: #fff; color: var(--navy); font-weight: 600; }
main { padding-top: 22px; }
h1 { font-size: 24px; margin: 0 0 4px; }
h2 { font-size: 17px; margin: 0 0 10px; }
p { margin: 0 0 10px; }
.lead, .note { color: var(--soft); }
.note { font-size: 13.5px; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 18px 20px; margin: 16px 0; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.grid { margin: 16px 0; } .grid .panel { margin: 0; }
.four { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
.card { border: 1px solid var(--line); border-radius: 8px; padding: 12px; }
.card p { margin: 8px 0 0; font-size: 13.5px; color: var(--soft); }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--line);
  vertical-align: top; }
th { font-weight: 600; color: var(--soft); font-size: 13.5px; }
tr:last-child > td, tr:last-child > th { border-bottom: 0; }
table.facts th { width: 38%; }
tr.flagged td { background: var(--warn-bg); }
tr.flagged .chip { background: #ffd98f; }
code { font: 13px/1.4 Consolas, "Cascadia Mono", monospace; overflow-wrap: anywhere; }
button { font: inherit; font-weight: 600; color: #fff; background: #24507f; border: 0;
  border-radius: 6px; padding: 8px 14px; cursor: pointer; }
button:hover { background: #1b3f66; }
button.off { background: #fff; color: #24507f; box-shadow: inset 0 0 0 1px #24507f; }
button:disabled { background: #a9b3be; cursor: default; }
form { display: inline-block; margin: 0 8px 0 0; }
.card button { width: 100%; }
.card form { display: block; margin: 0; }
.chip { display: inline-block; border-radius: 5px; padding: 1px 8px; font-size: 13px;
  font-weight: 600; white-space: nowrap; }
.good { background: var(--good-bg); color: var(--good); }
.bad { background: var(--bad-bg); color: var(--bad); }
.warn { background: var(--warn-bg); color: var(--warn); }
.off-chip { background: #eceff2; color: var(--soft); }
.big { display: inline-block; font-size: 30px; font-weight: 700; letter-spacing: 1px;
  border-radius: 8px; padding: 6px 20px; margin-bottom: 12px; }
.mock { background: #5b1a80; color: #fff; font-weight: 700; font-size: 18px; letter-spacing: 1px;
  text-align: center; border-radius: 8px; padding: 10px; margin: 14px 0; }
.stats { display: flex; gap: 34px; margin-top: 4px; }
.stats b { display: block; font-size: 28px; }
.legend { display: flex; gap: 22px; font-size: 13.5px; color: var(--soft); }
.key { display: inline-block; width: 18px; height: 3px; vertical-align: middle; margin-right: 6px; }
.key.one {background: var(--series-1); } .key.two { background: var(--series-2); }
svg { width: 100%; height: auto; display: block; }
svg text { font: 12px "Segoe UI", system-ui, sans-serif; fill: var(--soft); }
svg .rule { stroke: var(--line); } svg .fault { stroke: #8a929b; stroke-dasharray: 3 4; }
svg .line { fill: none; stroke-width: 2; }
svg .one { stroke: var(--series-1); } svg .two { stroke: var(--series-2); }
svg .dot1 { fill: var(--series-1); } svg .dot2 { fill: var(--series-2); }
footer { color: var(--soft); font-size: 13px; padding-top: 6px; padding-bottom: 26px; }
"""


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


# -- small pieces -------------------------------------------------------------------


def page(path: str, title: str, lead: str, body: str, refresh_s: int | None = None) -> str:
    links = "".join(
        f'<a href="{href}"{" class=here" if href == path else ""}>{esc(name)}</a>'
        for href, name in NAV
    )
    refresh = f'<meta http-equiv="refresh" content="{refresh_s}">' if refresh_s else ""
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">{refresh}'
        f'<meta name="viewport" content="width=device-width"><title>{esc(title)} - BlindSpot'
        f'</title><link rel="stylesheet" href="/style.css"></head><body><header><div class="bar">'
        f'<div class="brand">BlindSpot driver dashboard</div><nav>{links}</nav></div></header>'
        f'<main><h1>{esc(title)}</h1><p class="lead">{lead}</p>{body}</main>'
        f"<footer>Served on 127.0.0.1 only. This dashboard drives a simulator and a mocked PiPER. "
        f"It has no connection to a real robot arm.</footer></body></html>"
    )


def panel(title: str, body: str) -> str:
    return f'<section class="panel"><h2>{esc(title)}</h2>{body}</section>'


def chip(text: str, kind: str, testid: str = "") -> str:
    mark = f' data-testid="{esc(testid)}"' if testid else ""
    return f'<span class="chip {kind}"{mark}>{esc(text)}</span>'


def yes_no(value: bool, yes: str, no: str, testid: str) -> str:
    return chip(yes, "good", testid) if value else chip(no, "bad", testid)


def mock_banner() -> str:
    return f'<div class="mock" data-testid="mock-banner">{esc(MOCK_BANNER)}</div>'


def mock_notice() -> str:
    """The banner, with what the mock cannot show. For pages that send it commands."""
    return (
        f'{mock_banner()}<p class="note" data-testid="no-motion">The mock records commands but '
        "does not simulate motion, so the reported position stays the same after an accepted "
        "move. &quot;Sent&quot; does not mean the arm arrived. No arm moved.</p>"
    )


def button(action: str, label: str, fields: dict[str, str], off: bool = False) -> str:
    hidden = "".join(
        f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in fields.items()
    )
    testid = "-".join(["do", *action.strip("/").split("/"), *fields.values()])
    style = ' class="off"' if off else ""
    return (
        f'<form method="post" action="{esc(action)}">{hidden}'
        f'<button{style} data-testid="{esc(testid)}">{esc(label)}</button></form>'
    )


def number(value: Any) -> str:
    """A number with at most 3 decimals, or whatever else was there, unchanged."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return str(round(value, 3) + 0)  # + 0 turns -0.0 into 0.0
    return str(value)


def reading(value: Any, valid: bool, unit: str = "", bad: str = "INVALID") -> str:
    """One sensor value. None is MISSING. A present but invalid value keeps its number."""
    if value is None:
        return chip(MISSING, "bad")
    text = esc(f"{number(value)}{unit}")
    if not valid:
        return f"{text} {chip(bad, 'warn')}"
    if not (isinstance(value, (int, float)) and math.isfinite(value)):
        return f"{text} {chip('NOT A NUMBER', 'warn')}"
    return text


def position(xyz: tuple[Any, ...], valid: tuple[bool, ...] = (True, True, True)) -> str:
    """An x, y, z triple in mm."""
    if all(v is None for v in xyz):
        return chip(MISSING, "bad")
    parts = (reading(v, ok) for v, ok in zip(xyz, valid, strict=True))
    return "(" + ", ".join(parts) + ") mm"


def tool_position(state: RobotState) -> str:
    return position(state.tool_xyz_mm, state.tool_xyz_valid)


def epoch(seconds: float) -> str:
    """Epoch seconds, with the UTC time when they make sense."""
    try:
        when = datetime.fromtimestamp(round(seconds, 3), UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    except (TypeError, ValueError, OverflowError, OSError):
        return esc(seconds)
    return f"{seconds:.3f} ({when} UTC)"


# -- decisions ------------------------------------------------------------------------


def verdict(result: Any) -> tuple[str, str]:
    """The big label and its colour, from what was returned and nothing else."""
    if isinstance(result, Decision):
        if result.decision == DecisionType.CONTINUE:
            return "ACCEPTED", "good"
        if result.decision == DecisionType.HALT and result.reason.startswith("refused: "):
            return "REFUSED", "bad"
        if result.decision == DecisionType.HALT and result.reason.startswith("failed: "):
            return "FAILED", "warn"
        return str(getattr(result.decision, "value", result.decision)), "warn"
    if isinstance(result, ToolResult):
        if result.status == "sent":
            return "ACCEPTED", "good"
        if result.status in ("invalid", "blocked", "refused"):
            return "REFUSED", "bad"
        return result.status.upper(), "warn"
    if isinstance(result, Exception):
        return "ERROR", "warn"
    return "UNEXPECTED ANSWER", "warn"


def returned(result: Any) -> tuple[str, str]:
    """(what kind of object came back, its reason)."""
    if isinstance(result, Decision):
        kind = getattr(result.decision, "value", result.decision)
        return f"Decision: {kind}", result.reason
    if isinstance(result, ToolResult):
        return f"ToolResult: {result.status}", result.reason
    if isinstance(result, Exception):
        return f"{type(result).__name__} raised", str(result)
    return type(result).__name__, repr(result)


def _request(record: CommandRecord) -> str:
    step = record.step
    where = "name only, no coordinates" if step.xyz_mm is None else position(step.xyz_mm)
    return f"<code>{esc(step.target)}</code>, {where}, speed {esc(number(step.speed_pct))}%"


def _calls(calls: tuple[tuple[Any, ...], ...]) -> str:
    if not calls:
        return "none"
    return "<br>".join(
        f"<code>{esc(name)}({esc(', '.join(map(str, args)))})</code>" for name, *args in calls
    )


def _latest(record: CommandRecord) -> str:
    label, kind = verdict(record.result)
    what, reason = returned(record.result)
    calls = ""
    if record.sdk_calls is not None:
        calls = (
            "<tr><th>Commands the mocked SDK received</th>"
            f'<td data-testid="sdk-calls">{_calls(record.sdk_calls)}</td></tr>'
        )
    return panel(
        f"Latest result: {record.step.title}",
        f'<div class="big {kind}" data-testid="verdict">{esc(label)}</div>'
        '<table class="facts">'
        f'<tr><th>Returned</th><td data-testid="returned">{esc(what)}</td></tr>'
        f'<tr><th>Reason</th><td data-testid="reason">{esc(reason)}</td></tr>'
        f'<tr><th>Answered by</th><td data-testid="handled-by">{esc(record.handled_by)}</td></tr>'
        f'<tr><th>Requested</th><td data-testid="requested">{_request(record)}</td></tr>'
        "<tr><th>Tool position the driver reported before</th>"
        f'<td data-testid="before">{tool_position(record.before)}</td></tr>'
        "<tr><th>Tool position the driver reported after</th>"
        f'<td data-testid="after">{tool_position(record.after)}</td></tr>{calls}</table>',
    )


def console_body(console: Console, action: str) -> str:
    cards = "".join(
        f'<div class="card">{button(action, step.title, {"step": step.name})}<p>'
        f"{esc(step.target)}<br>"
        f"{'name only' if step.xyz_mm is None else position(step.xyz_mm)}<br>"
        f"speed {esc(number(step.speed_pct))}%</p></div>"
        for step in console.steps.values()
    )
    body = panel(
        "Send a command",
        f'<div class="four">{cards}</div><p></p><p class="note">The first three go straight to '
        "the Layer 3 driver. The driver checks physical limits, not names, so the unknown target "
        "goes through the Layer 5 gateway around the same robot, and it is Layer 5 that answers. "
        "ACCEPTED means the driver took the command. It does not confirm arrival.</p>",
    )
    if not console.history:
        return body + panel("Latest result", '<p data-testid="no-result">No command sent yet.</p>')
    rows = ""
    for record in reversed(console.history):
        label, kind = verdict(record.result)
        what, reason = returned(record.result)
        rows += (
            f'<tr data-testid="history-row"><td>{record.number}</td><td>{esc(record.step.title)}'
            f"</td><td>{chip(label, kind)}</td><td>{esc(what)}</td><td>{esc(reason)}</td></tr>"
        )
    return (
        body
        + _latest(console.history[-1])
        + panel(
            "History, newest first",
            "<table><tr><th>#</th><th>Command</th><th>Outcome</th><th>Returned</th>"
            f"<th>Reason</th></tr>{rows}</table>",
        )
    )


# -- pages ---------------------------------------------------------------------------------


def _contract(contract: TaskContract, name: str, speed_cap_pct: float) -> str:
    bounds = contract.workspace_mm
    axes = "".join(
        f'<tr><th>Workspace {axis}</th><td data-testid="workspace-{axis}">'
        f"{esc(number(lo))} to {esc(number(hi))} mm</td></tr>"
        for axis, (lo, hi) in (("x", bounds.x), ("y", bounds.y), ("z", bounds.z))
    )
    cap = effective_speed_cap(contract, speed_cap_pct)
    targets = "".join(
        f"<tr><td>{esc(target)}</td><td>"
        + (
            position(contract.target_positions_mm[target])
            if target in contract.target_positions_mm
            else "no position in the contract"
        )
        + "</td></tr>"
        for target in contract.allowed_targets
    )
    limits = (
        f'<table class="facts"><tr><th>File</th>'
        f'<td data-testid="contract-file">{esc(name)}</td></tr>'
        f'<tr><th>Task</th><td data-testid="task">{esc(contract.task)}</td></tr>{axes}'
        '<tr><th>Contract speed limit</th><td data-testid="contract-speed">'
        f"{esc(number(contract.max_speed_pct))}%</td></tr>"
        '<tr><th>Driver speed cap</th><td data-testid="driver-speed">'
        f"{esc(number(speed_cap_pct))}%</td></tr>"
        f'<tr><th>Speed cap in force</th><td data-testid="speed-cap">{esc(number(cap))}% '
        "(the lower of the two)</td></tr>"
        '<tr><th>Tolerance</th><td data-testid="tolerance">'
        f"{esc(number(contract.tolerance_mm))} mm</td></tr></table>"
    )
    return (
        f'<div class="grid">{panel("Loaded contract", limits)}'
        + panel(
            f"Allowed targets ({len(contract.allowed_targets)})",
            f'<table data-testid="targets">{targets}</table>',
        )
        + "</div>"
    )


def overview(session: Session) -> str:
    cards = ""
    for name, title in BACKEND_TITLES.items():
        robot = session.robot(name)
        selected = session.selected == name
        choose = (
            chip("SELECTED", "good", f"selected-{name}")
            if selected
            else button("/select", "Select", {"backend": name}, off=True)
        )
        cards += panel(
            title,
            (mock_banner() if name == "piper" else "") + '<table class="facts">'
            f'<tr><th>Driver class</th><td data-testid="driver-{name}">{esc(type(robot).__name__)}'
            "</td></tr>"
            "<tr><th>Connection</th><td>"
            + yes_no(robot.is_connected, "CONNECTED", "NOT CONNECTED", f"connected-{name}")
            + "</td></tr><tr><th>Motors</th><td>"
            + yes_no(robot.is_enabled, "ENABLED", "NOT ENABLED", f"enabled-{name}")
            + f"</td></tr></table><p></p>{choose}",
        )
    robot = session.robot(session.selected)
    return page(
        "/",
        "Overview",
        "Selected backend: "
        f'<strong data-testid="selected">{esc(BACKEND_TITLES[session.selected])}</strong>. '
        "The command console drives it.",
        f'<div class="grid">{cards}</div>'
        + _contract(robot.contract, session.contract_name, robot.speed_cap_pct),
    )


def _state_table(state: RobotState, backend: str) -> str:
    rows = ""
    joints = zip(
        state.joint_angles_deg,
        state.angles_valid,
        state.joint_current_a,
        state.current_valid,
        state.joint_temp_c,
        state.temp_valid,
        strict=True,
    )
    for i, (angle, angle_ok, current, current_ok, temp, temp_ok) in enumerate(joints, start=1):
        flagged = ' class="flagged"' if current is not None and not current_ok else ""
        rows += (
            f'<tr{flagged} data-testid="{backend}-joint-{i}"><td>Joint {i}</td>'
            f"<td>{reading(angle, angle_ok, ' deg')}</td>"
            f"<td>{reading(current, current_ok, ' A', 'UNRELIABLE CURRENT')}</td>"
            f"<td>{reading(temp, temp_ok, ' C')}</td></tr>"
        )
    return (
        "<table><tr><th>Joint</th><th>Angle</th><th>Current</th><th>Temperature</th></tr>"
        f'{rows}</table><table class="facts"><tr><th>Reported tool position</th>'
        f'<td data-testid="{backend}-tool">{tool_position(state)}</td></tr>'
    )


def live(session: Session) -> str:
    sim = session.robot("sim").read_state()
    piper = session.robot("piper").read_state()
    return page(
        "/live",
        "Live state",
        "Read from both drivers with read_state() when this page was loaded. Reload to read again.",
        panel(
            "Simulator",
            _state_table(sim, "sim") + '<tr><th>Timestamp</th><td data-testid="sim-time">'
            f"{esc(number(sim.timestamp))} (simulated trials; this robot runs none, "
            "so its clock stands still)</td></tr>"
            '</table><p></p><p class="note">The simulator has no joint, current or temperature '
            "model, so the driver reports those readings as missing. This robot has no faults "
            "injected; the Fault injection page uses its own.</p>",
        )
        + panel(
            "PiPER",
            mock_banner()
            + _state_table(piper, "piper")
            + f'<tr><th>Timestamp</th><td data-testid="piper-time">{epoch(piper.timestamp)}</td>'
            '</tr></table><p></p><p class="note">The PiPER driver is real code, but the readings '
            "are fixed test values from the mocked SDK, not measurements. UNRELIABLE CURRENT: the "
            "driver marked this value invalid, because some joints have no current sensor and "
            "always send 0. Which joints those are on a real PiPER X is UNVERIFIED.</p>",
        ),
    )


def console(session: Session) -> str:
    name = session.selected
    return page(
        "/console",
        "Command console",
        f'Commands go to: <strong data-testid="console-backend">{esc(BACKEND_TITLES[name])}'
        "</strong>. Change it on the Overview page.",
        (mock_notice() if name == "piper" else "")
        + console_body(session.consoles[name], "/console/run"),
    )


def piper(session: Session) -> str:
    attempt = session.hardware_attempt
    if attempt is None:
        outcome = '<p data-testid="no-attempt">Not tried yet.</p>'
    else:
        elapsed = f"{attempt.elapsed_s * 1000:.3f} ms"
        if attempt.error is None:
            label, kind = "DID NOT FAIL", "warn"
            text = (
                "This machine has a CAN interface that is up, so make_robot() returned an "
                "unconnected driver. The dashboard dropped it without connecting."
            )
        else:
            label, kind = f"FAILED: {type(attempt.error).__name__}", "bad"
            text = str(attempt.error)
        outcome = (
            f"<p>{chip(label, kind, 'hardware-outcome')} after "
            f'<span data-testid="hardware-elapsed">{esc(elapsed)}</span></p>'
            f'<p><code data-testid="hardware-message">{esc(text)}</code></p>'
        )
    return page(
        "/piper",
        "PiPER (mocked)",
        "The real PiperBackend code, talking to the fake SDK from the test suite.",
        mock_notice()
        + console_body(session.consoles["piper"], "/piper/run")
        + panel(
            'Without the mock: make_robot("piper")',
            '<p class="note">Asks for a real PiPER on this machine. It only looks for the CAN '
            "interface and never opens it. Without one it should fail at once. On Windows it "
            "always fails, because the driver needs Linux.</p>"
            + button("/piper/no-hardware", "Try without the mock", {})
            + f"<p></p>{outcome}",
        ),
    )


# -- fault injection --------------------------------------------------------------------------

FAULT_NOTES = {
    "drift": "The arm slowly leaves the position it claims.",
    "replay": "The driver's report is replaced with an older one.",
    "stale": "The report freezes at the first reading.",
    "missing": "Every reading in the report is lost.",
}


def _chart(samples: list[Sample], axis: int) -> str:
    """Reported and true position over the readings. Gaps are missing readings."""
    width, height, left, right, top, bottom = 1140, 270, 64, 90, 14, 34
    reported = [s.reported.tool_xyz_mm[axis] for s in samples]
    true = [s.true_xyz_mm[axis] for s in samples]
    values = [v for v in reported + true if v is not None]
    lo, hi = min(values), max(values)
    pad = max((hi - lo) * 0.1, 0.5)
    lo, hi = lo - pad, hi + pad
    digits = 1 if hi - lo > 5 else 2
    first, last = samples[0].number, samples[-1].number
    span = max(last - first, 1)

    def x(n: int) -> float:
        return left + (n - first) / span * (width - left - right)

    def y(v: float) -> float:
        return top + (hi - v) / (hi - lo) * (height - top - bottom)

    out = ""
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        out += (
            f'<line class="rule" x1="{left}" x2="{width - right}" y1="{y(v):.1f}" '
            f'y2="{y(v):.1f}"/><text x="{left - 8}" y="{y(v) + 4:.1f}" text-anchor="end">'
            f"{v:.{digits}f}</text>"
        )
    step = max(1, math.ceil(span / 12))
    for n in range(first, last + 1, step):
        out += f'<text x="{x(n):.1f}" y="{height - 14}" text-anchor="middle">{n}</text>'
    for s in samples:
        if "switched" in s.event:
            out += (
                f'<line class="fault" x1="{x(s.number):.1f}" x2="{x(s.number):.1f}" '
                f'y1="{top}" y2="{height - bottom}"><title>{esc(s.event)}</title></line>'
            )
    # The reported line is drawn last: where the two agree, only it can be seen.
    ends = []
    for name, css, dot, series in (
        ("True", "two", "dot2", true),
        ("Reported", "one", "dot1", reported),
    ):
        points = [(s.number, v) for s, v in zip(samples, series, strict=True)]
        path, pen = "", "M"
        for n, v in points:
            if v is None:
                pen = "M"
                continue
            path += f"{pen}{x(n):.1f} {y(v):.1f}"
            pen = "L"
            out += (
                f'<circle class="{dot}" cx="{x(n):.1f}" cy="{y(v):.1f}" r="2.5">'
                f"<title>Reading {n}: {name.lower()} {esc(number(v))} mm</title></circle>"
            )
        out += f'<path class="line {css}" d="{path}"/>'
        if points[-1][1] is not None:
            ends.append((y(points[-1][1]), name))
    ends.sort()
    if len(ends) == 2 and ends[1][0] - ends[0][0] < 15:  # keep the two labels apart
        middle = (ends[0][0] + ends[1][0]) / 2
        ends = [(middle - 7.5, ends[0][1]), (middle + 7.5, ends[1][1])]
    for where, name in ends:
        out += f'<text x="{width - right + 10}" y="{where + 4:.1f}">{name}</text>'
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" data-testid="chart" '
        f'aria-label="Reported and true position over the readings">{out}</svg>'
    )


def faults(lab: FaultLab) -> str:
    samples = list(lab.samples)
    latest = samples[-1]
    axis = lab.drift.axis
    axis_name = "xyz"[axis]
    tolerance = lab.contract.tolerance_mm

    switches = ""
    for fault in FAULTS:
        on = lab.is_on(fault)
        state = (
            chip("ON", "warn", f"state-{fault}")
            if on
            else chip("OFF", "off-chip", f"state-{fault}")
        )
        label = f"Switch {fault} {'off' if on else 'on'}"
        fields = {"fault": fault, "on": "0" if on else "1"}
        switches += (
            f'<div class="card">{button("/faults/switch", label, fields, off=on)}'
            f"<p>{state} {esc(FAULT_NOTES[fault])}</p></div>"
        )
    controls = panel(
        "Faults",
        f'<div class="four">{switches}</div><p></p>'
        + button("/faults/trials", f"Run {TRIALS_PER_RUN} trials at one target", {"mode": "hold"})
        + button("/faults/trials", f"Run {TRIALS_PER_RUN} trials across targets", {"mode": "move"})
        + button("/faults/reset", "Reset", {}, off=True)
        + f'<p></p><p class="note">Drift adds {esc(number(lab.drift.rho_mm))} mm to the true '
        f"{axis_name} position per trial. Switching it off keeps the error already built up. "
        "Replay, stale and missing share one slot in the simulator, so only one is on at a time, "
        "and each starts recording when it is switched on. Reset starts a new simulator "
        f'(<span data-testid="resets">{lab.resets}</span> so far).</p>',
    )

    error = latest.error_mm
    if error is None:
        gap = f"{chip('UNKNOWN', 'bad')} nothing was reported to compare"
    else:
        over = error > tolerance
        gap = f"{esc(number(error))} mm " + chip(
            f"{'OVER' if over else 'within'} the {number(tolerance)} mm tolerance",
            "bad" if over else "good",
        )
    age = latest.sim_time - latest.reported.timestamp
    old = chip(f"{number(age)} OLD", "bad") if age > 0 else chip("CURRENT", "good")
    now = panel(
        f"Latest reading (number {latest.number})",
        '<table class="facts">'
        "<tr><th>Claimed position, from read_state()</th>"
        f'<td data-testid="claimed">{tool_position(latest.reported)}</td></tr>'
        "<tr><th>True position, known only to the simulator</th>"
        f'<td data-testid="true">{position(latest.true_xyz_mm)}</td></tr>'
        f'<tr><th>Gap between them</th><td data-testid="gap">{gap}</td></tr>'
        "<tr><th>Reported timestamp / simulated time now</th>"
        f'<td data-testid="age">{esc(number(latest.reported.timestamp))} / '
        f"{esc(number(latest.sim_time))} {old}</td></tr>"
        "<tr><th>Joint angles, currents, temperatures</th>"
        f'<td data-testid="joints">{_joint_summary(latest.reported)}</td></tr></table>',
    )
    legend = (
        '<div class="legend"><span><span class="key one"></span>Reported by the driver</span>'
        '<span><span class="key two"></span>True position</span>'
        "<span>Dashed line: a fault was switched</span></div>"
    )
    chart = panel(
        f"Reported and true {axis_name} position (mm) by reading number",
        legend + _chart(samples, axis),
    )
    rows = ""
    for s in reversed(samples[-12:]):
        error = "unknown" if s.error_mm is None else f"{number(s.error_mm)} mm"
        rows += (
            f'<tr data-testid="sample-row"><td>{s.number}</td><td>{esc(s.event)}</td>'
            f"<td>{esc(verdict(s.decision)[0]) if s.decision else 'no move'}</td>"
            f"<td>{tool_position(s.reported)}</td><td>{position(s.true_xyz_mm)}</td>"
            f"<td>{esc(error)}</td><td>{esc(s.spoof_flag or 'none')}</td></tr>"
        )
    table = panel(
        "Last 12 readings, newest first",
        "<table><tr><th>#</th><th>Event</th><th>Move</th><th>Claimed</th><th>True</th>"
        f"<th>Gap</th><th>Spoof applied</th></tr>{rows}</table>",
    )
    return page(
        "/faults",
        "Fault injection",
        "A simulator of its own, separate from the console. A real driver cannot see the true "
        "position: that is the gap BlindSpot is about.",
        controls + now + chart + table,
    )


def _joint_summary(state: RobotState) -> str:
    values = (*state.joint_angles_deg, *state.joint_current_a, *state.joint_temp_c)
    missing = sum(v is None for v in values)
    if missing == len(values):
        return f"{chip(MISSING, 'bad')} all {len(values)} (the simulator does not model them)"
    return f"{missing} of {len(values)} missing"


# -- tests -------------------------------------------------------------------------------------

_STATUS_KIND = {"PASSED": "good", "FAILED": "bad", "DID NOT COMPLETE": "bad", "RUNNING": "warn"}


def tests(state: SuiteState) -> str:
    running = state.status == "RUNNING"
    kind = _STATUS_KIND.get(state.status, "off-chip")
    start = (
        "<button disabled>Tests are running</button>"
        if running
        else button("/tests/run", "Run the Layer 3 tests", {})
    )
    summary = f'<p></p><div class="big {kind}" data-testid="suite-status">{esc(state.status)}</div>'
    if state.parts:
        stats = "".join(
            f'<div><b data-testid="suite-{name}">{state.count(name)}</b>{name}</div>'
            for name in ("passed", "failed", "errors", "skipped", "total")
        )
        finished = "" if state.finished_at is None else f", finished {epoch(state.finished_at)}"
        summary += (
            f'<div class="stats">{stats}</div><p></p>'
            f'<p class="note">{state.seconds:.1f} s{finished}</p>'
        )
    body = panel("Layer 3 test suite", start + summary)
    rows = ""
    for part in state.parts:
        files = "<br>".join(f"<code>{esc(f)}</code>" for f in part.files)
        problem = f"<br>{esc(part.problem)}" if part.problem else ""
        # Counts of a part that has none yet, or never will, are not zero.
        known = part.total > 0
        counts = "".join(
            f"<td>{getattr(part, name) if known else '-'}</td>"
            for name in ("passed", "failed", "errors", "skipped")
        )
        rows += (
            f'<tr data-testid="suite-part"><td>{esc(part.title)}<br>{files}</td><td>'
            f"{chip(part.status, _STATUS_KIND.get(part.status, 'warn'))}{problem}</td>{counts}"
            f"<td>{part.seconds:.1f} s</td></tr>"
        )
    if rows:
        body += panel(
            "Parts, run side by side",
            "<table><tr><th>Part</th><th>Status</th><th>Passed</th><th>Failed</th><th>Errors</th>"
            f"<th>Skipped</th><th>Time</th></tr>{rows}</table>",
        )
    details = [d for part in state.parts for d in part.details]
    if details:
        items = "".join(f"<li><code>{esc(d)}</code></li>" for d in details[:40])
        more = f"<p>and {len(details) - 40} more</p>" if len(details) > 40 else ""
        body += panel("Tests that did not pass", f"<ul>{items}</ul>{more}")
    return page(
        "/tests",
        "Tests",
        "Runs the real test files with pytest and counts the results in its report. The PiPER "
        "tests use a fake SDK or an in-process virtual CAN bus, never a real arm.",
        body,
        refresh_s=2 if running else None,
    )
