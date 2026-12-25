"""Safety guard: no test may open a CAN bus other than python-can's in-process one."""

import pytest

from blindspot.drivers import piper_backend


@pytest.fixture(autouse=True)
def release_can_names():
    """Tests do not all disconnect, so forget which CAN names are in use."""
    yield
    piper_backend._in_use.clear()


@pytest.fixture(autouse=True)
def forbid_real_can(monkeypatch):
    try:
        import can
    except ImportError:
        return
    real_bus = can.interface.Bus

    def guarded_bus(*args, **kwargs):
        kind = kwargs.get("interface") or kwargs.get("bustype")
        if kind != "virtual":
            pytest.fail(f"test tried to open a non-virtual CAN bus: {args} {kwargs}")
        return real_bus(*args, **kwargs)

    monkeypatch.setattr(can.interface, "Bus", guarded_bus)
    monkeypatch.setattr(can, "Bus", guarded_bus)
