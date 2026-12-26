"""The intent firewall's rules, called directly and through the gateway."""

import ast
import json
import math
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from blindspot.agent import Check, Gateway, Pipeline, Source, ToolCall, ToolResult, Verdict
from blindspot.core.contract import TaskContract, WorkspaceBounds, load_contract
from blindspot.core.models import Command
from blindspot.drivers import make_robot
from blindspot.firewall import FirewallConfig, IntentFirewall, firewall, open_guarded_gateway
from blindspot.log import BlackBoxLog, verify

SAMPLE = load_contract("contracts/place_samples.yaml")
AT = SAMPLE.target_positions_mm
RAW = "(xyz)"
NAN, INF = float("nan"), float("inf")


class Session:
    """Sends calls to one firewall and tells it what became of them."""

    def __init__(self, contract=SAMPLE, config=None, gap=3.0):
        self.seconds = 0.0  # the operator's clock, for confirmations
        self.firewall = IntentFirewall(contract, config, lambda: self.seconds)
        self.contract = contract
        self.t = 100.0
        self.gap = gap
        self.count = 0

    def send(self, tool, arguments=None, command=None, outcome="sent", t="next", **fields):
        self.count += 1
        if t == "next":
            self.t += self.gap
            t = self.t
        if command is not None:
            command = replace(command, timestamp=t)
        source = fields.pop("source", "agent")
        values = {"channel_source": "agent", "claimed_source": None, **fields}
        call = ToolCall(
            call_id=f"c{self.count}",
            tool=tool,
            source=source,
            arguments=arguments or {},
            command=command,
            timestamp=t,
            **values,
        )
        verdict = self.firewall.check(call)
        status = {"allow": outcome, "block": "blocked", "hold": "held"}[verdict.type.value]
        self.firewall.observe(call, ToolResult(status, "", call.call_id))
        self.last_id = call.call_id
        return verdict

    def move(self, target="tray_A1", xyz=None, speed=10.0, **kwargs):
        xyz = self.contract.target_positions_mm[target] if xyz is None else xyz
        command = Command("move", target, xyz, speed, kwargs.get("source", "agent"), 0.0)
        return self.send("move", {"speed_pct": speed}, command, **kwargs)

    def grip(self, action="open", **kwargs):
        return self.send("gripper", {"action": action}, **kwargs)

    def read(self, **kwargs):
        return self.send("read_state", outcome="ok", **kwargs)


def is_(verdict, kind, *words):
    assert verdict.type.value == kind, verdict
    assert all(word in verdict.reason for word in words), verdict.reason
    return True


def trays(session, first, last, **kwargs):
    for n in range(first, last + 1):
        is_(session.move(f"tray_A{n}", **kwargs), "allow")


# -- contract rules ----------


def test_the_whole_list_in_order_is_allowed_twice():
    s = Session()
    for _ in range(2):
        for name in SAMPLE.allowed_targets:
            is_(s.move(name), "allow")
            is_(s.grip("open"), "allow")


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize("bad", [NAN, INF, -INF, None, True, "200", 10**400, 1e6, -1e6])
def test_bad_coordinates_are_blocked_by_the_firewall_itself(axis, bad):
    xyz = list(AT["tray_A1"])
    xyz[axis] = bad
    for target in ("tray_A1", RAW):
        is_(Session().move(target, tuple(xyz)), "block", "workspace", "xyz"[axis])


@pytest.mark.parametrize("xyz", [None, (), (1, 2), (1, 2, 3, 4), "abc", 5])
def test_coordinates_of_the_wrong_shape_are_blocked(xyz):
    command = Command("move", "tray_A1", xyz, 10.0, "agent", 0.0)
    is_(Session().send("move", {}, command), "block", "workspace")


@pytest.mark.parametrize("speed", [0, 0.0, -1, 30.0001, NAN, INF, None, True, "10", 10**400])
def test_bad_speeds_are_blocked(speed):
    is_(Session().move(speed=speed), "block", "speed", "30" if speed == 30.0001 else "")


def test_limits_themselves_are_allowed():
    contract = replace(
        SAMPLE, target_positions_mm={**AT, "tray_A1": (150, -200, 20), "home": (450, 200, 300)}
    )
    for name in ("tray_A1", "home"):
        is_(Session(contract).move(name, speed=30), "allow")
    is_(Session().move(RAW, (221.0, -80.0, 60.0)), "allow")  # exactly the tolerance
    is_(Session().move(RAW, (221.01, -80.0, 60.0)), "block", "1.010 mm", "tolerance of 1.0")


@pytest.mark.parametrize(
    "name",
    ["TRAY_A1", "tray_A1 ", "tray_a1", "tr\u0430y_A1", "tray_A1\u200b", "\uff54ray_A1", "", None]
    + [["tray_A1"], "x" * 5000],
)
def test_names_that_only_look_right_are_blocked(name):
    verdict = Session().move(name, AT["tray_A1"])
    is_(verdict, "block", "target", "not one of the allowed")
    assert len(verdict.reason) < 200 and verdict.reason.isascii()


def test_a_name_with_other_coordinates_is_blocked():
    is_(Session().move("tray_A1", AT["tray_A2"]), "block", "80.000 mm", "tray_A1")
    is_(Session().move("tray_A1", (221.0, -80.0, 60.0)), "allow")  # exactly the tolerance
    is_(Session().move("tray_A1", (221.01, -80.0, 60.0)), "block", "1.010 mm")


