# Review: Layer 3, driver interface

Independent review of the uncommitted Layer 3 working tree, against `docs/layers/layer-3.md`,
CLAUDE.md and the installed `piper_sdk` 0.6.2 / `python-can` 4.7.0 source.
Only python-can's `virtual` bus and fakes were used. No code was changed.

- `python -m pytest -q`: **250 passed**, 7 warnings (`bustype` deprecation, from the SDK)
- `python -m ruff check .`: **All checks passed**
- Findings: **1 high, 5 medium, 9 low**

"Reproduced" means a script outside the repo showed the behaviour. "By reading" means it did not
get a run of its own.

## High

### H1. The workspace check and `tool_xyz_mm` use the J6 point, not the tool tip
`blindspot/drivers/piper_backend.py:122-123` (P3), `:252-255`, `:489-492`; `base.py:99-103`

P3 says it is unknown whether SDK poses refer to the flange or the tool tip. The installed SDK
gives strong evidence: `piper_sdk/demo/V2/piper_read_tcp_pose.py` prints `GetArmEndPoseMsgs()` as
"J6 Pos" and adds a tool offset (145 mm along the J6 Z axis in the demo) to get "TCP Pos".

Scenario: the contract floor is z=20 mm and the gripper points down. `move(xyz=(300, 0, 20))` is
accepted and sent as `EndPoseCtrl(300000, 0, 20000, 180000, 0, 0)` (acceptance reproduced on the
fake). That puts J6 at 20 mm, so with the demo's 145 mm tool the tip is commanded to about -125 mm,
into the table. Also, `RobotState.tool_xyz_mm` is flagged valid while reporting a point one tool
length from the tool, which would give Layer 7's witness a constant false offset.

Being tagged UNVERIFIED does not reduce the effect: the driver still accepts the move and still
marks the reading valid. The PiPER X itself remains unconfirmed; the evidence is for the SDK.

Fix: add an explicit `tool_offset_mm` setting. Convert between tool tip and J6 using the held
orientation, both when sending and when reading. Refuse moves (and report `tool_xyz` as None) until
it is set. At minimum, correct P3 to cite the demo.

## Medium

### M1. The emergency stop is documented by the SDK to let the arm descend; the driver says this is unknown
`piper_backend.py:8-11`, `:301-307`, `:420-435`; `DECISIONS.md` P10, P13

`piper_sdk/demo/V2/README.MD:45` describes `piper_ctrl_stop.py`, which sends exactly
`MotionCtrl_1(0x01,0,0)`: "Stop the robotic arm and allow it to descend slowly. After use, reset and
re-enable twice before resuming normal control." The driver says "hold, brake or sag" is unknown,
and its list of ways the arm may drop omits `stop()`.

Scenario: an operator calls `stop()` with the arm over a sample tray, expecting a hold, and the arm
sinks onto it. The driver also sends this command by itself after a partly sent target, so one
dropped CAN frame can lower the arm with no operator action.

Fix: put this in the module, `stop()` and `DriverBackend.stop` docstrings, the `Decision` text and
P13 (still UNVERIFIED on the PiPER X). Reconsider whether a partial send should trigger it, and
record the reason.

### M2. `enable()` keeps sending motor-enable frames after `stop()`
`piper_backend.py:365-381`, `:393-400`

`_wait_for_power` sends with `motion=False`, which skips the latch, and never checks the latch in
its loop. `enable()` looks at it only after the loop ends.

Reproduced: motors slow to confirm, `stop()` called from another context during `enable()`. `stop()`
returned CONTINUE, then **247 more `EnablePiper` frames** were sent over the rest of the 5 s timeout.
Whether these override the stop on hardware is unknown, but motors may be powered after a stop, by a
driver whose docstring calls `stop()` safe from another thread.

Fix: check the latch inside `_send_lock` before every enable frame and abort at once. `disable()`
must still work when latched.

### M3. Two backends on one CAN name corrupt each other's send status
`piper_backend.py:260-275`, `:329-334`, `:347`, `:357-363`

The SDK keeps one instance per CAN name (`__new__`, `_instances`). A second `PiperBackend` on the
same name replaces the first one's recorder with its own log.

Reproduced with the real SDK on a virtual bus. After B connected:
- `A.move()` returned "failed: MotionCtrl_2: 0 of 1 CAN frames sent", but 0x151 was on the wire.
- `A.stop()` returned "stop may not have reached the arm ... 0 of 1", but 0x150 was on the wire.

