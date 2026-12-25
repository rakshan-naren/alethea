"""`make_robot`: pick a backend by name."""

from __future__ import annotations

from typing import Any, Literal

from blindspot.drivers.base import DriverBackend
from blindspot.drivers.piper_backend import PiperBackend, check_can_interface
from blindspot.drivers.sim_backend import SimBackend


def make_robot(backend: Literal["sim", "piper"] = "sim", **kwargs: Any) -> DriverBackend:
    """Build an unconnected backend. Keyword arguments go to its constructor.

    For "piper" this first checks that the CAN interface exists and is up, and
    raises `DriverConnectionError` at once if not. It does not open CAN: only
    `connect()` does. The check is skipped when an `sdk_factory` is supplied,
    since the caller is then providing the connection.
    """
    if backend == "sim":
        return SimBackend(**kwargs)
    if backend == "piper":
        robot = PiperBackend(**kwargs)
        if kwargs.get("sdk_factory") is None:
            check_can_interface(robot.can_name)
        return robot
    raise ValueError(f"unknown backend {backend!r}, expected 'sim' or 'piper'")
