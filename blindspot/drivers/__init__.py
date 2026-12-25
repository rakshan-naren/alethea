"""Layer 3 robot drivers: one `Robot` interface, two backends.

Importing this package never imports `piper_sdk` and never opens CAN.
"""

from blindspot.drivers.base import (
    DEFAULT_SPEED_CAP_PCT,
    DriverBackend,
    DriverConnectionError,
    DriverDisableError,
    DriverEnableError,
    DriverError,
)
from blindspot.drivers.factory import make_robot
from blindspot.drivers.piper_backend import PiperBackend
from blindspot.drivers.sim_backend import SimBackend

__all__ = [
    "DEFAULT_SPEED_CAP_PCT",
    "DriverBackend",
    "DriverConnectionError",
    "DriverDisableError",
    "DriverEnableError",
    "DriverError",
    "PiperBackend",
    "SimBackend",
    "make_robot",
]
