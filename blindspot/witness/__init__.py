"""Layer 7: the reality witness (camera against claim) and the drift sentinel (MCUSUM).

Importing this needs no OpenCV; making a `MarkerTracker` or `SimCamera` does.
"""

from blindspot.witness.camera import Camera, CameraError, CameraPose, OpenCvCamera, SimCamera
from blindspot.witness.markers import (
    SIM_LAYOUT,
    SIM_LENS,
    BaselineError,
    Lens,
    MarkerLayout,
    MarkerTracker,
    Measurement,
)
from blindspot.witness.physics import (
    CheckResult,
    CheckStatus,
    PhysicsLimits,
    check_physics,
    claimed_position,
)
from blindspot.witness.sentinel import (
    Calibration,
    CalibrationError,
    DriftSentinel,
    NoiseModel,
    Threshold,
    calibrate_by_target,
    calibrate_threshold,
)
from blindspot.witness.witness import (
    AT_ONCE,
    Alarm,
    Observation,
    RealityWitness,
    Settling,
    WitnessCheck,
    open_witnessed_gateway,
)

__all__ = [
    "AT_ONCE",
    "SIM_LAYOUT",
    "SIM_LENS",
    "Alarm",
    "BaselineError",
    "Calibration",
    "CalibrationError",
    "Camera",
    "CameraError",
    "CameraPose",
    "CheckResult",
    "CheckStatus",
    "DriftSentinel",
    "Lens",
    "MarkerLayout",
    "MarkerTracker",
    "Measurement",
    "NoiseModel",
    "Observation",
    "OpenCvCamera",
    "PhysicsLimits",
    "RealityWitness",
    "Settling",
    "SimCamera",
    "Threshold",
    "WitnessCheck",
    "calibrate_by_target",
    "calibrate_threshold",
    "check_physics",
    "claimed_position",
    "open_witnessed_gateway",
]