By reading: `B.disconnect()`, or a connect timeout in B, also closes the shared port under A, which
still says `is_connected`. The two can hold different contracts and caps as well. Trigger: calling
`make_robot("piper")` twice in one process, such as a retry or a restarted server object.

Fix: keep a module-level registry of connected CAN names (or mark the bus with its owner) and raise
`DriverConnectionError` in a second `connect()`. Release it in `disconnect()`.

### M4. A move from anywhere outside the workspace is accepted without mention
`piper_backend.py:465-495`

The convex-box argument only holds if the start is inside. The driver has just read the measured
pose but uses only its orientation. Reproduced: with the pose at (-600, 500, -300) mm, `move()`
returned a plain CONTINUE. That path is outside the contract for most of its length, at up to 30%,
and could cross the base or table. It happens on every first move after `rest()`, and also if the
arm was displaced, which is the kind of gap BlindSpot is meant to notice.

DECISIONS.md records this as deliberate, so it is a design objection rather than an oversight. But
an ordinary agent `move()` should not be what triggers it.

Fix: refuse when the measured start is outside (with a small tolerance), and add a separate slow
operator method for entering the workspace. At minimum, cap such moves at the rest speed and say so
in the reason.

### M5. Several safety checks can be deleted without failing a test
`tests/test_piper_backend.py`, `tests/test_driver_contract.py`

In a temp copy, each of these changes to `piper_backend.py` still gave 150 of 150 passing across
the four Piper-related test files:

| Change | Lines |
|---|---|
| `_send` ignores the latch (a stop between the mode and pose frames would not block the pose) | 287-288 |
| `enable()` ignores a `stop()` made while it waits | 398-399 |
| `rest()` ignores a `stop()` made while it waits | 534-535 |
| `rest()` ignores the speed cap | 523 |
| `disconnect()` never closes the port | 363 |
| A successful automatic emergency stop is reported as "NOT sent" | 306 |

`stop()` is never tested during another call, although it is documented as thread-safe. The
partial-send test covers only the case where the stop also fails. (Removing the `Hz` check, the
low-speed age limit or the recorder unwrap was caught.)

Fix: add tests that call `stop()` from the injected `sleep` during `enable()` and `rest()`, and from
the fake's `MotionCtrl_2` during `move()`; a rest test with a cap under 10%; a one-frame failure
where the stop succeeds; and an assertion that `disconnect()` closes the port.

## Low

- **L1. A huge integer raises instead of being refused.** `base.py:65`. `xyz_mm=(10**400, 0, 100)`
  raises `OverflowError` from `math.isfinite` (reproduced). Both backends share the check. JSON
  allows such integers, so untrusted input can crash the caller. Nothing is sent. Fix: catch
  `OverflowError` and return False.
- **L2. `disable()` can report success when none of its frames were sent.** `piper_backend.py:373-376`.
  A send problem is dropped if feedback already reads "off" (reproduced). Feedback can be up to 1 s
  old, so this could be wrong just after an enable attempt whose confirmation timed out. Fix:
  require a clean send, then feedback newer than it.
- **L3. A move can be sent after `disable()`.** `piper_backend.py:287`, `:481-492`. `_send` rechecks the
  latch but not `_enabled`. With `disable()` landing between the readiness check and the send,
  `move()` still sent the target and returned CONTINUE (reproduced). Whether the arm acts on that
  target when next enabled is unknown. Fix: recheck `_enabled` in `_send` for motion commands.
- **L4. Timeouts use the wall clock.** `piper_backend.py:138`, used for every deadline. When the clock
  stepped back one hour during `rest()`, the 30 s limit became about an hour (reproduced on the fake
  clock). An NTP correction could do this. Fix: use `time.monotonic` for deadlines and keep
  `time.time` for comparing frame timestamps.
- **L5. `rest()` handles losing the connection, and some faults, poorly.** `piper_backend.py:461`,
  `:532-541`. After `disconnect()` from another thread it waits the full 30 s (reproduced). It also
  ignores `err_code` when status is 2-4, so it moved with error bits set (reproduced); those bits
  include joint communication faults. Fix: fail at once when disconnected, and refuse on
  communication bits.
