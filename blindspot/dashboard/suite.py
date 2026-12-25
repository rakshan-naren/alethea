"""Run the Layer 3 tests in subprocesses and read the counts from JUnit XML.

A part that crashes, times out or leaves no readable report is a failure. It is
never counted as "0 failed".
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path

from blindspot.dashboard.session import REPO_ROOT

# What each part is, and its files. One process per part.
PARTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Shared driver contract, simulator and make_robot",
        (
            "tests/test_driver_contract.py",
            "tests/test_sim_backend.py",
            "tests/test_make_robot.py",
        ),
    ),
    ("PiPER driver on a fake SDK", ("tests/test_piper_backend.py",)),
    (
        "PiPER driver with the real SDK code on an in-process virtual CAN bus",
        ("tests/test_piper_sdk_virtual_bus.py",),
    ),
)

_MAX_MESSAGE = 300


@dataclass(frozen=True)
class PartResult:
    title: str
    files: tuple[str, ...]
    status: str = "RUNNING"  # then PASSED, FAILED or DID NOT COMPLETE
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    seconds: float = 0.0
    problem: str = ""  # why it did not complete
    details: tuple[str, ...] = ()  # failed, broken and skipped tests

    @property
    def total(self) -> int:
        return self.passed + self.failed + self.errors + self.skipped


@dataclass(frozen=True)
class SuiteState:
    status: str = "NOT RUN"  # RUNNING, PASSED, FAILED or DID NOT COMPLETE
    parts: tuple[PartResult, ...] = field(default=())
    seconds: float = 0.0
    finished_at: float | None = None

    def count(self, name: str) -> int:
        return sum(getattr(part, name) for part in self.parts)


def _clean(text: str) -> str:
    """The first line, without this machine's folder names."""
    text = text.strip().splitlines()[0] if text.strip() else ""
    for folder, name in ((REPO_ROOT, "<repo>"), (Path.home(), "<home>")):
        for form in {str(folder), folder.as_posix(), str(folder).replace("\\", "\\\\")}:
            text = text.replace(form, name)
    return text if len(text) <= _MAX_MESSAGE else text[:_MAX_MESSAGE] + "..."


def read_report(part: PartResult, xml_path: Path, exit_code: int) -> PartResult:
    """`part` with the counts of a finished pytest process."""
    try:
        cases = list(ET.parse(xml_path).getroot().iter("testcase"))
    except (OSError, ET.ParseError) as exc:
        problem = f"pytest exit code {exit_code}, no readable report ({type(exc).__name__})"
        return replace(part, status="DID NOT COMPLETE", problem=problem)

    counts = {"error": 0, "failure": 0, "skipped": 0, "passed": 0}
    details = []
    for case in cases:
        kind, message = "passed", ""
        for tag in ("error", "failure", "skipped"):
            if (found := case.find(tag)) is not None:
                kind, message = tag, found.get("message", "")
                break
        counts[kind] += 1
        if kind != "passed":
            details.append(f"{kind}: {case.get('name', '?')}: {_clean(message)}")
    part = replace(
        part,
        passed=counts["passed"],
        failed=counts["failure"],
        errors=counts["error"],
        skipped=counts["skipped"],
        details=tuple(details),
    )
    if part.failed or part.errors:
        return replace(part, status="FAILED")
    if exit_code != 0 or not cases:
        problem = f"pytest exit code {exit_code} with {len(cases)} tests reported"
        return replace(part, status="DID NOT COMPLETE", problem=problem)
    return replace(part, status="PASSED")


def overall_status(parts: tuple[PartResult, ...]) -> str:
    statuses = {part.status for part in parts}
    for status in ("RUNNING", "DID NOT COMPLETE", "FAILED"):
        if status in statuses:
            return status
    # All tests skipped is not evidence that anything works.
    return "PASSED" if sum(part.passed for part in parts) else "DID NOT COMPLETE"


class SuiteRunner:
    """Runs the suite in the background, one run at a time."""

    def __init__(
        self,
        parts: tuple[tuple[str, tuple[str, ...]], ...] = PARTS,
        root: Path = REPO_ROOT,
        timeout_s: float = 300.0,
    ) -> None:
        self._parts = parts
        self._root = root
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._state = SuiteState()
        self._started = 0.0
        self._thread: threading.Thread | None = None
        self._processes: list[subprocess.Popen] = []
        self._closed = False

    def snapshot(self) -> SuiteState:
        with self._lock:
            if self._state.status == "RUNNING":
                return replace(self._state, seconds=time.monotonic() - self._started)
            return self._state

    def start(self) -> bool:
        """Start a run. Returns False if one is already running."""
        with self._lock:
            if self._closed or self._state.status == "RUNNING":
                return False
            parts = tuple(PartResult(title, files) for title, files in self._parts)
            self._state = SuiteState("RUNNING", parts)
            self._started = time.monotonic()
            self._thread = threading.Thread(target=self._run, args=(parts,), daemon=True)
            self._thread.start()
            return True

    def _run(self, parts: tuple[PartResult, ...]) -> None:
        results = list(parts)
        try:
            with tempfile.TemporaryDirectory(
                prefix="blindspot-suite-", ignore_cleanup_errors=True
            ) as folder:
                reports = [Path(folder, f"part{i}.xml") for i in range(len(parts))]
                processes = [self._spawn(p, r) for p, r in zip(parts, reports, strict=True)]
                waiting = dict(enumerate(processes))
                while waiting:
                    seconds = time.monotonic() - self._started
                    for i, process in list(waiting.items()):
                        late = seconds > self._timeout_s
                        if late:
                            process.kill()
                            process.wait()
                        elif process.poll() is None:
                            continue
                        del waiting[i]
                        if late:
                            problem = f"stopped after {self._timeout_s:g} s"
                            result = replace(parts[i], status="DID NOT COMPLETE", problem=problem)
                        else:
                            result = read_report(parts[i], reports[i], process.returncode)
                        results[i] = replace(result, seconds=seconds)
                        with self._lock:
                            self._state = replace(self._state, parts=tuple(results))
                    time.sleep(0.05)
        except Exception as exc:
            problem = f"could not run the tests ({type(exc).__name__})"
            results = [
                replace(r, status="DID NOT COMPLETE", problem=problem)
                if r.status == "RUNNING"
                else r
                for r in results
            ]
        finally:
            self._stop_processes()
        final = tuple(results)
        with self._lock:
            self._state = SuiteState(
                overall_status(final), final, time.monotonic() - self._started, time.time()
            )

    def _spawn(self, part: PartResult, report: Path) -> subprocess.Popen:
        # Options from the caller's environment could silently leave tests out.
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
        command = [sys.executable, "-m", "pytest", *part.files]
        command += ["-q", "-p", "no:cacheprovider", f"--junitxml={report}"]
        with self._lock:
            if self._closed:
                raise RuntimeError("the dashboard is closing")
            process = subprocess.Popen(
                command,
                cwd=self._root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._processes.append(process)
        return process

    def _stop_processes(self) -> None:
        with self._lock:
            processes, self._processes = self._processes, []
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()

    def close(self) -> None:
        """Kill a running suite and wait for it."""
        with self._lock:
            self._closed = True
            thread = self._thread
        self._stop_processes()
        if thread is not None:
            thread.join(timeout=10)
