"""A fake `C_PiperInterface_V2` that copies the real one's awkward habits.

Unreceived fields read 0, commands return None, and Enable/DisablePiper report
the state from before the call. `test_fake_matches_real_sdk` checks that the
method signatures match the installed SDK.
"""

from enum import IntEnum
from types import SimpleNamespace as NS

FAULT_BITS = (
    "voltage_too_low",
    "motor_overheating",
    "driver_overcurrent",
    "driver_overheating",
    "collision_status",
    "driver_error_status",
    "stall_status",
)


class FakeClock:
    """Epoch-like clock that only moves when something sleeps.

    `monotonic` keeps its own time, so a test can step the wall clock (`now`).
    `on_sleep` stands in for another thread acting while the driver waits.
    """

    def __init__(self):
        self.now = 1_800_000_000.0
        self.elapsed = 0.0
        self.on_sleep = None

    def __call__(self):
        return self.now

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.now += seconds
        self.elapsed += seconds
        if self.on_sleep is not None:
            self.on_sleep()


class FakeBus:
    class CAN_STATUS(IntEnum):
        SEND_MESSAGE_SUCCESS = 1
        SEND_MESSAGE_FAILED = 2

    def __init__(self):
        self.fail_from = None  # index of the first frame to fail, or None
        self.fail_only = None  # index of a single frame to fail, or None
        self.count = 0

    def SendCanMessage(self, arbitration_id, data, dlc=8, is_extended_id=False):
        index, self.count = self.count, self.count + 1
        if index == self.fail_only or (self.fail_from is not None and index >= self.fail_from):
            return self.CAN_STATUS.SEND_MESSAGE_FAILED
        return self.CAN_STATUS.SEND_MESSAGE_SUCCESS


class FakePiper:
    def __init__(self, clock):
        self.clock = clock
        self.bus = FakeBus()
        self.calls = []
        self.connected = False
        self.silent = set()  # of "joints", "pose", "low", "status"
        self.angles = [1000, 2000, -3000, 4000, 5000, 6000]
        self.pose = [200_000, 0, 150_000, 1000, 85_000, 2000]
        self.currents = [1500, 1200, 900, 0, 0, 0]
        self.temps = [30, 31, 32, 33, 34, 35]
        self.reporting = [True] * 6
        self.low_hz = None  # force the low-speed Hz, or None for the real behaviour
        self.power = [False] * 6
        self.faults = [set() for _ in range(6)]  # names of set foc_status fault bits
        self.enable_works = True
        self.disable_works = True
        self.status = NS(ctrl_mode=0, arm_status=0, err_code=0)
        self.frozen_stamp = None

    # helpers ------------------------------------------------------------------
    def _wrap(self, stream, **fields):
        live = self.connected and stream not in self.silent
        stamp = self.clock.now if self.frozen_stamp is None else self.frozen_stamp
        return NS(time_stamp=stamp if live else 0, Hz=200.0 if live else 0, **fields)

    def _tx(self, name, args, frames=1):
        self.calls.append((name, *args))
        for _ in range(frames):
            self.bus.SendCanMessage(0, b"")

    def names(self):
        return [c[0] for c in self.calls]

    # SDK surface ----------------------------------------------------------------
    def GetCanBus(self):
        return self.bus

    def ConnectPort(self, can_init=False, piper_init=True, start_thread=True):
        self.connected = True

    def DisconnectPort(self, thread_timeout=0.1):
        self.connected = False

    def GetArmJointMsgs(self):
        joints = {f"joint_{i + 1}": a for i, a in enumerate(self.angles)}
        return self._wrap("joints", joint_state=NS(**joints))

    def GetArmEndPoseMsgs(self):
        names = ("X_axis", "Y_axis", "Z_axis", "RX_axis", "RY_axis", "RZ_axis")
        return self._wrap("pose", end_pose=NS(**dict(zip(names, self.pose, strict=True))))

    def GetArmLowSpdInfoMsgs(self):
        motors = {}
        for i in range(6):
            on = self.reporting[i]
            motors[f"motor_{i + 1}"] = NS(
                can_id=0x261 + i if on else 0,
                bus_current=self.currents[i] if on else 0,
                motor_temp=self.temps[i] if on else 0,
                foc_status=NS(
                    driver_enable_status=self.power[i] if on else False,
                    **{bit: on and bit in self.faults[i] for bit in FAULT_BITS},
                ),
            )
        message = self._wrap("low", **motors)
        # Like the SDK's cal_average: 0 if any one motor is silent.
        if self.low_hz is not None:
            message.Hz = self.low_hz
        elif not all(self.reporting):
            message.Hz = 0
        return message

    def GetArmStatus(self):
        return self._wrap("status", arm_status=self.status)

    def EnablePiper(self):
        before = all(self.power)
        self._tx("EnablePiper", ())
        if self.enable_works:
            self.power = [True] * 6
        return before

    def DisablePiper(self):
        before = any(self.power)
        self._tx("DisablePiper", ())
        if self.disable_works:
            self.power = [False] * 6
        return before

    def MotionCtrl_1(self, emergency_stop=0, track_ctrl=0, grag_teach_ctrl=0):
        self._tx("MotionCtrl_1", (emergency_stop, track_ctrl, grag_teach_ctrl))

    def MotionCtrl_2(
        self,
        ctrl_mode=0x01,
        move_mode=0x01,
        move_spd_rate_ctrl=50,
        is_mit_mode=0x00,
        residence_time=0,
        installation_pos=0x00,
    ):
        self._tx("MotionCtrl_2", (ctrl_mode, move_mode, move_spd_rate_ctrl, is_mit_mode))

    def EndPoseCtrl(self, X, Y, Z, RX, RY, RZ):
        self._tx("EndPoseCtrl", (X, Y, Z, RX, RY, RZ), frames=3)

    def JointCtrl(self, joint_1, joint_2, joint_3, joint_4, joint_5, joint_6):
        self._tx("JointCtrl", (joint_1, joint_2, joint_3, joint_4, joint_5, joint_6), frames=3)
        self.angles = [joint_1, joint_2, joint_3, joint_4, joint_5, joint_6]

    def GripperCtrl(self, gripper_angle=0, gripper_effort=0, gripper_code=0, set_zero=0):
        self._tx("GripperCtrl", (gripper_angle, gripper_effort, gripper_code, set_zero))