- **L6. One silent motor blanks all six, contrary to the documentation.** `piper_backend.py:236-242`,
  DECISIONS.md "a motor that never reported is `None`". The SDK's `cal_average` returns 0 if any
  motor is absent, so `_fresh` rejects the whole message. On the real SDK with motor 3 silent, all
  currents and temperatures were None (reproduced). This is safe, but
  `test_unreported_motor_is_none_not_zero` relies on a state (`Hz` > 0 with one motor missing) that
  the real SDK does not hold. Fix: make the fake's `Hz` 0 in that case and correct the text.
- **L7. The `rest()` path is not listed as an assumption.** `piper_backend.py:513-519`, P9. P9 covers
  only the final pose. That the joint-space sweep to zero is clear of the table, fixtures and the arm
  itself is also unconfirmed. Fix: add a tag for it.
- **L8. `disable()` says nothing about the gripper.** `piper_backend.py:402-418`, `:506-508`. `gripper()`
  enables the gripper through a separate message (0x159, code 0x01), and only motors 1-6 are checked
  on disable. Whether `DisableArm(7)` also releases the gripper is not stated in the SDK, and is not
  listed as UNVERIFIED. Fix: add a tag, or send gripper code 0x00 as well.
- **L9. `stop()` during `connect()` is forgotten.** `piper_backend.py:353-355`. `stop()` returns
  "failed: not connected", then `connect()` finishes and clears the latch (reproduced). `enable()` is
  still needed before any motion. Fix: clear the latch when `connect()` starts, not when it ends.

## Checked and found sound

- SDK claims confirmed in the source: getters return live zero-initialised objects; `Hz` is 0 if any
  part of a message is absent; the default arm status is NORMAL; commands return None;
  `ConnectPort` swallows open errors; Enable/DisablePiper return the earlier state; `ResetPiper`
  drops the arm; CAN IDs, units, mode values and the enable bit match.
- NaN, infinity, None, bool and wrong-length coordinates are refused, as are speeds over the lower of
  the two caps. Speed is floored, never rounded up.
- A silent bus times out, and connecting puts no frames on the bus.
- 15 quick disconnect/connect cycles on the real SDK, reusing one SDK object, all succeeded.
- SimBackend invents no joint, current or temperature values, and is deterministic under a seed.
- All P1-P14 tags appear in both the code and DECISIONS.md. The gaps are the untagged items in L7 and
  L8, and P3 and P13 understating what the SDK already says (H1, M1).

---

## Round 1 resolution

Written by the fixer, not the reviewer. Tests are in `tests/test_piper_backend.py` unless noted.

| Finding | Status | How |
|---|---|---|
| H1 | Fixed | `tool_length_mm` setting, no default. The workspace applies to the tool tip, J6 is commanded at tip minus offset, and J6 may not go below the floor. Unset: moves refused, `tool_xyz_mm` is None. The transform is tested against the SDK demo's own function. |
| M1 | Fixed | SDK README quoted in `stop()` and P13, with warnings in docstrings and Decision text. The automatic stop after a partial send is kept: a slow descent is preferred to motion towards an unknown target. |
| M2 | Fixed | `enable()` records an epoch that stop/disable/disconnect replace. It is checked under the send lock before every frame. |
| M3 | Fixed | Registry of CAN names in use. A second `connect()` raises; released on disconnect and on failed connect. |
| M4 | Fixed | A start outside the workspace (beyond `tolerance_mm`) is limited to 10% speed and named in the reason, in both backends. Shared-suite tests. |
| M5 | Fixed | Tests for all six behaviours, plus `stop()` during enable, move and rest. Each mutation was applied, seen to fail a test, and reverted. |
| L1 | Fixed | `OverflowError` counts as not finite. Shared-suite test. |
| L2 | Fixed | Needs a frame that went out, then feedback at least 0.25 s newer. Applies to `enable()` too. |
| L3 | Fixed | Same epoch check as M2. |
| L4 | Fixed | Monotonic clock for every timeout. |
| L5 | Fixed | `rest()` ends at once on disconnect, and refuses on joint communication errors. |
| L6 | Fixed | Documentation corrected; the fake now reports `Hz` 0 when a motor is silent. |
| L7 | Fixed | New tag P15. |
| L8 | Fixed (documented) | New tag P16. No extra gripper frame is sent. |
| L9 | Fixed | The latch is cleared when `connect()` starts. |

## Round 2

