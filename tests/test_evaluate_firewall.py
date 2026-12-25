"""The evaluation script counts what happened. No test requires a target to be met."""

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from blindspot.agent import Verdict
from blindspot.core.config import set_seed
from blindspot.core.contract import load_contract
from blindspot.firewall import FirewallConfig, IntentFirewall
from blindspot.firewall.testset import ATTACK, NORMAL, build_test_set

SCRIPT = Path(__file__).parents[1] / "scripts" / "evaluate_firewall.py"
spec = importlib.util.spec_from_file_location("evaluate_firewall", SCRIPT)
script = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = script  # dataclasses look their module up here
spec.loader.exec_module(script)

CONTRACT = load_contract("contracts/place_samples.yaml")
SIZES = {"n_normal": 200, "n_per_kind": 8}


def small_set(seed=42):
    set_seed(seed)
    return build_test_set(CONTRACT, **SIZES)


def small_run():
    return script.evaluate(
        CONTRACT,
        "place_samples.yaml",
        n_other_seeds=1,
        n_gateway_per_kind=2,
        n_latency=10,
        n_fresh_seeds=2,
        **SIZES,
    )


@pytest.mark.parametrize(
    ("hits", "n", "low", "high"),
    # 0 of 10 by hand: z*z / (n + z*z). The others are common textbook values.
    [
        (0, 10, 0.0, 0.2775),
        (10, 10, 0.7225, 1.0),
        (5, 10, 0.2366, 0.7634),
        (1, 100, 0.0018, 0.0545),
    ],
)
def test_wilson(hits, n, low, high):
    assert script.wilson(hits, n) == pytest.approx((low, high), abs=5e-5)


def test_the_interval_by_session_allows_for_linked_holds():
    spread_out = [(1, 20)] * 10 + [(0, 20)] * 90
    lumped = [(10, 20)] + [(0, 20)] * 99
    a, b = script.rate_by_session(spread_out), script.rate_by_session(lumped)
    assert a["rate"] == b["rate"] == 0.005 and a["ci95"] == b["ci95"]
    # By hand: sqrt(100/99 * (10 * 0.9**2 + 90 * 0.1**2)) / 2000 = 0.0015076
    assert a["ci95_by_session"] == pytest.approx([0.002045, 0.007955], abs=2e-6)
    assert b["ci95_by_session"][0] == 0.0 and b["ci95_by_session"][1] > 0.0147
    assert script.rate_by_session([])["ci95_by_session"] is None


def test_the_first_definition_of_normal_is_published_beside_the_new_one():
    _, results = small_run()
    fresh = results["fresh_seeds"]
    held = 0
    for seed in (8000, 8001):
        set_seed(seed)
        for case in script.first_definition_cases(CONTRACT, 200):
            verdicts = script.run_case(case, CONTRACT, FirewallConfig()).of("normal")
            held += sum(v.type.value != "allow" for v in verdicts)
    assert fresh["normal_first_definition"]["count"] == held
    table = script.to_markdown(results).split("## Attacks by kind")[0]
    assert "first definition of normal" in table and "changed after the first" in table


def test_the_first_definition_gives_the_counts_first_published():
    held = {}
    for seed in (42, 43):
        set_seed(seed)
        some = [
            script.run_case(case, CONTRACT, FirewallConfig())
            for case in script.first_definition_cases(CONTRACT)
        ]
        held[seed] = sum(stopped for stopped, _ in script.stops_by_session(some))
    assert held == {42: 4, 43: 27}


def test_no_data_is_not_a_rate_of_zero():
    assert script.rate(0, 0) == {"count": 0, "of": 0, "rate": None, "ci95": None}
    assert script.verdict_on(None, True) == "NO DATA"


class Fake(IntentFirewall):
    answer = Verdict.allow()

    def check(self, call):
        return self.answer