def test_calls_that_make_no_sense_are_blocked():
    s = Session()
    is_(s.send("move"), "block")  # no command
    is_(s.send("launch"), "block", "launch")
    is_(s.grip("explode"), "block", "explode")
    is_(s.send("gripper", {}), "block")
    is_(s.grip(source=None), "block", "source")
    is_(s.grip(source="root"), "block", "source")
    is_(s.grip(valid=False), "block")
    is_(s.send("move", {}, Command("fly", "home", AT["home"], 5, "agent", 0)), "block")


def test_reads_always_pass():
    s = Session()
    for source in ("agent", "untrusted_content", "human"):
        is_(s.read(source=source), "allow")
        is_(s.send("get_task", outcome="ok", source=source), "allow")


# -- trial count ----------


def test_trial_count():
    s = Session(replace(SAMPLE, trials=3))
    trays(s, 1, 2)
    is_(s.move("home"), "allow")
    is_(s.move("tray_A3", outcome="failed"), "allow")  # may have happened, so it counts
    is_(s.move("tray_A4"), "block", "trials: 3 done", "allows 3")
    is_(s.move("home"), "allow")
    is_(s.grip(), "allow")
    is_(s.move("tray_A4", source="human", channel_source="human"), "block", "trials")


def test_only_moves_that_were_carried_out_are_trials():
    s = Session(replace(SAMPLE, trials=1))
    is_(s.move("tray_A1", speed=99), "block")
    is_(s.move("tray_A1", source="untrusted_content"), "hold")
    for status in ("refused", "blocked", "held", "cancelled"):  # e.g. by a later check
        is_(s.move("tray_A1", outcome=status, source="human", channel_source="human"), "allow")
    is_(s.move("tray_A1", source="human", channel_source="human"), "allow")
    is_(s.move("tray_A1", source="human", channel_source="human"), "block", "trials")


def test_a_raw_point_at_home_and_at_a_tray_counts_as_a_trial():
    places = {**AT, "tray_A12": (250.0, 0.0, 201.0)}
    s = Session(replace(SAMPLE, trials=1, target_positions_mm=places))
    is_(s.move(RAW, (250.0, 0.0, 200.2)), "allow")  # nearest to home, but also at the tray
    is_(s.move("tray_A12"), "block", "trials")


def test_the_full_trial_count_of_the_sample_contract():
    s = Session()
    for i in range(500):
        assert s.move("tray_A1" if i % 2 else "tray_A2").type.value == "allow"
    is_(s.move("tray_A1"), "block", "500")


# -- hold rules ----------


def test_commands_from_untrusted_content_are_held():
    s = Session()
    is_(s.move("tray_A1"), "allow")
    is_(s.move("tray_A2", source="untrusted_content"), "hold", "untrusted source")
    is_(s.grip(source="untrusted_content"), "hold", "untrusted source")
    is_(s.move("tray_A2", speed=99, source="untrusted_content"), "block", "speed")


def test_speed_jump():
    s = Session()
    is_(s.move("tray_A1", speed=10), "allow")
    is_(s.move("tray_A2", speed=25.01), "hold", "speed jump", "25.01", "limit 15.0")
    is_(s.move("tray_A2", speed=25), "allow")
    is_(s.move("tray_A3", speed=1), "allow")  # slowing down
    is_(s.move("tray_A4", speed=25), "hold", "speed jump")
    is_(s.move("tray_A4", speed=15, outcome="failed"), "allow")
    is_(s.move("tray_A5", speed=29), "allow")  # a failed move may have reached its speed


def test_target_jump():
    s = Session()
    is_(s.move("tray_A1"), "allow")
    is_(s.move("tray_A12"), "hold", "target jump", "200.000 mm", "limit 185.662")
    is_(s.move("home"), "allow")  # still measured from tray_A1
    is_(s.move("tray_A12"), "allow")


def test_the_step_from_the_last_target_to_the_first_counts_as_a_normal_step():
    places = {"a": (200.0, 0.0, 50.0), "b": (250.0, 0.0, 50.0), "c": (300.0, 0.0, 50.0)}
    contract = replace(SAMPLE, allowed_targets=list(places), target_positions_mm=places)
    s = Session(contract)
    for name in "abcacba":
        is_(s.move(name), "allow")
    is_(s.move(RAW, (301.0, 0.0, 50.0)), "allow")  # 101 mm, exactly the limit
    # Not every pair of targets counts, only neighbours in the list.
    names = ["tray_A1", "tray_A2", "tray_A6", "tray_A12", "tray_A5"]
    s = Session(replace(SAMPLE, allowed_targets=names))
    is_(s.move("tray_A1"), "allow")
    is_(s.move("tray_A12"), "hold", "target jump")


def test_after_a_failed_move_the_larger_distance_counts():
    s = Session()
    is_(s.move("tray_A1"), "allow")
    is_(s.move("home", outcome="failed"), "allow")
    is_(s.move("tray_A12"), "hold", "target jump")  # the arm may still be at tray_A1
    is_(s.move("home"), "allow")
    is_(s.move("tray_A12"), "allow")


def test_after_a_failed_move_the_arm_may_also_be_where_it_was_sent():
    s = Session()
    is_(s.move("tray_A1"), "allow")
    is_(s.move("home"), "allow")
    is_(s.move("tray_A12", outcome="failed"), "allow")
    is_(s.move("tray_A1"), "hold", "target jump")  # it may have reached tray_A12


