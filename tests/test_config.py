import logging

import numpy as np

from blindspot.core.config import DEFAULT_SEED, Config, get_rng, set_seed, setup_logging


def test_same_seed_produces_identical_sequences():
    gen1 = np.random.default_rng(123)
    gen2 = np.random.default_rng(123)
    assert np.array_equal(gen1.random(10), gen2.random(10))


def test_different_seed_produces_different_sequence():
    gen1 = np.random.default_rng(1)
    gen2 = np.random.default_rng(2)
    assert not np.array_equal(gen1.random(10), gen2.random(10))


def test_config_class_same_seed_reproducible():
    c1 = Config(seed=7)
    c2 = Config(seed=7)
    assert np.array_equal(c1.rng.random(10), c2.rng.random(10))


def test_default_seed_is_fixed_constant():
    assert isinstance(DEFAULT_SEED, int)
    c1 = Config()
    c2 = Config()
    assert c1.seed == DEFAULT_SEED
    assert np.array_equal(c1.rng.random(5), c2.rng.random(5))


def test_shared_get_rng_reseed_is_reproducible():
    set_seed(55)
    draw1 = get_rng().random(10)
    set_seed(55)
    draw2 = get_rng().random(10)
    assert np.array_equal(draw1, draw2)
    # restore a known default state for any later tests relying on it
    set_seed(DEFAULT_SEED)


def test_setup_logging_is_idempotent():
    logger_name = "blindspot"
    logger = logging.getLogger(logger_name)
    # Clear any handlers that might exist from prior test runs/imports.
    logger.handlers.clear()

    setup_logging()
    first_count = len(logger.handlers)
    assert first_count >= 1

    setup_logging()
    second_count = len(logger.handlers)
    assert second_count == first_count
