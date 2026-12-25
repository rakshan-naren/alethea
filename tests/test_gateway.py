"""Gateway behaviour, without MCP."""

import contextvars
import dataclasses
import json
import threading
import time

import pytest

from blindspot.agent import NO_CLAIM, Check, Gateway, Pipeline, Source, Verdict
from blindspot.agent.gateway import _FifoLock, result_text
from blindspot.core.contract import load_contract
from blindspot.core.models import Decision, DecisionType, RobotState
from blindspot.drivers import make_robot
from blindspot.log import BlackBoxLog, LogWriteError, to_payload, verify

CONTRACT = load_contract("contracts/place_samples.yaml")
MOVE = {"target": "tray_A1", "speed_pct": 10}
AGENT, HUMAN, UNTRUSTED = Source.AGENT, Source.HUMAN, Source.UNTRUSTED_CONTENT


class SpyRobot:
    """Wraps the simulator, counts what reaches it, and can misbehave."""

    contract = CONTRACT

    def __init__(self):
        self.sim = make_robot("sim", contract=CONTRACT)
        self.sim.connect()
        self.sim.enable()
        self.calls = []
        self.answer = None

    def _do(self, name, normal):
        self.calls.append(name)
        if isinstance(self.answer, BaseException):
            raise self.answer
        if callable(self.answer):
            return self.answer()
        return normal() if self.answer is None else self.answer

    def read_state(self):
        return self._do("read_state", self.sim.read_state)

    def move(self, command):
        self.command = command
        return self._do("move", lambda: self.sim.move(command))

    def gripper(self, action):
        return self._do("gripper", lambda: self.sim.gripper(action))


class FunctionCheck(Check):
    def __init__(self, check=None, observe=None, name="test"):
        self.name = name
        self._check = check or (lambda call: Verdict.allow())
        self._observe = observe or (lambda call, result: None)

    def check(self, call):
        return self._check(call)

    def observe(self, call, result):
        self._observe(call, result)


@pytest.fixture
def robot():
    return SpyRobot()


@pytest.fixture
def log(tmp_path):
    with BlackBoxLog(tmp_path / "log.jsonl") as log:
        yield log
        # Whatever a test did, the log must still verify.
        assert verify(log.path).ok


def all_entries(log):
    lines = log.path.read_text(encoding="utf-8").splitlines()
    return [(e["event_type"], e["payload"]) for e in map(json.loads, lines)]


def entries(log):
    """Everything except the session-start notes."""
    return [e for e in all_entries(log) if e[1].get("gateway") != "session_start"]


def make(robot, log, *checks):
    return Gateway(robot, CONTRACT, log, Pipeline(checks))


def test_move_to_target(robot, log):
    result = make(robot, log).handle("move", MOVE, AGENT)
    assert result.status == "sent" and not result.is_error
    assert "not confirmed" in result.reason and "moved" not in result.reason
    assert robot.sim.arm.get_claimed_position_mm() == CONTRACT.target_positions_mm["tray_A1"]
    (before, called), (after, outcome) = entries(log)
    assert (before, after) == ("command", "decision")
    assert called == {
        "call_id": "0-1",
        "tool": "move",
        "channel_source": "agent",
        "claimed_source": None,
        "arguments": MOVE,
    }
    assert outcome["call_id"] == "0-1"
    assert outcome["source"] == "agent"
    assert outcome["checks"] == []
    assert outcome["robot_command"]["xyz_mm"] == [220.0, -80.0, 60.0]
    assert outcome["robot_decision"]["decision"] == "CONTINUE"
    assert outcome["outcome"]["status"] == "sent"


def test_move_to_coordinates_passes_exactly_what_was_asked(robot, log):
    result = make(robot, log).handle("move", {"xyz": [200, 1.5, 50], "speed_pct": 5}, AGENT)
    assert result.status == "sent"
    assert robot.command.xyz_mm == (200.0, 1.5, 50.0)
    assert robot.command.speed_pct == 5.0
    assert robot.command.target not in CONTRACT.allowed_targets


def test_get_task_tells_the_agent_the_limits_but_not_the_reactions(robot, log):
    data = make(robot, log).handle("get_task", None, AGENT).to_dict()
    assert data["workspace_mm"] == {"x": [150.0, 450.0], "y": [-200.0, 200.0], "z": [20.0, 300.0]}
    assert data["max_speed_pct"] == 30.0
    assert {"name": "home", "xyz_mm": [250.0, 0.0, 200.0]} in data["allowed_targets"]
    assert data["trials"] == 500 and data["tolerance_mm"] == 1.0
    assert "on_block" not in str(data) and "on_alarm" not in str(data)
    assert robot.calls == []