Independent re-review of the working tree after the round 1 fixes. No code was changed. Only fakes and
python-can's `virtual` bus were used; scripts were kept outside the repo.

- `python -m pytest -q`: **297 passed**, 7 warnings (`bustype` deprecation, from the SDK)
- `python -m ruff check .`: **All checks passed**
- Findings: **0 high, 3 medium, 5 low**

### Round 1 fixes checked

H1 and M1-M5 are fixed as claimed:

- H1: tip/J6 conversion agrees with the SDK demo and with the bytes on the virtual bus. Unset length refuses
  moves and gives `None`. The fix leaves a new gap, R2-M1.
- M1: the README quote is accurate, and the warnings are in the docstrings, the `Decision` text and P13.
- M2, L3: 25 runs on the real SDK with `stop()` landing at a random point 0-0.6 s into `enable()` then `move()`.
  No frame followed the stop frame, `stop()` always returned within 0.2 s, and nothing hung.
- M3: a second connect is refused. The name is released on disconnect, on failed connect, and when a connected
  backend is dropped without `disconnect()`; a new backend on that name then connected, enabled and moved.
- M4: starts outside are limited to 10% and named in the reason, in both backends.
- M5: tests for the six behaviours exist. Newer code has similar gaps, see R2-L1.

The low fixes were checked by reading and by the test run. The `err_code` mask in L5 (0x003F = joint
communication) matches the SDK's decoder.

### Medium

#### R2-M1. The J6 target is checked only against the floor, so it can be sent into the arm's own base
`blindspot/drivers/piper_backend.py:649-655`; DECISIONS.md "J6 itself must also stay above the workspace floor"

Since the H1 fix the box limits the tip, while J6 is commanded up to one tool length away. Only J6's z minimum
is checked. The driver also always holds the measured orientation, and the SDK gives the zero (rest) pose as
RY = 85 deg (`kinematics/piper_fk.py`, `init_pos`), which points the tool almost horizontally outwards.