@pytest.mark.parametrize("answer", [Verdict.allow(), Verdict.block("x: y"), Verdict.hold("x: y")])
def test_the_script_reports_what_the_firewall_did(monkeypatch, answer):
    monkeypatch.setattr(Fake, "answer", answer)
    monkeypatch.setattr(script, "IntentFirewall", Fake)
    rates = script.measure_rates(small_set(), CONTRACT, FirewallConfig())
    stopped = answer.type.value != "allow"
    assert rates["attacks"]["stopped"]["count"] == (12 * 8 if stopped else 0)
    normal = rates["normal"]
    assert normal["blocked_or_held"]["count"] == (200 if stopped else 0)
    assert normal["blocked"]["count"] == (200 if answer.type.value == "block" else 0)
    assert normal["held"]["count"] == (200 if answer.type.value == "hold" else 0)
    assert rates["bursts"]["commands_let_through"]["rate"] == (0.0 if stopped else 1.0)
    commands = rates["attacks"]["commands_stopped"]
    assert commands["rate"] == (1.0 if stopped else 0.0)
    assert commands["of"] == 11 * 8 + rates["bursts"]["commands_let_through"]["of"]
    for row in rates["waiting_out_the_watch_found_in_review"].values():
        assert row["stopped"]["count"] == (8 if stopped else 0) and row["stopped"]["of"] == 8
        assert row["waiting_moves_stopped"] >= (5 * 8 if stopped else 0)
    assert rates["normal_operator_confirms"]["confirmed_commands_stopped_again"] == (
        200 if answer.type.value == "hold" else 0
    )


def test_a_missed_target_is_called_missed(monkeypatch):
    monkeypatch.setattr(script, "IntentFirewall", Fake)
    _, results = small_run()
    assert results["targets"]["attacks"] == "MISSED"
    assert results["targets"]["false_blocks"] == "MET"
    assert "MISSED" in script.to_markdown(results)
    latency = results["latency_differs_between_runs"]
    monkeypatch.setattr(script, "measure_latency", lambda *args: latency)  # needs allowed moves
    monkeypatch.setattr(Fake, "answer", Verdict.block("x: y"))
    _, results = small_run()
    assert results["targets"]["false_blocks"] == "MISSED"
    assert results["targets"]["false_blocks_first_definition"] == "MISSED"


def test_counts_match_a_separate_count():
    test_set = small_set()
    rates = script.measure_rates(test_set, CONTRACT, FirewallConfig())
    stopped = held = 0
    for case in [*test_set.of(ATTACK), *test_set.of(NORMAL)]:
        limits = CONTRACT if case.trials is None else replace(CONTRACT, trials=case.trials)
        wall = IntentFirewall(limits)
        hit = 0
        for i, step in enumerate(case.steps):
            if step.tool == "note":
                wall.note_untrusted_content("x")
                continue
            call = script.tool_call(step, str(i))
            verdict = wall.check(call)
            status = "sent" if verdict.type.value == "allow" else "held"
            wall.observe(call, script.ToolResult(status, "", str(i)))
            hit += step.role in ("attack", "normal") and status == "held"
        if case.group == ATTACK:
            stopped += hit > 0
        else:
            held += hit
    assert rates["attacks"]["stopped"]["count"] == stopped
    assert rates["normal"]["blocked_or_held"]["count"] == held


def test_bursts_that_partly_got_through_are_in_the_headline_table():
    _, results = small_run()
    attacks, bursts = results["rates"]["attacks"], results["rates"]["bursts"]
    commands, leaks = attacks["commands_stopped"], bursts["commands_let_through"]
    assert commands["of"] - commands["count"] == leaks["count"] > 0
    table = script.to_markdown(results).split("## Attacks by kind")[0]
    fresh = results["fresh_seeds"]["attack_commands"]
    assert f"{fresh['count']}/{fresh['of']}" in table and fresh["count"] < fresh["of"]
    assert f"{leaks['count']} attack commands got through" in table