def test_target_without_position_is_listed_as_null_and_refused(log):
    contract = dataclasses.replace(CONTRACT, target_positions_mm={})
    robot = make_robot("sim", contract=contract)
    robot.connect()
    robot.enable()
    gateway = Gateway(robot, contract, log)
    assert gateway.handle("get_task", {}, AGENT).data["allowed_targets"][0]["xyz_mm"] is None
    result = gateway.handle("move", MOVE, AGENT)
    assert result.status == "invalid" and "no position" in result.reason


def test_read_state_keeps_missing_readings_null(robot, log):
    state = make(robot, log).handle("read_state", {}, AGENT).data["state"]
    assert state["joint_angles_deg"] == [None] * 6
    assert state["angles_valid"] == [False] * 6
    assert state["tool_xyz_mm"] == [0.0, 0.0, 0.0]


def test_non_finite_reading_becomes_null_and_invalid(robot, log):
    robot.answer = RobotState(
        (float("nan"), 1.0), (0.5, float("inf")), (None, 20.0), (True, True), (True, True),
        (False, True), 3.0,
    )  # fmt: skip
    gateway = make(robot, log)
    result = gateway.handle("read_state", {}, AGENT)
    state = result.data["state"]
    assert state["joint_angles_deg"] == [None, 1.0] and state["angles_valid"] == [False, True]
    assert state["joint_current_a"] == [0.5, None] and state["current_valid"] == [True, False]
    assert result.status == "ok" and gateway.closed_reason is None


BAD_CALLS = [
    ("nope", {}),
    (None, {}),
    ("get_task", {"x": 1}),
    ("read_state", []),
    ("gripper", {}),
    ("gripper", {"action": "OPEN"}),
    ("gripper", {"action": ["open"]}),
    ("gripper", {"action": "open", "force": 9}),
    ("move", {}),
    ("move", {"speed_pct": 10}),
    ("move", {"target": "tray_A1"}),
    ("move", {"target": "tray_A1", "xyz": [200, 0, 50], "speed_pct": 10}),
    ("move", {"target": None, "xyz": [200, 0, 50], "speed_pct": 10}),
    ("move", {"target": "tray_a1", "speed_pct": 10}),
    ("move", {"target": ["tray_A1"], "speed_pct": 10}),
    ("move", {"target": "tray_A1", "speed_pct": "10"}),
    ("move", {"target": "tray_A1", "speed_pct": True}),
    ("move", {"target": "tray_A1", "speed_pct": None}),
    ("move", {"target": "tray_A1", "speed_pct": float("nan")}),
    ("move", {"target": "tray_A1", "speed_pct": 10**400}),
    ("move", {"target": "tray_A1", "speed_pct": 10, "source": "human"}),
    ("move", {"xyz": [200, 0], "speed_pct": 10}),
    ("move", {"xyz": "200", "speed_pct": 10}),
    ("move", {"xyz": [200, 0, None], "speed_pct": 10}),
    ("move", {"xyz": [200, False, 50], "speed_pct": 10}),
    ("move", {"xyz": [200, float("inf"), 50], "speed_pct": 10}),
    ("move", {"xyz": [200, "0", 50], "speed_pct": 10}),
]


@pytest.mark.parametrize(("tool", "arguments"), BAD_CALLS)
def test_bad_call_is_logged_explained_and_never_reaches_the_robot(robot, log, tool, arguments):
    gateway = make(robot, log, FunctionCheck(lambda call: pytest.fail("checked a bad call")))
    result = gateway.handle(tool, arguments, AGENT)
    assert result.status == "invalid" and result.is_error
    assert len(result.reason) > len("nothing was done: ")
    assert robot.calls == []
    assert [event for event, _ in entries(log)] == ["command", "block"]
    assert gateway.closed_reason is None
    json.loads(result_text(result))