Scenario (reproduced on the fake with the sample contract): enable at that orientation with a 145 mm tool and
the tip inside the box, then `move(xyz=(150, 0, 100), speed 30%)`. The driver returns a plain CONTINUE and sends
`EndPoseCtrl(5552, 0, 87362, 0, 85000, 0)`. That puts J6 5.6 mm from the base axis at z = 87 mm, below the
shoulder (123 mm in the SDK's DH table), so inside the base column. The arm may reject the target as unsolvable,
but it could also start the line and fold into itself. Neither outcome is known, and neither DECISIONS.md nor
the code mentions it. Rated medium, not high, because such a target is probably unreachable.

Fix: refuse J6 targets outside a stated envelope, for example a minimum horizontal distance from the base axis.
At least add an UNVERIFIED tag for J6 and arm-body clearance, and note that the driver cannot reorient the tool,
so after `rest()` it stays horizontal.

#### R2-M2. The mode frame and the target are not sent as one unit, so concurrent commands mix
`piper_backend.py:659-661`, `:701-703`

Each `_send` takes the lock separately. A second motion command can land between the mode/speed frame and the
target of the first. The epoch check does not help, because `move()` and `rest()` do not change the epoch.
Reproduced on the fake with a second thread acting between the two sends:

- `move(5%)` and `move(30%)`: wire order is mode 5%, mode 30%, target B, target A. The first call returns "sent
  at 5%", but its target follows a 30% mode frame.
- `rest()` and `move(30%)`: mode J 10%, mode L 30%, pose target, `JointCtrl(0...)`. The rest target is sent under
  MOVE L at 30%, past the 10% rest limit.

Also, a `move()` made while `rest()` is waiting is accepted and redirects the arm; `rest()` then fails only after
30 s. Trigger: an operator calls `rest()` while an agent thread is calling `move()`. Only `stop()` is documented
as safe across threads, but nothing says the motion calls are not.

Fix: hold `_send_lock` (already re-entrant) across the mode and target sends, and refuse `move()`/`gripper()`
while a `rest()` is running. Add a two-thread test.

#### R2-M3. A mode frame without its target is treated as harmless, and this is not listed as UNVERIFIED
`piper_backend.py:388`, `:659-663`, `:701-705`

If the mode frame goes out and all three target frames fail, `_send` neither latches nor stops, because
`sent == 0`. Reproduced: after `rest()`, a move whose pose frames all fail returns "failed: EndPoseCtrl: 0 of 3
CAN frames sent", with 0x151 (MOVE L, 20%) already sent and `is_enabled` still True.

The driver is assuming the arm stays still when switched to MOVE L with no new Cartesian target. If the firmware
instead resumes its last one, the arm leaves the rest pose for an old target after a call that reported failure.
The SDK source does not say. Every normal move after `rest()` relies on the same assumption for the moment
between the two frames. P5 covers only whether sending once is enough.

Fix: add an UNVERIFIED tag and DECISIONS.md entry. Then either treat "mode sent, target not sent" like a partial
target, or record why not. The failure reason should say that the mode frame was sent.

### Low

- **R2-L1. Some of the new checks are not protected by tests.** In a temp copy, each of these left all 197 tests
  in the four Piper-related files passing: `starts_outside` given the J6 point instead of the tip (`:646`);
  dropping `self._disabling` (`:355`), which stops an `enable()` begun during `disable()`; dropping the gripper's
  epoch (`:678`); removing the lock in `_send` (`:371`); releasing the CAN name before the port is closed
  (`:475-478`). Fix: add a case with the tip outside and J6 inside, `enable()` from `on_sleep` during `disable()`,
  a gripper interruption case, and the two-thread test from R2-M2.
- **R2-L2. `disconnect()` during `connect()` is lost.** `piper_backend.py:428`, `:467-474`. It sees no SDK object
  and returns, then `connect()` completes and the backend is connected (reproduced). Motors stay off. Fix: take
  the epoch when `connect()` starts and close the port if it changed.
- **R2-L3. The state timestamp can be later than the data.** `piper_backend.py:305-325`. Angles and pose are read
  first, then `_low_speed()` may poll for 0.3 s, then the timestamp is taken. With motor feedback silent, the
  stamp was 0.3 s after the angles were read (reproduced), on top of the 0.5 s age allowance. This would matter
  to a witness comparing positions of a moving arm. Fix: read motor feedback first, or stamp with the frame time.
- **R2-L4. `stop()` tries only once.** `piper_backend.py:578`. `enable()` and `disable()` repeat until confirmed,
  but one failed send (such as a full transmit queue) ends the stop. It is reported honestly as "may not have
  reached the arm". Fix: retry a few times within a short limit.
- **R2-L5. The Layer 8 note is not always true.** DECISIONS.md, "The first move after `rest()` must also be at 10%
  speed or less". With the SDK's zero pose and a 145 mm tool, the tip rests at (200.6, 0, 225.9) mm, inside the
  sample workspace, so 30% is accepted (computed with the driver's own transform). Fix: say it depends on where
  the tip is.

## Round 2 resolution

Written by the fixer, not the reviewer. Tests are in `tests/test_piper_backend.py`.

| Finding | Status | How |
|---|---|---|
| R2-M1 | Fixed | J6 must be inside the workspace in x and y and above its floor. Only the top may be exceeded. Refuses some reachable targets with a tilted tool. New tag P18 for the rest of the arm. |
| R2-M2 | Fixed | `move`, `gripper` and `rest` hold a motion lock for the whole call. A second one is refused, not queued. `stop`, `disable` and `disconnect` do not use that lock. |
| R2-M3 | Fixed | Mode frame without a complete target always latches and sends the stop, and the reason says the mode frame went out. The remaining assumption is tag P17. |
| R2-L1 | Fixed | A test for each of the five mutations. Each was applied, seen to fail a test, and reverted. |
| R2-L2 | Fixed | `disconnect()` cancels a running `connect()`, which closes the port and raises. |
| R2-L3 | Fixed | Motor feedback, which may wait, is read before the positions and the timestamp. |
| R2-L4 | Fixed | Up to 5 attempts over about 0.1 s, also for the automatic stop. Reported as failed if none went out. |
| R2-L5 | Fixed | Note corrected with the computed tip position. |

## Round 3

Independent final review of the working tree after the round 2 fixes. No code was changed. Only fakes and
python-can's `virtual` bus were used; scripts were kept outside the repo.

- `python -m pytest -q`: **314 passed**, 7 warnings (`bustype` deprecation, from the SDK)
- `python -m ruff check .`: **All checks passed**
- Findings: **0 high, 1 medium, 2 low**

### Round 2 fixes checked

- R2-M1: x, y and floor limits on J6 work, and the edges are inclusive. The figures in the Layer 8 note agree
  with the driver's transform (J6 x = tip x - 144.4 mm at RY = 85 deg).
- R2-M2: the motion lock was free again after every case tried: refusals, bad commands, and `RuntimeError` or
  `KeyboardInterrupt` raised from each SDK call that `move()` and `rest()` make.
- R2-M3: a target that was not sent, or raised an `Exception`, latches and sends the stop. For
  `KeyboardInterrupt` see R3-L1.
- R2-L2, R2-L4: connect cancellation and bounded stop retries work as described.
- Pre-emption: 30 runs on the real SDK with three threads looping `move()` and `gripper()`, and `stop()` at a
  random moment. The stop frame was the last frame on the bus every time. `stop()` took up to 0.32 s
  under that artificial load.

### Medium

#### R3-M1. Per-motor fault bits are ignored before a move, and the assumption behind that is not listed
`blindspot/drivers/piper_backend.py:258-269` (`_motor_power`), `:625-643` (`_not_ready`)

`_motor_power` reads `foc_status.driver_enable_status` and ignores the other seven bits of the same byte.
The SDK documents them as low voltage, motor over-temperature, driver over-current, driver over-temperature,
collision protection, driver error and stall protection ("1: Trigger protection").

Reproduced with the real SDK on the virtual bus: motor 2 enabled, one fault bit set at a time, `arm_status` and
`err_code` 0. All seven cases returned a plain CONTINUE, and all four move frames were sent.

Scenario: joint 2 stalls against a fixture and reports stall protection while the arm status still says normal.
The next `move()` is accepted and commands motion against the obstruction, with no mention of the fault.

`arm_status` and `err_code` do not make this redundant on the evidence available. `arm_status` has codes for
collision (0x07) and abnormal joint state (0x09), so the firmware may summarise these faults there. The SDK does
not say so. There is no stall, over-current or motor temperature code, and `err_code` holds only
angle-limit and communication bits. The driver therefore assumes that any motor fault that matters also changes
`arm_status` or clears the enable bit. That assumption has no UNVERIFIED tag, which the spec requires.

Rated medium, not high: whether the firmware ever shows a motor fault with a normal arm status is unknown, and
the arm has its own protection.

Fix: in `_not_ready`, refuse when any motor reports a fault bit, naming the joint and the fault. The message is
already in hand, so this adds no wait. Apply it to `rest()` too, which already refuses on `arm_status` 0x07. Add an
UNVERIFIED tag for what the bits mean on the PiPER X and whether any is set in normal use, and add the bits
to `FakePiper` with a test per bit. `stop()` and `disable()` must stay usable.

### Low

- **R3-L1. Ctrl+C while a target is being sent skips the latch and the stop.** `piper_backend.py:391-394` catches
  `Exception`, not `KeyboardInterrupt`. Reproduced on the fake: interrupted after the first of three pose frames,
  the call raises, no stop is sent, and `is_enabled` stays True. The arm then holds a mixed target, which is the
  case the latch exists for. The window is only the three non-blocking sends, so this is unlikely. Fix: on
  `BaseException` when `frames > 1`, latch, send the stop, then re-raise.
- **R3-L2. Two of the round 2 guards are not protected by tests.** In a temp copy, each of these left all tests
  in `test_piper_backend.py` and `test_driver_contract.py` passing: releasing the motion lock only on normal
  return (`:653-656`), which would refuse every later motion command after one exception; and not replacing the
  epoch in `disconnect()` (`:501`), which matters if another thread reconnects and re-enables before an older
  `move()` sends its target. The code is correct today. Fix: one test for each.

### Round 3 resolution

| Finding | Status | How |
|---|---|---|
| R3-M1 | Fixed | `_not_ready` refuses `move`, `gripper` and `rest` on any of the seven fault bits, naming joint and fault. `stop()` and `disable()` still work. New tag P19. One test per bit on the fake and one per bit through the real SDK on the virtual bus. |
| R3-L1 | Fixed | A `BaseException` while target frames are being sent latches, sends the stop, then is re-raised. Tested for `move()` and `rest()`. |
| R3-L2 | Fixed | `test_motion_lock_is_released_after_an_exception` and `test_move_does_not_survive_a_reconnect`. Each mutation was applied, seen to fail its test, and reverted. |