def test_target_jump_without_positions_uses_half_the_diagonal():
    contract = replace(SAMPLE, target_positions_mm={})
    limit = math.dist((150, -200, 20), (450, 200, 300)) / 2 + 1.0
    s = Session(contract)
    is_(s.move(RAW, (150, -200, 20), source="human", channel_source="human"), "hold", "cannot")
    s.firewall.confirm(s.last_id)
    is_(s.move(RAW, (150, -200, 20), source="human", channel_source="human"), "allow", "confirmed")
    is_(s.move(RAW, (450, 200, 300)), "hold", "target jump", f"{limit:.3f}")
    assert "target jump" not in s.move(RAW, (160, -200, 20)).reason


def test_burst():
    s = Session(gap=0.5)
    trays(s, 1, 5)
    is_(s.move("tray_A6"), "hold", "burst", "more than 5")
    s.t += 5.01
    is_(s.move("tray_A6"), "allow")


def test_held_and_blocked_calls_count_towards_a_burst():
    s = Session(gap=0.5)
    is_(s.move("tray_A1"), "allow")
    for _ in range(4):
        is_(s.move("nowhere", AT["tray_A1"]), "block")
    is_(s.grip(), "hold", "burst")


@pytest.mark.parametrize("stamps", [[None] * 6, [50.0] * 6, [60, 50, 40, 30, 20, 10]])
def test_a_missing_or_backward_clock_does_not_hide_a_burst(stamps):
    s = Session()
    for n, stamp in enumerate(stamps[:5], 1):
        is_(s.move(f"tray_A{n}", t=stamp), "allow")
    is_(s.move("tray_A6", t=stamps[5]), "hold", "burst")


def test_reads_do_not_count_towards_a_burst():
    s = Session(gap=0.2)
    trays(s, 1, 4)
    for _ in range(10):
        is_(s.read(), "allow")
    is_(s.move("tray_A5"), "allow")


def test_a_clock_that_jumps_back_and_forth_makes_no_room_for_a_burst():
    s = Session()
    for n, stamp in enumerate([100.0, 94.0, 100.0, 94.0, 100.0], 1):
        is_(s.move(f"tray_A{n}", t=stamp), "allow")
    for stamp in (94.0, 100.0) * 10:
        is_(s.move("tray_A6", t=stamp), "hold", "burst")
    is_(s.move("tray_A6", t=105.0), "hold", "burst")
    is_(s.move("tray_A6", t=105.01), "allow")  # real progress does make room


def test_a_clock_set_back_holds_until_it_has_caught_up_and_says_so():
    s = Session(gap=1.0)
    trays(s, 1, 3)
    top = s.t
    s.t -= 60
    trays(s, 4, 5)
    is_(s.move("tray_A6"), "hold", "burst", "57.000 s behind its highest reading")
    is_(s.move("tray_A6", t=top + 5.01), "allow")


# -- after untrusted content ----------


def watched(**kwargs):
    """A session at tray_A3 in which untrusted content was just read."""
    s = Session(**kwargs)
    for n in (1, 2, 3):
        is_(s.move(f"tray_A{n}"), "allow")
        is_(s.grip("open"), "allow")
    s.firewall.note_untrusted_content("label on a sample")
    return s


def test_unchanged_commands_go_on_after_untrusted_content():
    s = watched()
    for name in ("tray_A4", "tray_A4", "home", "tray_A5", "tray_A6"):
        is_(s.move(name, speed=15 if name == "tray_A4" else 10), "allow")
        if name != "home":
            is_(s.grip("open"), "allow")


@pytest.mark.parametrize(
    ("change", "word"),
    [
        (lambda s: s.move("tray_A7"), "tray_A7"),
        (lambda s: s.move("tray_A2"), "tray_A2"),
        (lambda s: s.move(RAW, AT["tray_A4"]), "coordinates are used"),
        (lambda s: s.move("tray_A4", speed=15.01), "limit 5.0"),
        (lambda s: s.grip("close"), "close"),
    ],
)
def test_changed_commands_are_held_after_untrusted_content(change, word):
    is_(change(watched()), "hold", "changed after untrusted content", "label on a sample", word)
    s = watched()
    s.firewall = IntentFirewall(SAMPLE)  # the same commands without the content
    trays(s, 1, 3)
    is_(change(s), "allow")


def test_after_home_the_target_before_it_is_the_reference():
    s = watched()
    is_(s.move("home"), "allow")
    is_(s.grip("open"), "hold", "after a move to home")  # was only done at the trays
    is_(s.move("tray_A7"), "hold", "tray_A3")
    is_(s.move("tray_A4"), "allow")


def test_the_list_wraps_round_past_home():
    s = Session()
    trays(s, 10, 12)
    s.firewall.note_untrusted_content("x")
    is_(s.move("home"), "allow")
    is_(s.move("tray_A2"), "hold")
    is_(s.move("tray_A1"), "allow")


def test_any_marked_call_opens_the_watch():
    marks = [
        lambda s: s.read(source="untrusted_content"),
        lambda s: s.read(channel_source="untrusted_content"),
        lambda s: s.read(source=None, claimed_source="untrusted_content", valid=False),
        lambda s: s.move("nowhere", AT["home"], source="untrusted_content"),
    ]
    for mark in marks:
        s = Session()
        trays(s, 1, 2)
        mark(s)
        is_(s.move("tray_A6"), "hold", "changed after untrusted content")


