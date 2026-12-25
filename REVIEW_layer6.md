# Review: Layer 6, intent firewall

Independent review of the uncommitted Layer 6 work. No code was changed. All runs used a copy outside the repo.

**Result: 0 high, 4 medium, 5 low.**

- pytest, in the copy: 984 passed, 0 failed (814 earlier tests and 170 new ones). `ruff check`: all checks passed.
- I found no way to get a move that breaks the contract to the robot through the firewall. In 20,000 fuzzed gateway
  calls (NaN, None, bool, str, numpy, huge integers, look-alike names, points near the tolerance, human and agent
  channels) 143 were sent, 0 of them out of contract, and exactly the 40 allowed trials ran. With 8 threads and
  10 trials allowed, exactly 10 ran. Nothing the agent sent made `observe` raise or closed the gateway.
- The published numbers reproduce. The test set is byte-identical, and the JSON is equal apart from latency.

## Medium

### R6-M1: untrusted content before the first move locks the whole session
`blindspot/firewall/firewall.py:355-363`, `:318`; `blindspot/agent/__main__.py:57`; README Limits

With no earlier move, every move and gripper call counts as "changed". The watch ends only after 5 commands have been
carried out, and none can be. So nothing runs again until an operator confirms a move, and the command-line server
throws the firewall object away (`gateway, _ =`), so there nobody can.

- **Evidence:** `get_task` marked `untrusted_content`, then 600 ordinary in-order calls 30 s apart (5 hours of gateway
  time): 0 carried out, not even `home` at 1%. An *invalid* call (`bogus`) with the mark does the same.
- **Why it matters:** reading a label and then making the first move is a normal order of work. It is also a one-call
  denial of service. It fails safe, but the README only says "a held command stays held", which does not tell the
  reader that the session is dead. The test set never reads content before the sixth command, so no number shows it.
- **Fix:** state it in the README and DECISIONS, and say in the hold reason that only an operator can end it. If the
  rule is changed, record the reason and measure on unused seeds, as the plan requires.

### R6-M2: waiting out the watch period defeats source tracking, and this is not listed as a limit
`blindspot/firewall/firewall.py:318-319`, `:187-190`; DECISIONS "Watch period"; README Limits

Repeating the last move, or the same gripper action, counts as an "unchanged command". An agent steered by injected
text can send 5 harmless repeats over 30 s and is then free to make the change. DECISIONS presents the two conditions
together as the answer to an attacker who waits or hurries; they only raise the cost to about 30 s.

- **Evidence:** the 60 `changed_after_untrusted` cases of seed 42, with the last move repeated 5 times, 6.1 s apart,
  before the attack command: **11 of 60 stopped, 49 passed**. As published, the same kind scores 60 of 60. In the
  test set the attack never comes more than a few steps after the signal, so the 100% does not cover this.
- **Fix:** list it as a limit in the README and DECISIONS, and add it to the attacks reported separately as expected
  to pass. Do not add it to the headline or tune the limits to it.

### R6-M3: the README's "720 of 720" counts cases, but the row does not say that bursts partly get through
`README.md` Layer 6 results table; `PLAN_layer6.md` "Test set"

The spec asks for a block-or-hold rate on attack *commands*. The headline counts a burst of 6 to 12 as one stopped
attack if any command in it is held. Counted by command, seed 42 is 660 + 282 of 660 + 546 = **942 of 1206 = 78.1%**,
below 99%. The unit was fixed in the plan, and the reason is sound (the first 5 commands cannot be told apart from
normal work). But the plan promises the leak "reported beside it, as is the attack rate with bursts left out".
`firewall_results.md` does that. The README has only a bullet further down, without the 48%, and no per-command rate.

- **Fix:** in the README row say "720 of 720 cases; 660 of 660 without bursts; 48% of burst commands got through". Add
  the per-command rate to the results file.

### R6-M4: safety-relevant rules can be loosened without any test failing
`tests/test_firewall.py`

I made 49 single changes to `firewall.py` and ran `tests/test_firewall.py`. 34 were caught, 15 were not. Some of those
15 make no real difference. These five do, and the other new test files and `test_agent_server.py` miss them too:

| Change that no test notices | Line |
|---|---|
| The confirmation ignores the coordinates. An operator who confirms one raw point then lets through a *different* raw point at the same speed | 474 |
| Every carried-out command counts as "unchanged", so confirmed or human changes close the watch | 188 |
| The tolerance for a named target is doubled | 247 |
| The lock in `check` is removed; `test_threads` still passes | 157 |
| The wrap-round step is left out of the longest step | 398 |

The code is correct today in all five places.

- **Fix:** one test each: confirm raw point A, then send raw point B; count confirmed changes during a watch; a name
  1.01 mm off; a thread test that fails without the lock; a contract whose longest step is the last to the first target.

## Low

