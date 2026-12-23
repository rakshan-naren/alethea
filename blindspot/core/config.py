"""Single seeded RNG source and logging setup.

All BlindSpot code that needs randomness MUST draw from the shared
``numpy.random.Generator`` exposed by :func:`get_rng` instead of touching
the global ``numpy.random`` module state. This guarantees that two runs
seeded identically produce bit-identical sequences of draws, which later
layers (e.g. reproducing a simulated trial run) depend on.
"""

from __future__ import annotations

import logging

import numpy as np

# Default seed. 42 is an arbitrary but conventional choice ("the answer to
# everything") -- any fixed constant would do; what matters is that it is
# fixed and documented so reproducibility is guaranteed by default.
DEFAULT_SEED = 42

_LOGGER_NAME = "blindspot"


class Config:
    """Holds the single shared RNG instance for the process."""

    def __init__(self, seed: int = DEFAULT_SEED) -> None:
        self.seed = seed
        self._rng = np.random.default_rng(seed)

    @property
    def rng(self) -> np.random.Generator:
        return self._rng

    def reseed(self, seed: int) -> None:
        self.seed = seed
        self._rng = np.random.default_rng(seed)


_config = Config()


def get_rng() -> np.random.Generator:
    """Return the single shared RNG instance."""
    return _config.rng


def set_seed(seed: int) -> None:
    """Reseed the single shared RNG instance.

    After calling this, :func:`get_rng` returns a generator reseeded from
    ``seed``; two calls with the same seed produce bit-identical draws.
    """
    _config.reseed(seed)


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure console logging for the ``blindspot`` logger tree.

    Idempotent: calling this more than once does not add duplicate
    handlers to the logger.
    """
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(level)

    if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    logger.propagate = False
    return logger