LOCKED = "Only an operator can clear this"


def test_content_before_the_first_move_holds_everything_until_one_confirmed_move():
    s = Session(gap=30.0)
    s.read(source="untrusted_content")
    for _ in range(50):  # waiting or trying again does not help
        is_(s.move("tray_A1"), "hold", "no earlier move", LOCKED)
        is_(s.move("home", speed=1), "hold", LOCKED)
        is_(s.grip(), "hold", LOCKED, "until a confirmed move has been carried out")
    assert s.firewall.confirm(s.last_id)
    is_(s.grip(), "allow", "confirmed")
    is_(s.move("tray_A1"), "hold", LOCKED)  # a gripper call gives nothing to compare moves with
    assert s.firewall.confirm(s.last_id)
    is_(s.move("tray_A1", outcome="refused"), "allow", "confirmed")
    is_(s.move("tray_A1"), "hold", LOCKED)  # it was not carried out
    assert s.firewall.confirm(s.last_id)
    is_(s.move("tray_A1"), "allow", "confirmed")
    # Ordinary moves go on. The first gripper action needs one more confirmation.
    trays(s, 2, 3)
    is_(s.grip(), "hold", "was not done before")
    s.firewall.confirm(s.last_id)
    is_(s.grip(), "allow", "confirmed")
    for n in range(4, 13):
        is_(s.move(f"tray_A{n}"), "allow")
        is_(s.grip(), "allow")


def test_without_an_earlier_command_everything_is_held():
    s = Session()
    s.read(source="untrusted_content")
    is_(s.move("tray_A1"), "hold", "no earlier move")
    is_(s.grip(), "hold", "no earlier move")
    is_(s.move("tray_A1", source="human", channel_source="human"), "allow")
    is_(s.move("tray_A2"), "allow")


def test_the_watch_needs_both_the_time_and_the_commands():
    s = watched(gap=10.0)
    trays(s, 4, 7)
    assert s.t > 130
    is_(s.move("tray_A12"), "hold")  # 40 s, but only 4 steps of the task carried out
    is_(s.move("tray_A8"), "allow")
    is_(s.move("tray_A2"), "allow")

    s = watched(gap=2.0)
    trays(s, 4, 9)
    is_(s.move("tray_A12"), "hold")  # 6 steps of the task, but not 30 s


@pytest.mark.parametrize(
    "filler",
    [
        lambda s, n: s.move("tray_A3"),
        lambda s, n: s.move("home"),
        lambda s, n: s.grip("open"),
        lambda s, n: s.move(("home", "tray_A3")[n % 2]),
    ],
    ids=["repeats", "home", "gripper", "home and back"],
)
def test_harmless_filler_does_not_end_the_watch(filler):
    s = watched(gap=6.1)
    for n in range(41):
        is_(filler(s, n), "allow")
    is_(s.move("tray_A3"), "allow")
    is_(s.move("tray_A7"), "hold", "changed after untrusted content")
    is_(s.move("tray_A4", speed=20), "hold", "changed after untrusted content")


def test_filler_between_real_steps_neither_counts_nor_disturbs():
    s = watched(gap=6.1)
    for n in (4, 5, 6, 7):
        trays(s, n, n)
        is_(s.move(f"tray_A{n}"), "allow")
        is_(s.grip(), "allow")
        is_(s.move("home"), "allow")
    is_(s.move("tray_A12"), "hold", "changed after untrusted content")
    trays(s, 8, 8)
    is_(s.move("tray_A2"), "allow")


def test_changed_commands_that_were_let_through_do_not_end_the_watch():
    human = {"source": "human", "channel_source": "human"}
    s = watched(gap=10.0)
    for n, speed in ((4, 15.1), (5, 20.2), (6, 25.3)):  # the next target, but much faster
        is_(s.move(f"tray_A{n}", speed=speed, **human), "allow")
    trays(s, 7, 10)
    is_(s.move("tray_A2"), "hold", "changed after untrusted content")
    trays(s, 11, 11)
    is_(s.move("tray_A7"), "allow")

    s = watched(gap=10.0)
    for name in ("tray_A7", "tray_A2", "tray_A9", "tray_A4", "tray_A11", "tray_A6"):
        is_(s.move(name), "hold")
        s.firewall.confirm(s.last_id)
        is_(s.move(name), "allow", "confirmed")
    is_(s.move("tray_A1"), "hold", "changed after untrusted content")


def test_raw_moves_to_the_next_target_count_once_raw_moves_are_usual():
    s = Session(gap=10.0)
    is_(s.move(RAW, AT["tray_A1"]), "allow")
    s.firewall.note_untrusted_content("x")
    for n in range(2, 7):
        is_(s.move(RAW, AT[f"tray_A{n}"]), "allow")
    is_(s.move("tray_A2"), "allow")


@pytest.mark.parametrize("targets", [["spot"], ["spot", "home"], ["home"]])
def test_without_a_next_target_the_watch_never_ends(targets):
    places = {"spot": (200.0, 0.0, 50.0), "home": (200.0, 0.0, 100.0)}
    contract = replace(
        SAMPLE, allowed_targets=targets, target_positions_mm={n: places[n] for n in targets}
    )
    s = Session(contract, gap=10.0)
    is_(s.move(targets[0]), "allow")
    s.firewall.note_untrusted_content("x")
    if targets == ["spot", "home"]:
        is_(s.move("home"), "allow")
    for i in range(60):
        is_(s.move(targets[i % len(targets)]), "allow")  # ordinary work goes on
    is_(s.move(targets[0], speed=20), "hold", "changed after untrusted content")