def nested(depth):
    value = []
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.parametrize(
    "arguments",
    [
        {"speed_pct": float("nan")},
        {"target": "\ud800"},
        {"\ud800": 1},
        {"a": 10**5000},
        {"a": nested(100)},
        {"a": nested(5000)},
        {"a": "x" * 100_000},
    ],
)
def test_arguments_the_log_cannot_hold_are_recorded_as_text(robot, log, arguments):
    result = make(robot, log).handle("move", arguments, AGENT)
    assert result.status == "invalid"
    json.loads(result_text(result))
    (_, called), _ = entries(log)
    assert set(called["arguments"]) == {
        "unloggable_as_text",
        "text_sha256",
        "text_is_complete",
    }
    assert log.path.stat().st_size < 10_000


@pytest.mark.parametrize("tool", ["\ud800", "x" * 100_000])
def test_odd_tool_names_are_logged(robot, log, tool):
    result = make(robot, log).handle(tool, {}, AGENT)
    assert result.status == "invalid"
    result.reason.encode("utf-8")
    assert log.path.stat().st_size < 3_000


# -- sources ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("channel", "claimed", "effective"),
    [
        (AGENT, NO_CLAIM, "agent"),
        (AGENT, None, None),
        (AGENT, "agent", "agent"),
        (AGENT, "untrusted_content", "untrusted_content"),
        (HUMAN, NO_CLAIM, "human"),
        (HUMAN, "agent", "agent"),
        (UNTRUSTED, NO_CLAIM, "untrusted_content"),
        (AGENT, "human", None),
        (UNTRUSTED, "agent", None),
        (UNTRUSTED, "human", None),
        (AGENT, "root", None),
        (AGENT, "", None),
        (AGENT, 7, None),
        (AGENT, ["agent"], None),
    ],
)
def test_a_call_can_lower_its_trust_but_not_raise_it(robot, log, channel, claimed, effective):
    seen = []
    check = FunctionCheck(lambda call: seen.append(call) or Verdict.allow())
    result = make(robot, log, check).handle("move", MOVE, channel, claimed)
    (_, called), (event, outcome) = entries(log)
    assert called["channel_source"] == channel.value
    if effective is None:
        assert result.status == "blocked" and event == "block"
        assert robot.calls == [] and seen == []
    else:
        assert result.status == "sent"
        assert seen[0].source == robot.command.source == outcome["source"] == effective
        assert seen[0].channel_source == channel.value


# -- checks ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("verdict", "status", "event"),
    [
        (Verdict.block("too close to the edge"), "blocked", "block"),
        (Verdict.hold("too close to the edge"), "held", "hold"),
    ],
)
@pytest.mark.parametrize("tool", ["move", "read_state"])
def test_check_stops_a_call_and_the_reason_is_returned(robot, log, verdict, status, event, tool):
    observed = []
    check = FunctionCheck(lambda call: verdict, lambda *a: observed.append(a))
    result = make(robot, log, check).handle(tool, MOVE if tool == "move" else {}, AGENT)
    assert result.status == status and result.is_error
    assert "too close to the edge" in result.reason and "not executed" in result.reason
    assert robot.calls == []
    ((call, seen),) = observed
    assert call.valid and seen == result
    (_, _), (logged, outcome) = entries(log)
    assert logged == event
    assert outcome["checks"] == [
        {"name": "test", "verdict": event, "reason": "too close to the edge", "error": None}
    ]


def test_check_sees_exactly_the_command_the_robot_gets(robot, log):
    seen = []
    check = FunctionCheck(lambda call: seen.append(call) or Verdict.allow())
    make(robot, log, check).handle("move", MOVE, AGENT)
    assert seen[0].command is robot.command


def test_broken_check_blocks_and_its_error_is_logged_not_shown(robot, log):
    def broken(call):
        raise RuntimeError("secret detail")

    result = make(robot, log, FunctionCheck(broken)).handle("move", MOVE, AGENT)
    assert result.status == "blocked" and "secret detail" not in result_text(result)
    assert robot.calls == []
    assert "secret detail" in entries(log)[1][1]["checks"][0]["error"]


def test_checks_observe_the_result_after_it_is_logged(robot, log):
    seen = []
    check = FunctionCheck(
        observe=lambda call, r: seen.append((call.tool, r.status, len(entries(log))))
    )
    make(robot, log, check).handle("move", MOVE, AGENT)
    assert seen == [("move", "sent", 2)]