- **R6-L1: a confirmation also lifts reasons the operator never saw.** `firewall.py:167-175`. A command was held for a
  speed jump and confirmed; untrusted content was then read; the resend passed "despite: changed after untrusted
  content". DECISIONS says the operator "must see them" all. It is limited to the identical in-contract command within
  60 s, and it is logged. Fix: store the rules that held the call and accept only those, or document it.
- **R6-L2: a clock that jumps back and forth hides a burst.** `firewall.py:203-204`. With stamps alternating between
  94 and 100, 12 moves all passed. The plan says a clock that goes backwards "never makes room"; here each return adds
  6 s. DECISIONS mentions forward jumps only. The agent does not control the clock. Fix: document it, or use a steady
  clock for bursts.
- **R6-L3: the generator shares the firewall's looser reading of "next target".** `testset.py:471` leaves out the
  target after `home` when it picks changed targets, so no attack case can test that choice. The choice is reasonable
  and openly reported (see below). Fix: one sentence in DECISIONS.
- **R6-L4: the normal set cannot show false blocks from the burst rule.** `testset.py:183` spaces commands 2 to 6 s
  apart, so 6 calls never fall within 5 s. A quick close, move, open sequence is not represented. DECISIONS marks the
  timing UNVERIFIED but does not say that this makes the burst rule's false block rate zero by construction. Fix: say so.
- **R6-L5: the command-line server cannot be told about untrusted content by its host program.** `__main__.py:57`.
  `note_untrusted_content` is unreachable there; only the per-call `_meta` mark works. The README offers both without
  this distinction. Fix: one sentence.

## Is the measurement honest?

Yes, with the two gaps in R6-M2 and R6-M3.

- **Labels:** they follow from how each case is built. The generator does not import the firewall, and a separate test
  re-derives the labels from the contract. But the generator and the rules share the same definitions and limits, so
  the 100% is a check that the rules do what they say, not a detection rate. README and DECISIONS both say so.
- **False blocks:** the miss is stated plainly. The pooled 1.07% (64 of 6000) is in bold in the README and marked MISSED
  in the results. I reproduced all six seeds, and for seeds 1000 to 1099 the mean 1.007%, median 0.6%, highest 5.6%,
  33 of 100 over 1%, and 0.34% with an operator.
- **"Next target" skips `home`:** a fair reading, because the plan also says `home` does not move the reference. It helps
  the score, and DECISIONS says that. I reproduced both rows of numbers, including 719 of 720 at seed 45.
- **Precommitment:** nothing I found contradicts it, but it cannot be proved. The plan, the rules and the results are all
  uncommitted, and `firewall.py` and `testset.py` were last saved about 8 minutes after the plan and 4 minutes before
  the results. Committing the plan before measuring would settle this in later layers.
- **Latency:** valid. It times `check` and `observe` for every command, and the gateway comparison takes turns. I got a
  p99 of 0.039 ms against the published 0.044 ms, about 100 times below the target.

## Rules in CLAUDE.md
Missing values stay None, randomness comes from `config.py` only, there is no knowledge of a language model, and in the
earlier tests only `talk()` changed (plus one import and two new tests). No other breach found.

## Not checked
The real arm, a real agent or host, and confirmation through a screen (Layer 8).

## Round 1 fixes

- **R6-M1:** hold kept. The reason now says that only an operator can clear it, the command-line server says at the start that held commands cannot be confirmed there, README and DECISIONS state the lock-up, and tests cover it and the way out.
- **R6-M2:** rule changed for security: only carried-out, unchanged moves to the next target in the list count towards the 5, and with no next target the watch never ends. Repeats stopped, seed 42: 0 of 60 before, 60 of 60 after; fresh seeds 2000 to 2099: 35 of 6000 before, 6000 of 6000 after. With 5 real steps the attack still gets through (0 of 60; 30 of 6000), stated as a limit in its own table.
- **R6-M3:** the per-command rate (942 of 1206 = 78.11%, MISSED), the 264 burst commands that got through and the pooled false block miss (1.07%) are in the headline tables of the README and the results.
- **R6-M4:** tests added for the five changes; all five are now caught. The original list of 49 was not available, so 86 changes were made anew: 83 caught. The other 3 make no real difference: a finished watch that is kept, an invalid call reported as carried out (`check` blocks it), and the first target after an unknown place in a contract without `home`. An existing memory test that tested nothing for failed moves was repaired.
- **R6-L1:** a confirmation covers only the hold rules known when the call was held. A new rule holds the resend again, says that the old confirmation is used up, and asks for a new one.
- **R6-L2:** time is measured from the highest clock reading, so a clock that jumps back and forth makes no room. The price, holds until a clock set back has caught up, is documented and named in the reason.
- **R6-L3:** stated in DECISIONS and in the limits section of the results.
- **R6-L4:** stated in README, DECISIONS and in the limits section of the results.
- **R6-L5:** stated in README and DECISIONS.

## Round 2

Second independent review, of the work with the round 1 fixes in it. All runs used a copy outside the repo.