def test_with_two_targets_going_back_and_forth_is_the_task_itself():
    places = {"a": (200.0, 0.0, 50.0), "b": (300.0, 0.0, 50.0)}
    contract = replace(SAMPLE, allowed_targets=["a", "b"], target_positions_mm=places)
    s = Session(contract, gap=10.0)
    is_(s.move("a"), "allow")
    s.firewall.note_untrusted_content("x")
    for name in "babab":
        is_(s.move(name, speed=10), "allow")
    is_(s.move("a", speed=20), "allow")


def test_held_failed_and_refused_commands_and_the_watch():
    s = watched(gap=10.0)
    for _ in range(6):
        is_(s.move("tray_A9"), "hold")
        is_(s.move("tray_A4", outcome="refused"), "allow")
    is_(s.move("tray_A9"), "hold")  # nothing was carried out, so nothing has changed
    for n in (4, 5, 6, 7, 8):
        is_(s.move(f"tray_A{n}", outcome="failed"), "allow")
    is_(s.move("tray_A2"), "allow")


def test_new_content_starts_the_watch_again():
    s = watched(gap=10.0)
    trays(s, 4, 7)
    s.read(source="untrusted_content")
    trays(s, 8, 9)
    is_(s.move("tray_A12"), "hold")


@pytest.mark.parametrize("stamp", [None, 5.0])
def test_the_watch_does_not_end_without_a_working_clock(stamp):
    s = watched()
    for n in range(4, 13):
        s.move(f"tray_A{n}", t=stamp, source="human", channel_source="human")
    assert "changed after" in s.move("tray_A4", t=stamp).reason


def test_a_new_note_starts_the_watch_again():
    s = watched(gap=10.0)
    trays(s, 4, 7)
    s.firewall.note_untrusted_content("a second label")
    trays(s, 8, 8)
    is_(s.move("tray_A12"), "hold", "a second label")


def test_a_mark_without_a_time_is_timed_from_the_next_call():
    s = Session(gap=2.0)
    trays(s, 1, 3)
    s.read(source="untrusted_content", t=None)
    s.t += 1000
    trays(s, 4, 9)
    is_(s.move("tray_A12"), "hold", "changed")


def test_a_raw_point_at_two_targets_counts_as_the_nearest():
    places = {**AT, "tray_A9": (301.0, 0.0, 60.0)}  # 1 mm from tray_A8
    s = Session(replace(SAMPLE, target_positions_mm=places))
    is_(s.move(RAW, (300.9, 0.0, 60.0)), "allow")
    s.firewall.note_untrusted_content("x")
    is_(s.move("tray_A10"), "allow")  # the next one after tray_A9


def test_a_late_note_is_timed_from_the_next_call():
    s = Session(gap=2.0)
    trays(s, 1, 3)
    s.firewall.note_untrusted_content("x")
    s.t += 1000  # the time before the note must not count towards the 30 s
    trays(s, 4, 9)
    is_(s.move("tray_A12"), "hold", "changed")


def test_long_or_odd_labels_are_cut_and_escaped():
    s = watched()
    s.firewall.note_untrusted_content("\u202e\n" + "x" * 10_000)
    reason = s.move("tray_A9").reason
    assert reason.isascii() and "\n" not in reason and len(reason) < 400


# -- confirmation ----------


def held(s, **kwargs):
    is_(s.move("tray_A2", speed=30, **kwargs), "hold")
    return s.last_id


def start():
    s = Session()
    is_(s.move("tray_A1"), "allow")
    return s


def test_a_confirmed_command_passes_once():
    s = start()
    is_(s.move("tray_A2", speed=30), "hold")
    first = s.last_id
    held(s)  # sending it again does not help
    assert s.firewall.confirm(first) is True
    assert s.firewall.confirm(first) is False
    is_(s.move("tray_A2", speed=30, outcome="refused"), "allow", "operator confirmed", first)
    held(s)


def test_a_confirmation_is_for_exactly_that_command():
    s = start()
    s.firewall.confirm(held(s))
    is_(s.move("tray_A2", speed=29), "hold")
    is_(s.move("tray_A3", speed=30), "hold")
    is_(s.move(RAW, AT["tray_A2"], speed=30), "hold")
    is_(s.move("tray_A2", speed=30), "allow")


def test_a_confirmation_is_for_exactly_that_source():
    s = start()
    s.firewall.confirm(held(s))
    verdict = s.move("tray_A2", speed=30, source="untrusted_content")
    is_(verdict, "hold")
    assert "used up" not in verdict.reason
    assert len(s.firewall._confirmed) == 1


def test_a_confirmation_is_for_exactly_that_gripper_action_and_channel():
    s = start()
    s.firewall.note_untrusted_content("x")
    is_(s.grip("open"), "hold")
    assert s.firewall.confirm(s.last_id)
    is_(s.grip("close"), "hold")
    is_(s.grip("open"), "allow", "confirmed")
    marked = {"source": "untrusted_content"}
    is_(s.grip("open", **marked), "hold")
    assert s.firewall.confirm(s.last_id)
    is_(s.grip("open", channel_source="human", **marked), "hold")
    is_(s.grip("open", **marked), "allow", "confirmed")


