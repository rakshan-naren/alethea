"""What a metric is, how a value gets its label, and how the result files are written.

A value is labelled "real arm" only if `label_of` finds a `PiperBackend` that uses the real SDK.
The label is worked out from the object that was used. No option or argument sets it.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from blindspot.drivers.base import is_finite_number
from blindspot.drivers.piper_backend import PiperBackend, _default_sdk_factory
from blindspot.witness.camera import OpenCvCamera

MET = "met"
MISSED = "MISSED"
NO_DATA = "no data"
NO_TARGET = "no target"
TOO_FEW = "too few to judge"  # there is a value, but the sample is small
VERDICTS = (MET, MISSED, NO_DATA, NO_TARGET, TOO_FEW)

NOT_MEASURED = "not measured"

# Kept from import time, so that replacing the name in the driver later does not count as real.
_REAL_SDK = _default_sdk_factory


class Label(str, Enum):
    SIMULATION = "simulation"
    REAL_ARM = "real arm"


def label_of(robot: object | None, camera: object | None = None) -> Label:
    """Where values measured with this robot and camera come from.

    None stands for a measurement without that part. Anything that is not surely real counts as
    simulation: a subclass, a wrapper, an injected SDK, or a real arm watched by a simulated camera.
    """
    real = type(robot) is PiperBackend and robot._sdk_factory is _REAL_SDK
    if real and camera is not None:
        real = type(camera) is OpenCvCamera and camera._factory is None
    return Label.REAL_ARM if real else Label.SIMULATION


# -- units -------------------------------------------------------------------------------------


def _share(value: float) -> str:
    """A percentage that says 0% or 100% only if it is exactly that."""
    for digits in range(2, 9):
        text = f"{value:.{digits}%}"
        if value in (0, 1) or float(text[:-1]) not in (0, 100):
            break
    return text


SHARE = "share"
PER_TRIAL = "alarms per trial"
TRIALS = "trials"
WHOLE_TRIALS = "trials, a whole number"
FAILURES = "silent failures per run"
CONDITIONS = "conditions"
RUNS = "runs"
COMMANDS = "commands"
NUMBER = "number"
CLASS_MS = "ms, upper limit of a power-of-ten class"
MS = "ms"

_SHOW: dict[str, Callable[[float], str]] = {
    SHARE: _share,
    PER_TRIAL: lambda v: f"{v:.5f} per trial" + (f", 1 in {1 / v:.0f}" if v > 0 else ""),
    TRIALS: lambda v: f"{v:.2f} trials",
    WHOLE_TRIALS: lambda v: "1 trial" if v == 1 else f"{v:.0f} trials",
    FAILURES: lambda v: f"{v:.2f} per run",
    CONDITIONS: lambda v: f"{v:.0f} conditions",
    RUNS: lambda v: f"{v:.0f} runs",
    COMMANDS: lambda v: f"{v:.0f} commands",
    NUMBER: lambda v: f"{v:.4g}",
    CLASS_MS: lambda v: f"under {v:g} ms",
    MS: lambda v: f"{v:.3g} ms",
}

Value = float | tuple[float, float] | None  # two numbers are the ends of an interval


def _check_value(name: str, value: Value, unit: str) -> None:
    if unit not in _SHOW:
        raise ValueError(f"{name}: unknown unit {unit!r}")
    numbers = value if isinstance(value, tuple) else () if value is None else (value,)
    if isinstance(value, tuple) and len(value) != 2:
        raise ValueError(f"{name}: an interval has two ends")
    if not all(is_finite_number(number) for number in numbers):
        raise ValueError(f"{name}: {value!r} is not a finite number; missing data is None")


def _check_common(item: Metric | Companion) -> None:
    if not isinstance(item.label, Label):
        raise ValueError(f"{item.name}: {item.label!r} is not a label")
    if not (item.name.strip() and item.sample.strip()):
        raise ValueError("a value needs a name and a sample")
    _check_value(item.name, item.value, item.unit)
    if type(item.seed) is not int and item.seed is not None:
        raise ValueError(f"{item.name}: the seed must be an integer or None")
    size = item.sample_size
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError(f"{item.name}: {size!r} is not a sample size")


def _shown(value: Value, unit: str, missing: str) -> str:
    if value is None:
        return missing
    show = _SHOW[unit]
    return " to ".join(show(v) for v in value) if isinstance(value, tuple) else show(value)


@dataclass(frozen=True)
class Companion:
    """A value that has to be read together with a metric."""

    name: str
    value: Value
    unit: str
    sample_size: int | None  # None: a formula, worked out without data
    sample: str  # the same in words
    seed: int | None
    label: Label
    missing: str = NO_DATA  # shown if there is no value

    def __post_init__(self) -> None:
        _check_common(self)
        if self.value is not None and self.sample_size == 0:
            raise ValueError(f"{self.name}: a value from no data")

    @property
    def shown(self) -> str:
        return _shown(self.value, self.unit, self.missing)


@dataclass(frozen=True)
class Table:
    """Several values per row, for one metric. Every row is shown with the seed and the label."""

    caption: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    seed: int
    label: Label

    def __post_init__(self) -> None:
        if not isinstance(self.label, Label):
            raise ValueError(f"{self.caption}: {self.label!r} is not a label")
        if not self.rows or any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError(f"{self.caption}: every row needs one cell per column")

    def lines(self) -> list[str]:
        return [
            f"{self.caption}:",
            "",
            _row(*self.columns, "Seed", "Label"),
            "|" + "---|" * (len(self.columns) + 2),
            *(_row(*row, self.seed, self.label.value) for row in self.rows),
        ]


@dataclass(frozen=True)
class Metric:
    """One key metric. `undetected` counts the runs in which nothing was ever noticed.

    Such a run has no number. So with one of them the value is None and the target is missed.
    """

    key: str
    name: str
    definition: str
    value: float | None
    unit: str
    target: str
    verdict: str
    sample_size: int
    sample: str
    seed: int
    label: Label
    companions: tuple[Companion, ...] = ()
    limits: tuple[str, ...] = ()
    undetected: int = 0
    missing: str = NO_DATA
    finding: str = ""  # what the values say, in words made from them
    tables: tuple[Table, ...] = ()
    details: tuple[Mapping[str, Any], ...] = ()  # every row of the data, for the JSON file only

    def __post_init__(self) -> None:
        _check_common(self)
        if isinstance(self.value, tuple) or self.sample_size is None or self.seed is None:
            raise ValueError(f"{self.key}: a metric needs one value, a sample size and a seed")
        if not (self.key.strip() and self.definition.strip() and self.target.strip()):
            raise ValueError(f"{self.key}: a metric needs a key, a definition and a target")
        if self.verdict not in VERDICTS:
            raise ValueError(f"{self.key}: unknown verdict {self.verdict!r}")
        if type(self.undetected) is not int or not 0 <= self.undetected <= self.sample_size:
            raise ValueError(f"{self.key}: {self.undetected!r} runs without detection")
        if self.undetected and (self.value is not None or self.verdict != MISSED):
            raise ValueError(f"{self.key}: runs without detection must count as a missed target")
        if not self.undetected and (self.value is None) != (self.verdict == NO_DATA):
            raise ValueError(f"{self.key}: 'no data' goes with a missing value, and only with it")
        if self.value is not None and self.sample_size == 0:
            raise ValueError(f"{self.key}: a value from no data")

    @property
    def shown(self) -> str:
        if self.undetected:
            return f"never noticed in {self.undetected} of {self.sample_size} runs"
        return _shown(self.value, self.unit, self.missing)


def judge(value: float | None, met: Callable[[float], bool], undetected: int = 0) -> str:
    """The verdict on a value that has a target."""
    if undetected:
        return MISSED
    if value is None:
        return NO_DATA
    return MET if met(value) else MISSED


# -- files -------------------------------------------------------------------------------------


def _plain(item: Metric | Companion) -> dict[str, Any]:
    value = list(item.value) if isinstance(item.value, tuple) else item.value
    common = {
        "name": item.name,
        "value": value,
        "unit": item.unit,
        "shown": item.shown,
        "sample_size": item.sample_size,
        "sample": item.sample,
        "seed": item.seed,
        "label": item.label.value,
    }
    if isinstance(item, Companion):
        return common
    more: dict[str, Any] = {}
    if item.finding:
        more["finding"] = item.finding
    if item.details:
        more["details"] = [dict(row) for row in item.details]
    return {
        "key": item.key,
        **common,
        "definition": item.definition,
        "target": item.target,
        "verdict": item.verdict,
        "runs_never_noticed": item.undetected,
        "companions": [_plain(companion) for companion in item.companions],
        "limits": list(item.limits),
        **more,
    }


@dataclass(frozen=True)
class Report:
    """Everything one command measured."""

    title: str
    notes: tuple[str, ...]  # what a reader must know first
    metrics: tuple[Metric, ...]
    setup: Mapping[str, Any]
    differs_between_runs: Mapping[str, Any] = field(default_factory=dict)
    wider: Report | None = None  # later measurements; they come after everything else

    def __post_init__(self) -> None:
        keys = [metric.key for metric in self.metrics]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("a report needs metrics with different keys")

    @property
    def labels(self) -> set[Label]:
        values = [*self.metrics, *(c for metric in self.metrics for c in metric.companions)]
        labels = {value.label for value in values}
        labels |= {table.label for metric in self.metrics for table in metric.tables}
        return labels | (self.wider.labels if self.wider is not None else set())

    def _data(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "title": self.title,
            "notes": list(self.notes),
            "metrics": [_plain(metric) for metric in self.metrics],
            "setup": dict(self.setup),
        }
        if self.differs_between_runs:
            data["differs_between_runs"] = dict(self.differs_between_runs)
        if self.wider is not None:
            data["wider_evidence"] = self.wider._data()
        return data

    def to_json(self) -> str:
        return json.dumps(self._data(), indent=2, ensure_ascii=False, allow_nan=False) + "\n"

    def to_markdown(self) -> str:
        lines = [f"# {self.title}", ""]
        lines += [f"- {note}" for note in self.notes]
        lines += [
            "",
            "| Metric | Value | Target | Verdict | Sample | Seed | Label |",
            "|---|---|---|---|---|---|---|",
        ]
        for m in self.metrics:
            verdict = f"**{m.verdict}**" if m.verdict == MISSED else m.verdict
            lines.append(
                _row(m.name, f"**{m.shown}**", m.target, verdict, m.sample, m.seed, m.label.value)
            )
        for m in self.metrics:
            lines += ["", f"## {m.name}", "", f"**What it is:** {m.definition}", ""]
            if m.finding:
                lines += [f"**What was found:** {m.finding}", ""]
            if m.companions:
                lines += [
                    "| Read together with it | Value | Sample | Seed | Label |",
                    "|---|---|---|---|---|",
                ]
                lines += [
                    _row(c.name, c.shown, c.sample, _seed(c.seed), c.label.value)
                    for c in m.companions
                ]
                lines.append("")
            for table in m.tables:
                lines += [*table.lines(), ""]
            if m.limits:
                lines += ["**Limits:**", ""]
                lines += [f"- {limit}" for limit in m.limits]
            while not lines[-1]:
                lines.pop()
        text = "\n".join(lines) + "\n"
        return text if self.wider is None else f"{text}\n{self.wider.to_markdown()}"


def _seed(seed: int | None) -> str:
    return "none" if seed is None else str(seed)


def _row(*cells: object) -> str:
    return "| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells) + " |"


def publish(out: Path, files: Sequence[tuple[str, str]]) -> None:
    """Write all files or none, as far as a file system allows.

    All are written in full beside `out` first. Then the last one, which people read, is removed,
    and the new ones are moved into place with that one at the end. So whatever goes wrong, the
    last file is never there together with files of another run.
    """
    out.mkdir(parents=True, exist_ok=True)
    for name, _ in files:
        if (out / name).is_dir():
            raise IsADirectoryError(f"{name} is a folder; move it away")
    last = files[-1][0]
    with tempfile.TemporaryDirectory(prefix=".blindspot-metrics-", dir=out) as folder:
        for name, text in files:
            (Path(folder) / name).write_text(text, encoding="utf-8", newline="\n")
        (out / last).unlink(missing_ok=True)
        for name, _ in files:
            os.replace(Path(folder) / name, out / name)