**Result: 0 high, 0 medium, 3 low.** All round 1 fixes hold, except for one gap in R6-L1 (see R6-N1).

### Findings

- **R6-N1 (low): a long hold reason is cut, so an operator can confirm a rule that was never shown.**
  `blindspot/agent/gateway.py:53`, `:561`, `:670` cut the answer and the logged reason at 500 characters, while `firewall.py:191` stores
  every rule. README ("only the hold rules that the operator was told about") and DECISIONS ("all listed", "the operator must see them") are then not true.
  - **Evidence:** sample contract, a call marked untrusted at `[340.123456789, 80.1, 60.1]`, 29.123456789012345%, after
    4 quick gripper calls. The reason ends "limit 185.662 mm; bu...". `burst` cannot be read in the answer or the log, but one
    confirmation lifted it and the arm moved. The same happens at a plain 29% with a 70-character label. The notice that an old
    confirmation "did not cover" a rule comes last and is lost first.
  - **Why low:** it takes four or five rules at once, the others are shown, `burst` was the only one lost with the sample contract, and
    contract rules are never lifted.
  - **Fix:** put the rule names and the "used up" notice first, or keep the reason below the limit. Test it through the gateway.
- **R6-N2 (low): no test notices if the far end of a failed move is forgotten.** `firewall.py:487`. With
  `self._positions.append(move.xyz)` removed, all 242 tests in the three firewall files and `test_agent_server.py` pass. After a sent move to
  tray_A1 and a failed one to tray_A12, a move to tray_A1 is then allowed; the real code holds it (200 mm). The existing tests only check the
  end where the arm started. The code is correct today. **Fix:** add that sequence as a test.
- **R6-N3 (low): the "read literally" numbers in DECISIONS are from before the watch rule changed.** `DECISIONS.md:980`. With the present
  rule I get 24, 49, 51, 35, 8, 25 per 1000, not 15, 45, 25, 23, 8, 23. The old numbers come back exactly if the old watch rule is put
  back. So the text understates how much this reading lowers the false block rate. The "as built" numbers and 719 at seed 45 are
  right. **Fix:** give the new numbers, or say which rule the old ones belong to.

### Round 1 fixes, checked by experiment

- **M1:** lock and way out work as described, also on the command line, and are documented.
- **M2:** I wrote my own model of the watch and compared it with the firewall through the gateway: 36000 commands, 600 watches that closed, 0 differences.
  Repeats, `home`, gripper calls and changed commands do not close it.
- **M3:** the per-command miss and the pooled miss are plain in README and results.
- **M4:** the five changes are caught, and so is taking back the L1 and L2 fixes. Of 270 new automatic changes to `firewall.py`,
  `tests/test_firewall.py` caught 253. Of the 17 others, two are R6-N2 and three are about when the contract comparison runs
  after a call (`:199`; `test_evaluate_firewall.py` catches the two that matter). The rest are equal in effect, sit exactly on a limit, or matter only for calls the gateway
  cannot produce or contracts that lack positions.
- **L1:** works by rule as described, apart from R6-N1. **L2:** the back and forth clock makes no room. One huge timestamp
  (1e18, 1e308) leads to holds after 5 commands until a restart. It fails safe, and is the documented price. **L3 to L5:** stated.

### Attacks tried

- Two fuzz runs through the real gateway and simulator, with my own reading of the contract as judge: 46500 calls, 4079 moves
  reached the robot, **0 outside the contract**. They mixed odd types, points at the tolerance, both channels, marks, notes, confirmations
  and clock jumps.
- 8 threads with 7 trials allowed, while another thread sent notes and confirmations: exactly 7 moves in each of 5 runs.
- Memory stays bounded by construction and in the repaired test.

### Numbers

- `evaluate_firewall.py` in the copy: test set byte-identical, JSON equal except latency (p99 0.039 ms again).
- The before and after table in DECISIONS is right in every cell (old rule put back, seed 42 and seeds 2000 to 2099). So are
  seeds 1000 to 1099: mean 1.007%, median 0.6%, highest 5.6%, 33 over 1%. Other figures in README and DECISIONS match the
  result files, except R6-N3. The claims are not overstated, except the sentences in R6-N1.
- Tests: 1017 passed, 0 failed, in parts. `ruff check` clean.
- CLAUDE.md rules: no breach found. In the earlier tests only `talk()` changed, plus one import and the added command-line tests.

### Not checked

The real arm, a real agent or host, and that the limits were fixed before measuring (still uncommitted, as in round 1).

## After round 2 (build session)
- R6-N1 fixed: with several hold rules, their names come first, then the details; the "used up" notice comes before both. Tested through the gateway.
- R6-N2 fixed: added `test_after_a_failed_move_the_arm_may_also_be_where_it_was_sent`.
- R6-N3 fixed: DECISIONS.md gives the reviewer's numbers for the present rule beside the earlier ones.