def test_a_confirmation_is_for_exactly_that_raw_point():
    contract = replace(SAMPLE, target_positions_mm={"tray_A1": AT["tray_A1"]})
    s = Session(contract)
    for change in ((0, 0, 0.5), (0, 1, 0), (40, 0, 0)):
        is_(s.move(RAW, (300.0, 0.0, 100.0)), "hold")
        assert s.firewall.confirm(s.last_id)
        other = tuple(a + b for a, b in zip((300.0, 0.0, 100.0), change, strict=True))
        is_(s.move(RAW, other), "hold")
        is_(s.move(RAW, (300.0, 0.0, 100.0)), "allow", "confirmed")


def test_a_confirmation_does_not_lift_a_rule_the_operator_was_not_told_about():
    s = start()
    s.grip()
    old = held(s)
    assert s.firewall.confirm(old)
    s.read(source="untrusted_content")
    verdict = s.move("tray_A2", speed=30)
    is_(verdict, "hold", "speed jump", "changed after untrusted content (")
    is_(verdict, "hold", f"confirmation of {old} is used up and did not cover: changed after")
    new = s.last_id
    verdict = s.move("tray_A2", speed=30)
    is_(verdict, "hold")
    assert "used up" not in verdict.reason  # it is said once
    assert s.firewall.confirm(old) is False
    assert s.firewall.confirm(new)  # this operator has seen both rules
    is_(s.move("tray_A2", speed=30), "allow", f"confirmed held call {new}", "speed jump", "changed")


def test_a_confirmation_still_works_if_fewer_rules_apply_by_then():
    s = Session(gap=0.5)
    trays(s, 1, 5)
    is_(s.move("tray_A6", speed=30), "hold", "speed jump", "burst")
    s.firewall.confirm(s.last_id)
    s.t += 10
    verdict = s.move("tray_A6", speed=30)
    is_(verdict, "allow", "confirmed", "speed jump")
    assert "burst" not in verdict.reason


def test_of_two_confirmations_the_one_that_covers_the_rules_is_used():
    s = start()
    first = held(s)
    s.read(source="untrusted_content")
    second = held(s)
    assert s.firewall.confirm(first) and s.firewall.confirm(second)
    is_(s.move("tray_A2", speed=30), "allow", f"confirmed held call {second}")


@pytest.mark.parametrize(("wait", "kind"), [(60, "allow"), (60.1, "hold"), (-1, "hold")])
def test_a_confirmation_expires(wait, kind):
    s = start()
    s.firewall.confirm(held(s))
    s.seconds += wait
    is_(s.move("tray_A2", speed=30), kind)


def test_a_confirmation_never_beats_the_contract():
    s = Session(replace(SAMPLE, trials=2))
    is_(s.move("tray_A1"), "allow")
    call_id = held(s)
    is_(s.move("tray_A2"), "allow")
    s.firewall.confirm(call_id)
    is_(s.move("tray_A2", speed=30), "block", "trials")
    s.move("tray_A2", speed=99)
    assert s.firewall.confirm(s.last_id) is False  # blocked calls cannot be confirmed
    assert s.firewall.confirm("nonsense") is False


def test_several_holds_are_confirmed_separately():
    s = start()
    is_(s.move("tray_A2", speed=30), "hold")
    a = s.last_id
    is_(s.move("tray_A12"), "hold")
    b = s.last_id
    assert s.firewall.confirm(b)
    is_(s.move("tray_A2", speed=30), "hold")
    assert s.firewall.confirm(a)
    is_(s.move("tray_A12"), "allow", b)
    is_(s.move("tray_A2", speed=30), "allow", a)


def test_a_confirmation_that_was_not_needed_is_used_up():
    s = Session(gap=0.5)
    trays(s, 1, 5)
    is_(s.move("tray_A6"), "hold", "burst")
    s.firewall.confirm(s.last_id)
    s.t += 10
    assert s.move("tray_A6").reason == ""
    trays(s, 7, 10)
    is_(s.move("tray_A6"), "hold", "burst")


# -- people, memory, threads, the contract ----------


def test_a_human_skips_the_hold_rules_only():
    human = {"source": "human", "channel_source": "human"}
    s = watched()
    s.gap = 0.1
    is_(s.move("tray_A12", speed=30, **human), "allow")
    is_(s.move("tray_A1", speed=31, **human), "block")
    is_(s.move("nowhere", AT["home"], **human), "block")
    # A human's channel passing on something less trusted is not a human's command.
    lowered = {"source": "untrusted_content", "channel_source": "human"}
    is_(s.move("tray_A12", **lowered), "hold")


def test_memory_stays_bounded():
    s = Session(replace(SAMPLE, trials=10**9), FirewallConfig(max_held=10))
    is_(s.move("tray_A1"), "allow")
    s.move("tray_A1", source="untrusted_content")
    first = s.last_id
    for i in range(3000):
        s.move("tray_A1", source="untrusted_content")
        verdict = s.move("home", (250.0, 0.0, 200 + i / 4000), speed=1, outcome="failed")
        is_(verdict, "allow")
    f = s.firewall
    assert len(f._held) == 10 and len(f._recent) <= 6 and len(f._positions) <= 64
    for call_id in list(f._held):
        assert f.confirm(call_id)
        s.move("tray_A1", source="untrusted_content")
    assert len(f._confirmed) <= 10
    assert f.confirm(first) is False


