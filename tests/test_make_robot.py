import subprocess
import sys
import time

import pytest

from blindspot.drivers import DriverConnectionError, PiperBackend, SimBackend, make_robot
from blindspot.drivers import piper_backend as pb


def test_sim():
    assert isinstance(make_robot("sim"), SimBackend)
    assert isinstance(make_robot(), SimBackend)


def test_unknown_backend():
    with pytest.raises(ValueError, match="unknown backend"):
        make_robot("ur5")


def test_piper_without_can_fails_fast():
    start = time.monotonic()
    with pytest.raises(DriverConnectionError, match="blindspot_none"):
        make_robot("piper", can_name="blindspot_none")
    assert time.monotonic() - start < 1.0


def test_connect_without_can_fails_fast():
    start = time.monotonic()
    with pytest.raises(DriverConnectionError, match="blindspot_none"):
        PiperBackend(can_name="blindspot_none").connect()
    assert time.monotonic() - start < 1.0


@pytest.mark.parametrize("length", [-1, float("nan"), float("inf"), True, "145"])
def test_invalid_tool_length_rejected(length):
    with pytest.raises(ValueError, match="tool_length_mm"):
        make_robot("piper", tool_length_mm=length, sdk_factory=lambda name: None)


@pytest.mark.parametrize("state", [None, "down\n", "up\n"])
def test_can_interface_check_on_linux(monkeypatch, state):
    def read_text(self, encoding=None):
        if state is None:
            raise FileNotFoundError
        return state

    monkeypatch.setattr(pb.sys, "platform", "linux")
    monkeypatch.setattr(pb.Path, "read_text", read_text)
    if state == "up\n":
        pb.check_can_interface("can0")
    else:
        with pytest.raises(DriverConnectionError, match="not found|not up"):
            pb.check_can_interface("can0")


def test_import_and_construction_never_load_the_sdk_or_can():
    code = (
        "import sys, blindspot.drivers as d; d.PiperBackend(); d.make_robot('sim');"
        "sys.exit(any(m in sys.modules for m in ('piper_sdk', 'can')))"
    )
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 0
