"""What the key metrics and the wider evidence share."""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from blindspot.core.config import DEFAULT_SEED
from blindspot.metrics.model import Companion, Label, Value, label_of

CALIBRATION_SEED = DEFAULT_SEED  # as in Layers 7 and 8

# H = a * (noise / drift per trial) ** b
MEASURED_LAW = (4.31, 0.555)  # Layer 7, witness_results.md
DOSSIER_LAW = (3.8, 0.59)
LAW_MARGIN = 0.10

# No robot was used, or only the demo's simulated arm, which `run_act` makes by itself.
LABEL = label_of(None)


def law(a_and_b: tuple[float, float], sigma_mm: float, rho_mm: float) -> float:
    a, b = a_and_b
    return a * (sigma_mm / rho_mm) ** b


def share_of(count: int, of: int) -> float | None:
    return count / of if of else None


def mean_of(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


@dataclass(frozen=True)
class Maker:
    """Makes companions with the same seed and label."""

    seed: int
    label: Label = LABEL

    def __call__(
        self, name: str, value: Value, unit: str, size: int, what: str, note: str = ""
    ) -> Companion:
        return Companion(name, value, unit, size, f"{size} {what}{note}", self.seed, self.label)