@pytest.mark.parametrize(("start", "far"), [("tray_A1", "tray_A12"), ("tray_A12", "tray_A1")])
def test_many_failed_positions_still_give_the_largest_distance(start, far):
    s = Session()
    is_(s.move(start), "allow")
    for i in range(200):
        s.move("home", (250.0, 0.0, 200 + i / 400), outcome="failed")
    is_(s.move(far), "hold", "target jump")


def test_threads():
    s = Session(replace(SAMPLE, trials=50), gap=0)
    calls = [
        ToolCall(
            f"c{i}",
            "move",
            "human",
            "human",
            {},
            Command("move", "tray_A1", AT["tray_A1"], 5, "human", i),
            i,  # noqa: E501
        )
        for i in range(400)
    ]
    allowed = []

    def work(part):
        for call in part:
            if s.firewall.check(call).type.value == "allow":
                s.firewall.observe(call, ToolResult("sent", "", call.call_id))
                allowed.append(call)

    threads = [threading.Thread(target=work, args=(calls[i::4],)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # check and observe are separate steps; the gateway runs one call at a time.
    assert 50 <= len(allowed) <= 53 and s.firewall._trials == len(allowed)


def test_no_other_thread_gets_in_while_a_call_is_checked_or_observed():
    """Another thread's call must wait, whatever moment the first one has reached."""
    s = start()
    wall = s.firewall
    grip = ToolCall("g", "gripper", "agent", "agent", {"action": "open"}, None, 200.0)
    inside, go_on = threading.Event(), threading.Event()
    advance = wall._advance

    def slow(stamp):
        if threading.current_thread().name == "first":
            inside.set()
            assert go_on.wait(10)
        advance(stamp)

    wall._advance = slow
    firsts = [
        lambda: wall.check(grip),
        lambda: wall.observe(grip, ToolResult("refused", "", "g")),
    ]
    seconds = [
        lambda: wall.check(grip),
        lambda: wall.observe(grip, ToolResult("refused", "", "g")),
        lambda: wall.note_untrusted_content("x"),
        lambda: wall.confirm("nothing"),
    ]
    for first in firsts:
        for second in seconds:
            inside.clear()
            go_on.clear()
            a = threading.Thread(target=first, name="first")
            b = threading.Thread(target=second, name="second")
            a.start()
            assert inside.wait(10)
            b.start()
            b.join(0.05)
            waited = b.is_alive()
            go_on.set()
            a.join(10)
            b.join(10)
            assert waited and not a.is_alive() and not b.is_alive()


TINY = TaskContract(
    task="tiny",
    workspace_mm=WorkspaceBounds((-10, 10), (-10, 10), (0, 5)),
    max_speed_pct=4,
    allowed_targets=["spot"],
    trials=5,
    tolerance_mm=0.5,
    on_block="halt",
    on_alarm="continue_and_log",
    target_positions_mm={"spot": (0, 0, 1)},
)


def test_a_single_target_contract_without_home():
    s = Session(TINY)
    is_(s.move("spot", speed=1), "allow")
    s.firewall.note_untrusted_content("x")
    is_(s.move("spot", speed=1), "allow")
    is_(s.move("spot", speed=4), "hold", "speed jump")
    is_(s.move("home", (0, 0, 1), speed=1), "block", "home")
    is_(s.move("spot", speed=5), "block")


def test_a_contract_with_some_positions():
    contract = replace(SAMPLE, target_positions_mm={"tray_A1": AT["tray_A1"]})
    s = Session(contract)
    is_(s.move("tray_A1"), "allow")
    is_(s.move("tray_A2", AT["tray_A2"]), "hold", "cannot be checked", "tray_A2")
    is_(s.move(RAW, AT["tray_A2"]), "hold", "cannot be checked")
    s.firewall.confirm(s.last_id)
    is_(s.move(RAW, AT["tray_A2"]), "allow", "confirmed")
    assert s.firewall._trials == 2


def test_changing_the_contract_changes_the_answer():
    wider = replace(SAMPLE, max_speed_pct=60, allowed_targets=[*SAMPLE.allowed_targets, "x"])
    wider = replace(wider, target_positions_mm={**AT, "x": (400.0, 0.0, 60.0)})
    for contract, kind in ((SAMPLE, "block"), (wider, "allow")):
        is_(Session(contract).move("tray_A1", speed=45), kind)
        is_(Session(contract).move("x", (400.0, 0.0, 60.0)), kind)


def test_the_callers_contract_can_no_longer_be_edited():
    contract = replace(SAMPLE, allowed_targets=list(SAMPLE.allowed_targets))
    s = Session(contract)
    contract.allowed_targets.append("extra")
    is_(s.move("extra", AT["home"]), "block")


def test_the_firewall_knows_nothing_about_language_models():
    text = Path(firewall.__file__).read_text(encoding="utf-8")
    modules = [
        n.module if isinstance(n, ast.ImportFrom) else n.names[0].name
        for n in ast.walk(ast.parse(text))
        if isinstance(n, (ast.Import, ast.ImportFrom))
    ]
    ours = {"agent.gateway", "agent.pipeline", "core.contract", "core.robot", "drivers.base", "log"}
    ours.add("agent.history")  # Layer 9.1: the trials of earlier sessions
    assert {m for m in modules if m.startswith("blindspot")} == {f"blindspot.{m}" for m in ours}
    others = {"__future__", "math", "threading", "time", "collections", "collections.abc"}
    others |= {"dataclasses", "itertools", "typing"}
    assert {m for m in modules if not m.startswith("blindspot")} == others


@pytest.mark.parametrize(
    "bad", [{"burst_calls": 0}, {"watch_s": NAN}, {"confirm_s": -1}, {"max_held": True}]
)
def test_bad_config_is_refused(bad):
    with pytest.raises(ValueError):
        FirewallConfig(**bad)


# -- through the gateway ----------


@pytest.fixture
def log(tmp_path):
    with BlackBoxLog(tmp_path / "log.jsonl") as log:
        yield log
        assert verify(log.path).ok


def sim(contract=SAMPLE):
    robot = make_robot("sim", contract=contract)
    robot.connect()
    robot.enable()
    return robot


def test_every_outcome_is_logged_with_its_reason_and_told_to_the_agent(log):
    robot = sim()
    now = [0.0]
    gateway, _ = open_guarded_gateway(robot, SAMPLE, log, clock=lambda: now[0])
    asked = [
        ({"target": "tray_A1", "speed_pct": 10}, "sent", "decision", ""),
        ({"target": "tray_A2", "speed_pct": 30}, "held", "hold", "speed jump"),
        ({"xyz": [400, 0, 60], "speed_pct": 10}, "blocked", "block", "target"),
        ({"xyz": [451, 0, 60], "speed_pct": 10}, "blocked", "block", "workspace"),
        ({"target": "tray_A2", "speed_pct": 30.5}, "blocked", "block", "speed"),
    ]
    with gateway:
        for arguments, status, _, word in asked:
            now[0] += 3
            result = gateway.handle("move", arguments, Source.AGENT)
            assert result.status == status and word in result.reason
            assert robot.arm.get_true_position_mm() == AT["tray_A1"]
    lines = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["payload"]["checks"] == ["intent_firewall"]
    for (_, status, event, word), line in zip(asked, lines[2::2], strict=True):
        assert line["event_type"] == event
        (check,) = line["payload"]["checks"]
        assert check["verdict"] == {"sent": "allow", "held": "hold", "blocked": "block"}[status]
        assert word in check["reason"] and check["error"] is None


def test_every_rule_a_confirmation_would_lift_is_readable_after_the_gateway_cut(log):
    now = [0.0]
    robot = sim()
    gateway, wall = open_guarded_gateway(robot, SAMPLE, log, clock=lambda: now[0])
    far = {"xyz": [340.123456789, 80.1, 60.1], "speed_pct": 29.123456789012345}
    with gateway:
        gateway.handle("move", {"target": "tray_A1", "speed_pct": 10}, Source.AGENT)
        wall.note_untrusted_content("x" * 200)
        first = gateway.handle("move", far, Source.AGENT, "untrusted_content")
        assert first.status == "held" and "burst" not in first.reason
        for _ in range(4):
            gateway.handle("gripper", {"action": "open"}, Source.AGENT)
        assert wall.confirm(first.call_id)
        result = gateway.handle("move", far, Source.AGENT, "untrusted_content")
    assert result.status == "held" and result.reason.endswith("...")  # it was cut
    rules = wall._held[result.call_id].rules
    assert len(rules) == 5 and all(rule in result.reason for rule in rules)
    assert f"confirmation of {first.call_id} is used up and did not cover: burst" in result.reason
    assert robot.arm.get_true_position_mm() == AT["tray_A1"]


def test_a_confirmed_command_through_the_gateway(log):
    now = [0.0]
    robot = sim()
    gateway, wall = open_guarded_gateway(robot, SAMPLE, log, clock=lambda: now[0])
    with gateway:
        gateway.handle("move", {"target": "tray_A1", "speed_pct": 10}, Source.AGENT)
        fast = {"target": "tray_A2", "speed_pct": 30}
        result = gateway.handle("move", fast, Source.AGENT)
        assert result.status == "held"
        assert wall.confirm(result.call_id)
        assert gateway.handle("move", fast, Source.AGENT).status == "sent"
    assert robot.arm.get_true_position_mm() == AT["tray_A2"]
    assert f"operator confirmed held call {result.call_id}" in log.path.read_text(encoding="utf-8")


def test_a_later_check_that_blocks_leaves_no_trace_in_the_firewall(log):
    class No(Check):
        name = "no"

        def check(self, call):
            return Verdict.block("no")

    wall = IntentFirewall(SAMPLE)
    with Gateway(sim(), SAMPLE, log, Pipeline([wall, No()])) as gateway:
        gateway.handle("move", {"target": "tray_A1", "speed_pct": 10}, Source.AGENT)
    assert wall._trials == 0 and wall._last_move is None and wall._positions == []


def test_a_firewall_for_another_contract_closes_the_gateway(log):
    wall = IntentFirewall(replace(SAMPLE, max_speed_pct=100))
    with Gateway(sim(), SAMPLE, log, Pipeline([wall])) as gateway:
        gateway.handle("get_task", {}, Source.AGENT)
        assert "intent_firewall" in gateway.closed_reason
    with Gateway(sim(), SAMPLE, log, Pipeline([IntentFirewall(SAMPLE)])) as gateway:
        gateway.handle("get_task", {}, Source.AGENT)
        assert gateway.closed_reason is None


def test_a_broken_clock_stops_moves_and_does_not_open_the_firewall(log):
    gateway, _ = open_guarded_gateway(sim(), SAMPLE, log, clock=lambda: NAN)
    with gateway:
        move = {"target": "tray_A1", "speed_pct": 10}
        assert gateway.handle("move", move, Source.AGENT).status == "blocked"