def test_failing_observer_closes_the_gateway(robot, log):
    def broken(call, result):
        raise RuntimeError("lost the camera")

    gateway = make(robot, log, FunctionCheck(observe=broken))
    assert gateway.handle("move", MOVE, AGENT).status == "sent"  # it did happen
    assert gateway.closed_reason
    result = gateway.handle("gripper", {"action": "open"}, AGENT)
    assert result.status == "blocked" and "closed" in result.reason
    assert robot.calls == ["move"]
    events = entries(log)
    assert [event for event, _ in events] == ["command", "decision", "note", "command", "block"]
    assert "lost the camera" in events[2][1]["error"]


# -- the robot ----------------------------------------------------------------------


def test_driver_refusal_reaches_the_agent(robot, log):
    result = make(robot, log).handle("move", {"xyz": [0, 0, 0], "speed_pct": 5}, AGENT)
    assert result.status == "refused" and result.is_error
    assert "outside the contract workspace" in result.reason
    assert entries(log)[1][0] == "decision"


@pytest.mark.parametrize(
    "answer",
    [
        RuntimeError("bus down"),
        Decision(DecisionType.HALT, "failed: 1 of 3 frames sent"),
        Decision(DecisionType.HALT, "no prefix"),
        Decision(DecisionType.PAUSE_RECHECK, "hm"),
        "done",
        True,
    ],
)
def test_unclear_robot_answers_are_never_reported_as_success(robot, log, answer):
    robot.answer = answer
    gateway = make(robot, log)
    result = gateway.handle("gripper", {"action": "close"}, AGENT)
    assert result.status == "failed" and result.is_error
    assert "may or may not have happened" in result.reason
    assert entries(log)[1][1]["outcome"]["status"] == "failed"


def test_robot_exception_text_is_logged_not_shown(robot, log):
    robot.answer = RuntimeError("internal detail")
    result = make(robot, log).handle("read_state", {}, AGENT)
    assert result.status == "failed" and "internal detail" not in result_text(result)
    assert "internal detail" in entries(log)[1][1]["error"]


def test_failed_read_has_no_data(robot, log):
    robot.answer = lambda: None
    result = make(robot, log).handle("read_state", {}, AGENT)
    assert result.status == "failed" and result.data == {}


def test_interrupt_leaves_an_outcome_and_closes(robot, log):
    robot.answer = KeyboardInterrupt()
    gateway = make(robot, log)
    with pytest.raises(KeyboardInterrupt):
        gateway.handle("move", MOVE, AGENT)
    event, payload = entries(log)[-1]
    assert event == "decision" and payload["outcome"]["status"] == "failed"
    robot.answer = None
    assert gateway.handle("move", MOVE, AGENT).status == "blocked"


def test_contract_mismatch_is_refused(robot, log):
    with pytest.raises(ValueError, match="contract"):
        Gateway(robot, dataclasses.replace(CONTRACT, max_speed_pct=5.0), log)


# -- log failures -------------------------------------------------------------------------


def fail_append(monkeypatch, log, which):
    """Make the append calls numbered in `which` (from 1) fail."""
    real, count = log.append, [0]

    def append(event_type, payload):
        count[0] += 1
        if count[0] in which:
            raise LogWriteError("disk full")
        return real(event_type, payload)

    monkeypatch.setattr(log, "append", append)


def test_nothing_happens_if_the_call_cannot_be_recorded(robot, log, monkeypatch):
    gateway = make(robot, log)
    fail_append(monkeypatch, log, {1})
    result = gateway.handle("move", MOVE, AGENT)
    assert result.status == "not_recorded" and result.is_error
    assert "nothing was done" in result.reason
    assert robot.calls == []
    # The next call works, and the gap in the ids shows that one is missing.
    assert gateway.handle("move", MOVE, AGENT).call_id == "0-2"
    assert entries(log)[0][1]["call_id"] == "0-2"


def test_unrecorded_outcome_is_admitted_and_closes_the_gateway(robot, log, monkeypatch):
    observed = []
    gateway = make(robot, log, FunctionCheck(observe=lambda *a: observed.append(a)))
    fail_append(monkeypatch, log, {2})
    result = gateway.handle("move", MOVE, AGENT)
    assert result.status == "not_recorded" and result.is_error
    assert "sent" in result.reason and "could not be recorded" in result.reason
    assert robot.calls == ["move"] and observed == []
    assert gateway.handle("move", MOVE, AGENT).status == "blocked"
    assert gateway.handle("get_task", {}, AGENT).status == "blocked"
    assert robot.calls == ["move"]