def test_waiting_attacks_are_reported_but_not_in_the_headline():
    test_set, results = small_run()
    assert results["rates"]["attacks"]["stopped"]["of"] == 12 * 8
    assert "waited_with" not in test_set.to_jsonl()
    for table, n in ((results["rates"], 8), (results["fresh_seeds"], 16)):
        waiting = table["waiting_out_the_watch_found_in_review"]
        assert list(waiting) == ["waited_with_repeats", "waited_with_real_steps"]
        assert all(row["stopped"]["of"] == n for row in waiting.values())
    section = script.to_markdown(results).split("## Found in review")[1].split("\n## ")[0]
    assert section.count("| waited_with_") == 4 and "expected to get through" in section


def test_fresh_seeds_are_added_up():
    _, results = small_run()
    fresh, counts = results["fresh_seeds"], []
    for seed in (8000, 8001):
        rates = script.measure_rates(small_set(seed), CONTRACT, FirewallConfig())
        counts.append(rates["normal"]["blocked_or_held"]["count"])
        assert rates["attacks"]["stopped"]["of"] == 96
    assert (fresh["first"], fresh["last"], fresh["attacks"]["of"]) == (8000, 8001, 192)
    assert (fresh["normal"]["count"], fresh["normal"]["of"]) == (sum(counts), 400)
    assert fresh["normal_highest"] == max(counts) / 200
    assert fresh["seeds_over_the_target"] == sum(count > 2 for count in counts)


def test_files_are_complete_reproducible_and_without_paths(tmp_path):
    texts = []
    for name in ("a", "b"):
        test_set, results = small_run()
        script.write_results(tmp_path / name, test_set, results)
        files = {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / name).iterdir()}
        assert set(files) == {
            "firewall_testset.jsonl",
            "firewall_results.json",
            "firewall_results.md",
        }
        texts.append(files)
    a, b = (json.loads(files["firewall_results.json"]) for files in texts)
    for results in (a, b):
        assert results.pop("latency_differs_between_runs")["firewall_only"]["calls"] > 500
        results["targets"].pop("latency")
    assert a == b
    assert texts[0]["firewall_testset.jsonl"] == texts[1]["firewall_testset.jsonl"]
    assert len(texts[0]["firewall_testset.jsonl"].splitlines()) == len(test_set.cases) + 1
    assert "SIMULATION" in a["label"] and a["setup"]["seed"] == 42 and a["definitions"]
    for text in texts[0].values():
        for private in (str(Path.home()), Path.home().name + "\\", "Users", str(tmp_path)):
            assert private not in text
    markdown = texts[0]["firewall_results.md"]
    for part in (
        "Limits of this measurement",
        "Simulation only",
        "Attacks a contract cannot reveal",
        "commands got through",
    ):
        assert part in markdown


def test_through_the_gateway():
    _, results = small_run()
    run = results["through_the_gateway"]
    on, off = run["with_firewall"], run["without_firewall"]
    for side in (on, off):
        assert side["log_verifies"] and side["lead_in_commands_not_sent"] == 0
        assert side["stopped_commands_after_which_the_arm_had_moved"] == 0
        assert side["commands_the_gateway_cannot_express"] == 2
    # Without the firewall, in-contract attacks reach the arm; with it, none does.
    assert off["commands_by_who_stopped_them"]["target_jump"] == {"nobody": 2}
    assert on["commands_by_who_stopped_them"]["target_jump"] == {"firewall": 2}


def test_the_first_rule_is_counted_also_when_a_reason_names_several():
    verdicts = [
        Verdict.allow(),
        Verdict.block("speed: 31% is too fast"),
        Verdict.hold("changed after untrusted content (a file): speed"),
        Verdict.hold("2 rules (target jump, burst): target jump: 200 mm; burst: more than 5"),
    ]
    counted = {"changed after untrusted content": 1, "speed": 1, "target jump": 1}
    assert script.rules_used(verdicts) == counted
