"""PiperBackend with the real piper_sdk code on python-can's in-process virtual bus.

The "arm" is a thread sending the feedback frames a Piper would. No socket, no
adapter and no hardware is involved.
"""

import itertools
import struct
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("piper_sdk")
can = pytest.importorskip("can")

from blindspot.core.contract import load_contract  # noqa: E402
from blindspot.core.models import Command, DecisionType  # noqa: E402
from blindspot.drivers import DriverConnectionError, PiperBackend  # noqa: E402

CONTRACT = load_contract(Path(__file__).parent.parent / "contracts" / "place_samples.yaml")
GOOD = Command("move", "tray_A1", (300.0, -10.0, 100.0), 20.0, "agent", 0.0)
_channel = itertools.count()


def pair(a, b):
    return struct.pack(">ii", a, b)


class VirtualArm:
    """Streams feedback at about 100 Hz and records every frame it receives."""

    def __init__(self, name):
        self.bus = can.interface.Bus(channel=name, interface="virtual")
        self.received = []
        self.powered = False
        self.faults = [0] * 6  # status-byte fault bits per motor
        self.frames = {
            0x2A1: bytes(8),
            0x2A2: pair(200_000, 0),
            0x2A3: pair(200_000, 180_000),  # tool pointing straight down
            0x2A4: pair(0, 0),
            0x2A5: pair(1000, 2000),
            0x2A6: pair(-3000, 4000),
            0x2A7: pair(5000, 6000),
        }
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._done.is_set():
            while (message := self.bus.recv(0)) is not None:
                self.received.append((message.arbitration_id, bytes(message.data)))
                if message.arbitration_id == 0x471:
                    self.powered = message.data[1] == 0x02
            for can_id, data in list(self.frames.items()):
                self._tx(can_id, data)
            for i in range(6):
                current = 1500 if i < 3 else 0
                status = (0x40 if self.powered else 0) | self.faults[i]
                self._tx(0x261 + i, struct.pack(">HhbBH", 240, 35, 30 + i, status, current))
            time.sleep(0.01)

    def _tx(self, can_id, data):
        self.bus.send(
            can.Message(
                arbitration_id=can_id, data=data, is_extended_id=False, timestamp=time.time()
            )
        )

    def close(self):
        self._done.set()
        self._thread.join()
        self.bus.shutdown()


def virtual_sdk(name):
    from piper_sdk import C_PiperInterface_V2

    sdk = C_PiperInterface_V2(name, can_auto_init=False)
    sdk.CreateCanBus(name, bustype="virtual")
    return sdk


@pytest.fixture
def name():
    return f"blindspot_virtual_{next(_channel)}"


@pytest.fixture
def arm(name):
    arm = VirtualArm(name)
    yield arm
    arm.close()


@pytest.fixture
def robot(name, arm):
    robot = PiperBackend(
        CONTRACT, can_name=name, sdk_factory=virtual_sdk, tool_length_mm=145.0
    )
    robot.connect()
    yield robot
    robot.disconnect()


def settle():
    time.sleep(0.25)  # more than two of the SDK's 0.1 s rate windows


def test_connect_puts_nothing_on_the_bus(robot, arm):
    settle()
    assert arm.received == []


def test_real_sdk_state(robot):
    settle()
    state = robot.read_state()
    assert state.joint_angles_deg == (1.0, 2.0, -3.0, 4.0, 5.0, 6.0)
    assert state.tool_xyz_mm == pytest.approx((200.0, 0.0, 55.0))
    assert state.joint_current_a == (1.5, 1.5, 1.5, 0.0, 0.0, 0.0)
    assert state.current_valid == (True, True, True, False, False, False)
    assert state.joint_temp_c == (30.0, 31.0, 32.0, 33.0, 34.0, 35.0)


def test_missing_joint_pair_is_none(robot, arm):
    del arm.frames[0x2A6]
    settle()
    state = robot.read_state()
    assert state.joint_angles_deg == (None,) * 6
    assert state.angles_valid == (False,) * 6
    assert state.tool_xyz_valid == (True,) * 3


def test_move_bytes_on_the_wire(robot, arm):
    robot.enable()
    settle()
    arm.received.clear()
    decision = robot.move(GOOD)
    assert decision.decision is DecisionType.CONTINUE, decision.reason
    settle()
    assert arm.received == [
        (0x151, bytes([0x01, 0x02, 20, 0, 0, 0, 0, 0])),
        (0x152, pair(300_000, -10_000)),
        (0x153, pair(245_000, 180_000)),  # tip target + 145 mm
        (0x154, pair(0, 0)),
    ]


def test_refused_move_sends_nothing(robot, arm):
    robot.enable()
    settle()
    arm.received.clear()
    bad = Command("move", "tray_A1", (9000.0, 0.0, 100.0), 20.0, "agent", 0.0)
    assert robot.move(bad).decision is DecisionType.HALT
    settle()
    assert arm.received == []


def test_enable_disable_and_stop_frames(robot, arm):
    robot.enable()
    assert robot.is_enabled
    robot.disable()
    assert not arm.powered
    settle()  # let the last repeated disable frame arrive
    arm.received.clear()
    robot.stop()
    settle()
    assert arm.received == [(0x150, bytes([1, 0, 0, 0, 0, 0, 0, 0]))]


@pytest.mark.parametrize(
    ("bit", "fault"),
    [
        (0x01, "voltage_too_low"),
        (0x02, "motor_overheating"),
        (0x04, "driver_overcurrent"),
        (0x08, "driver_overheating"),
        (0x10, "collision_status"),
        (0x20, "driver_error_status"),
        (0x80, "stall_status"),
    ],
)
def test_motor_fault_bit_refuses_a_move(robot, arm, bit, fault):
    robot.enable()
    arm.faults[1] = bit
    settle()
    arm.received.clear()
    assert robot.move(GOOD).reason == f"refused: motor fault reported: joint 2 {fault}"
    settle()
    assert arm.received == []


def test_silent_bus_times_out(name):
    robot = PiperBackend(
        CONTRACT, can_name=name, sdk_factory=virtual_sdk, connect_timeout_s=0.3
    )
    with pytest.raises(DriverConnectionError, match="no joint feedback"):
        robot.connect()