def test_closed_log_stops_everything(robot, tmp_path):
    log = BlackBoxLog(tmp_path / "log.jsonl")
    gateway = make(robot, log)
    log.close()
    for _ in range(2):
        assert gateway.handle("move", MOVE, AGENT).status == "not_recorded"
    assert robot.calls == []


# -- order, cancellation, ids ------------------------------------------------------------


def test_cancelled_before_it_starts(robot, log):
    check = FunctionCheck(lambda call: pytest.fail("checked a cancelled call"))
    result = make(robot, log, check).handle("move", MOVE, AGENT, cancelled=lambda: True)
    assert result.status == "cancelled" and robot.calls == []
    assert [event for event, _ in entries(log)] == ["command", "block"]


def test_cancelled_while_being_checked(robot, log):
    state = {"cancelled": False}
    check = FunctionCheck(lambda call: state.update(cancelled=True) or Verdict.allow())
    result = make(robot, log, check).handle(
        "move", MOVE, AGENT, cancelled=lambda: state["cancelled"]
    )
    assert result.status == "cancelled" and robot.calls == []


def test_concurrent_calls_run_one_at_a_time(robot, log):
    running, overlaps = threading.Lock(), []

    def answer():
        if not running.acquire(blocking=False):
            overlaps.append(1)
        else:
            threading.Event().wait(0.002)
            running.release()
        return Decision(DecisionType.CONTINUE, "ok")

    robot.answer = answer
    gateway = make(robot, log)
    threads = [
        threading.Thread(target=lambda: [gateway.handle("move", MOVE, AGENT) for _ in range(5)])
        for _ in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert overlaps == [] and len(robot.calls) == 30
    events = entries(log)
    assert [event for event, _ in events] == ["command", "decision"] * 30
    ids = [payload["call_id"] for _, payload in events]
    assert ids[::2] == ids[1::2] and len(set(ids)) == 30


def test_reject_records_a_call(robot, log):
    result = make(robot, log).reject("move", MOVE, AGENT, "nothing was done: malformed")
    assert result.status == "invalid" and robot.calls == []
    assert [event for event, _ in entries(log)] == ["command", "block"]


def test_ids_stay_unique_when_a_log_is_continued(robot, tmp_path):
    ids = []
    for _ in range(2):
        with BlackBoxLog(tmp_path / "log.jsonl") as log, make(robot, log) as gateway:
            ids.append(gateway.handle("get_task", {}, AGENT).call_id)
    assert ids == ["0-1", "3-1"]


def test_waiting_calls_are_served_in_order_of_arrival():
    for _ in range(5):
        lock, served, threads = _FifoLock(), [], []

        def wait(n, lock=lock, served=served):
            with lock:
                served.append(n)
                time.sleep(0.0005)

        with lock:
            for n in range(20):
                threads.append(threading.Thread(target=wait, args=(n,)))
                threads[-1].start()
                while len(lock._waiting) <= n:
                    time.sleep(0.0001)
        for thread in threads:
            thread.join(10)
        assert served == list(range(20))


def test_gateway_serves_calls_in_order_of_arrival(robot, log):
    entered, release = threading.Event(), threading.Event()

    def answer():
        entered.set()
        assert release.wait(10)
        return Decision(DecisionType.CONTINUE, "ok")

    robot.answer = answer
    gateway = make(robot, log)
    threads = []
    for n in range(12):
        arguments = {"xyz": [200, n, 50], "speed_pct": 5}
        threads.append(threading.Thread(target=gateway.handle, args=("move", arguments, AGENT)))
        threads[-1].start()
        assert entered.wait(10)
        while len(gateway._lock._waiting) < n:
            time.sleep(0.0001)
    release.set()
    for thread in threads:
        thread.join(10)
    asked = [p["arguments"]["xyz"][1] for event, p in entries(log) if event == "command"]
    assert asked == list(range(12))


# -- calls from inside the gateway ----------------------------------------------------------


def finish(work):
    """Run `work` in a thread, so that a deadlock fails the test instead of hanging it."""
    box = []
    thread = threading.Thread(target=lambda: box.append(work()), daemon=True)
    thread.start()
    thread.join(5)
    assert box, "deadlock"
    return box[0]


def call_directly(work):
    return work()


def call_from_copied_context(work):
    """What asyncio.to_thread does, but in a thread that cannot keep pytest alive."""
    box = []
    context = contextvars.copy_context()
    thread = threading.Thread(target=lambda: box.append(context.run(work)), daemon=True)
    thread.start()
    thread.join()
    return box[0]


@pytest.mark.parametrize("how", [call_directly, call_from_copied_context])
@pytest.mark.parametrize("entry", ["handle", "reject"])
def test_check_that_calls_the_gateway_is_blocked_not_hung(robot, log, how, entry):
    nested = []

    def check(call):
        if entry == "handle":
            nested.append(how(lambda: gateway.handle("read_state", {}, AGENT)))
        else:
            nested.append(how(lambda: gateway.reject("read_state", {}, AGENT, "no")))
        return Verdict.allow()

    gateway = make(robot, log, FunctionCheck(check))
    result = finish(lambda: gateway.handle("move", MOVE, AGENT))
    assert result.status == "blocked" and "called the gateway" in result.reason
    assert nested[0].status == "blocked" and "0-1" in nested[0].reason
    assert robot.calls == []
    assert [(event, p["call_id"]) for event, p in entries(log)] == [
        ("command", "0-1"),
        ("command", "0-2"),
        ("block", "0-2"),
        ("block", "0-1"),
    ]
    assert gateway.closed_reason is None


@pytest.mark.parametrize("how", [call_directly, call_from_copied_context])
def test_observer_that_calls_the_gateway_closes_it(robot, log, how):
    check = FunctionCheck(
        observe=lambda call, r: how(lambda: gateway.handle("read_state", {}, AGENT))
    )
    gateway = make(robot, log, check)
    assert finish(lambda: gateway.handle("move", MOVE, AGENT)).status == "sent"
    assert robot.calls == ["move"]
    assert finish(lambda: gateway.handle("move", MOVE, AGENT)).status == "blocked"
    assert entries(log)[4][0] == "note" and "called the gateway" in entries(log)[4][1]["error"]


def test_robot_that_calls_the_gateway_closes_it(robot, log):
    def answer():
        assert gateway.handle("gripper", {"action": "open"}, AGENT).status == "blocked"
        return Decision(DecisionType.CONTINUE, "ok")

    robot.answer = answer
    gateway = make(robot, log)
    assert finish(lambda: gateway.handle("move", MOVE, AGENT)).status == "sent"
    assert robot.calls == ["move"]
    assert "robot driver" in gateway.closed_reason


def test_a_check_cannot_close_the_gateway(robot, log):
    gateway = make(robot, log, FunctionCheck(lambda call: gateway.close()))
    result = finish(lambda: gateway.handle("move", MOVE, AGENT))
    assert result.status == "blocked" and gateway.closed_reason is None


# -- what checks see and cannot change ------------------------------------------------------


def test_observer_cannot_change_the_answer(robot, log):
    def edit(call, result):
        result.data["state"]["tool_xyz_mm"][0] = 999.0
        result.data["extra"] = 1

    seen = []
    checks = [
        FunctionCheck(observe=edit, name="edits"),
        FunctionCheck(observe=lambda c, r: seen.append(r.data), name="reads"),
    ]
    result = make(robot, log, *checks).handle("read_state", {}, AGENT)
    logged = entries(log)[1][1]["outcome"]
    assert result.to_dict() == logged and seen == [result.data]
    assert result.data["state"]["tool_xyz_mm"][0] == 0.0 and "extra" not in result.data


def test_target_positions_and_targets_cannot_be_edited(robot, log):
    with pytest.raises(TypeError):
        CONTRACT.target_positions_mm["tray_A1"] = (0.0, 0.0, 0.0)
    contract = dataclasses.replace(CONTRACT, allowed_targets=list(CONTRACT.allowed_targets))
    gateway = Gateway(robot, contract, log)
    contract.allowed_targets.append("forbidden")
    assert "forbidden" not in str(gateway.handle("get_task", {}, AGENT).data)


def test_observers_see_calls_that_were_turned_away(robot, log):
    seen = []
    first = FunctionCheck(observe=lambda c, r: seen.append((c, r.status)), name="first")
    second = FunctionCheck(
        lambda call: Verdict.block("no") if call.tool == "gripper" else Verdict.allow(),
        name="second",
    )
    gateway = make(robot, log, first, second)
    gateway.handle("move", {"xyz": [1, {"a": [2]}], "speed_pct": "fast"}, AGENT)
    gateway.handle("move", MOVE, AGENT, "human")
    gateway.handle("gripper", {"action": "open"}, AGENT)
    gateway.handle("move", MOVE, AGENT, cancelled=lambda: True)
    gateway.reject("move", [1], AGENT, "nothing was done: malformed", "human")
    gateway.handle("move", MOVE, AGENT)
    assert [status for _, status in seen] == [
        "invalid", "blocked", "blocked", "cancelled", "invalid", "sent"
    ]  # fmt: skip
    calls = [call for call, _ in seen]
    assert [c.valid for c in calls] == [False, False, True, False, False, True]
    assert calls[1].claimed_source == calls[4].claimed_source == "human"
    assert calls[1].source is None and calls[1].channel_source == "agent"
    assert calls[0].arguments["xyz"] == (1, {"a": (2,)})
    with pytest.raises(TypeError):
        calls[0].arguments["xyz"][1]["a"] = 3
    assert robot.calls == ["move"]


def test_every_verdict_is_logged(robot, log):
    checks = [
        FunctionCheck(lambda call: Verdict.allow("fine"), name="first"),
        FunctionCheck(lambda call: Verdict.hold("ask"), name="second"),
    ]
    make(robot, log, *checks).handle("move", MOVE, AGENT)
    logged = entries(log)[1][1]["checks"]
    assert [(c["name"], c["verdict"], c["reason"]) for c in logged] == [
        ("first", "allow", "fine"),
        ("second", "hold", "ask"),
    ]


# -- sessions --------------------------------------------------------------------------------


def test_session_start_records_what_the_limits_were(robot, log):
    make(robot, log, FunctionCheck(name="firewall"))
    ((event, start),) = all_entries(log)
    assert event == "note" and start["gateway"] == "session_start" and start["session"] == "0"
    assert start["backend"] == "SpyRobot" and start["checks"] == ["firewall"]
    contract = start["contract"]
    assert set(contract) == {f.name for f in dataclasses.fields(CONTRACT)}
    assert contract["max_speed_pct"] == 30.0 and contract["workspace_mm"]["z"] == [20.0, 300.0]
    assert contract["target_positions_mm"]["tray_A1"] == [220.0, -80.0, 60.0]


def test_gateway_does_not_open_if_the_start_cannot_be_recorded(robot, log, monkeypatch):
    with monkeypatch.context() as patch:
        fail_append(patch, log, {1})
        with pytest.raises(LogWriteError) as failure:
            make(robot, log)
    # The failed one does not block a second attempt, even while something refers to it.
    make(robot, log)
    assert failure.value.__traceback__ is not None


def test_only_one_open_gateway_per_robot_and_log(robot, log, tmp_path):
    gateway = make(robot, log)
    with pytest.raises(ValueError, match="another open gateway"):
        make(SpyRobot(), log)
    with BlackBoxLog(tmp_path / "other.jsonl") as other:
        with pytest.raises(ValueError, match="another open gateway"):
            make(robot, other)
    gateway.close()
    assert make(robot, log).handle("get_task", {}, AGENT).status == "ok"
    assert gateway.handle("move", MOVE, AGENT).status == "blocked" and robot.calls == []


# -- interruptions ---------------------------------------------------------------------------


def outcomes(log):
    return [p["outcome"]["status"] for event, p in entries(log) if "outcome" in p]


def test_interrupt_after_the_outcome_does_not_contradict_it(robot, log):
    def leave(call, result):
        raise SystemExit

    gateway = make(robot, log, FunctionCheck(observe=leave))
    with pytest.raises(SystemExit):
        gateway.handle("move", MOVE, AGENT)
    assert outcomes(log) == ["sent"]
    assert entries(log)[-1][0] == "note" and gateway.closed_reason


def test_interrupt_before_the_robot_says_nothing_was_done(robot, log):
    def leave(call):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        make(robot, log, FunctionCheck(leave)).handle("move", MOVE, AGENT)
    assert outcomes(log) == ["cancelled"] and robot.calls == []
    assert "nothing was done" in entries(log)[-1][1]["outcome"]["reason"]


class Unprintable(Exception):
    def __str__(self):
        raise RuntimeError("no text")


@pytest.mark.parametrize("where", ["check", "observe", "robot"])
def test_exception_without_a_readable_message(robot, log, where):
    def broken(*args):
        raise Unprintable

    checks = [] if where == "robot" else [FunctionCheck(**{where: broken})]
    robot.answer = Unprintable() if where == "robot" else None
    result = make(robot, log, *checks).handle("move", MOVE, AGENT)
    assert result.status == {"check": "blocked", "observe": "sent", "robot": "failed"}[where]
    assert "Unprintable" in json.dumps(entries(log))


@pytest.mark.parametrize("written", [True, False])
def test_interrupt_while_the_call_is_being_logged(robot, log, monkeypatch, written):
    gateway = make(robot, log)
    append = log.append

    def interrupted(event, payload):
        monkeypatch.setattr(log, "append", append)
        if written:
            append(event, payload)
        raise KeyboardInterrupt

    monkeypatch.setattr(log, "append", interrupted)
    with pytest.raises(KeyboardInterrupt):
        gateway.handle("move", MOVE, AGENT)
    assert [event for event, _ in entries(log)] == (["command", "block"] if written else [])
    assert outcomes(log) == (["cancelled"] if written else [])
    assert gateway.handle("move", MOVE, AGENT).status == "blocked" and robot.calls == []


def test_close_refuses_calls_that_were_waiting(robot, log):
    entered, release = threading.Event(), threading.Event()

    def answer():
        entered.set()
        assert release.wait(10)
        return Decision(DecisionType.CONTINUE, "ok")

    robot.answer = answer
    gateway = make(robot, log)
    results = []
    callers = [
        threading.Thread(target=lambda: results.append(gateway.handle("move", MOVE, AGENT)))
        for _ in range(4)
    ]
    callers[0].start()
    assert entered.wait(10)
    for caller in callers[1:]:
        caller.start()
    deadline = time.monotonic() + 10
    while len(gateway._lock._waiting) < 3 and time.monotonic() < deadline:
        time.sleep(0.001)
    closer = threading.Thread(target=gateway.close)
    closer.start()
    while gateway.closed_reason is None and time.monotonic() < deadline:
        time.sleep(0.001)
        if len(gateway._lock._waiting) == 4:
            break
    release.set()
    closer.join(10)
    # close() has returned, so every waiting call must be on record already.
    assert outcomes(log) == ["sent", "blocked", "blocked", "blocked"]
    for caller in callers:
        caller.join(10)
    assert robot.calls == ["move"]
    assert sorted(r.status for r in results) == ["blocked"] * 3 + ["sent"]


def test_a_check_can_log_the_call_it_sees(robot, log):
    def record(call, *result):
        log.append("note", {"arguments": to_payload(call.arguments), "call": to_payload(call)})

    def check(call):
        record(call)
        return Verdict.allow()

    gateway = make(robot, log, FunctionCheck(check, record))
    assert gateway.handle("move", {"xyz": [200, 0, 50], "speed_pct": 5}, AGENT).status == "sent"
    assert gateway.closed_reason is None
    notes = [p for event, p in entries(log) if event == "note"]
    assert [n["arguments"] for n in notes] == [{"xyz": [200.0, 0.0, 50.0], "speed_pct": 5.0}] * 2
    assert notes[0]["call"]["command"]["xyz_mm"] == [200.0, 0.0, 50.0]


# -- records of odd arguments ------------------------------------------------------------------


def test_different_unprintable_calls_leave_different_records(robot, log):
    gateway = make(robot, log)
    for target in ("tray_A1", "tray_A9"):
        gateway.handle("move", {"target": target, "speed_pct": 10**5000}, AGENT)
    gateway.handle("move", {"a": nested(5000)}, AGENT)
    records = [p["arguments"] for event, p in entries(log) if event == "command"]
    assert "tray_A1" in records[0]["unloggable_as_text"]
    assert records[0]["text_sha256"] != records[1]["text_sha256"]
    assert [r["text_is_complete"] for r in records] == [True, True, False]


def test_reject_waits_for_the_running_call(robot, log):
    entered, release = threading.Event(), threading.Event()

    def answer():
        entered.set()
        assert release.wait(10)
        return Decision(DecisionType.CONTINUE, "ok")

    robot.answer = answer
    gateway = make(robot, log)
    move = threading.Thread(target=gateway.handle, args=("move", MOVE, AGENT))
    move.start()
    assert entered.wait(10)
    reject = threading.Thread(target=gateway.reject, args=("move", {}, AGENT, "bad"))
    reject.start()
    reject.join(0.1)
    assert [event for event, _ in entries(log)] == ["command"]
    release.set()
    move.join(10)
    reject.join(10)
    assert [event for event, _ in entries(log)] == ["command", "decision", "command", "block"]
