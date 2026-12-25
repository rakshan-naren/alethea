import dataclasses
from types import MappingProxyType

import pytest

from blindspot.agent import Check, Pipeline, ToolCall, Verdict, VerdictType

CALL = ToolCall("0-1", "gripper", "agent", "agent", MappingProxyType({"action": "open"}), None, 0.0)


class Fixed(Check):
    def __init__(self, name, answer):
        self.name = name
        self.answer = answer
        self.seen = 0

    def check(self, call):
        self.seen += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_empty_pipeline_has_no_objections():
    assert Pipeline().evaluate(CALL) == []


def test_checks_run_in_order_and_stop_at_the_first_objection():
    first = Fixed("first", Verdict.allow())
    second = Fixed("second", Verdict.hold("ask someone"))
    third = Fixed("third", Verdict.block("no"))
    records = Pipeline([first, second, third]).evaluate(CALL)
    assert [r.name for r in records] == ["first", "second"]
    assert records[-1].verdict == Verdict(VerdictType.HOLD, "ask someone")
    assert third.seen == 0


@pytest.mark.parametrize("answer", [None, True, "allow", VerdictType.ALLOW, RuntimeError("boom")])
def test_a_broken_check_blocks(answer):
    (record,) = Pipeline([Fixed("bad", answer)]).evaluate(CALL)
    assert record.verdict.type is VerdictType.BLOCK
    assert "bad" in record.verdict.reason
    assert record.error


@pytest.mark.parametrize("make", [Verdict.block, Verdict.hold])
@pytest.mark.parametrize("reason", ["", "  ", None])
def test_block_and_hold_need_a_reason(make, reason):
    with pytest.raises(ValueError):
        make(reason)


def test_verdict_type_must_be_a_verdict_type():
    with pytest.raises(ValueError):
        Verdict("allow")


@pytest.mark.parametrize("names", [["a", "a"], [""], [None]])
def test_check_names_must_be_unique_and_present(names):
    with pytest.raises(ValueError):
        Pipeline([Fixed(name, Verdict.allow()) for name in names])


def test_a_check_cannot_change_the_call():
    with pytest.raises(dataclasses.FrozenInstanceError):
        CALL.tool = "move"
    with pytest.raises(TypeError):
        CALL.arguments["action"] = "close"
