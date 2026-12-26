"""Synthetic controls. No product settings, network, or external model calls."""

import numpy as np
import pytest

from experiments.conditional_shift import SIZE, fit, limits


def bank():
    g = np.random.default_rng(20261224)
    labels = [f"model-{j:02d}" for j in range(SIZE)]
    y = np.arange(12 * SIZE) % SIZE
    values = g.normal(0, 0.3, (len(y), SIZE)) + 2 * np.eye(SIZE)[y]
    flags = np.arange(len(y)) >= 9 * SIZE
    return labels, values, y, flags


def test_shift_checks_all_alternatives_without_modifying_rank_or_using_future_data():
    labels, x, y, flags = bank()
    before = x.copy()
    detector = fit(labels, x, y, flags)
    q = np.arange(SIZE)
    z = np.stack([x[q]] * 2 + [x[(q + 1) % SIZE]] * 4, 1)
    single, cusum = detector.evidence(labels, z, q)
    assert single.shape == cusum.shape == (SIZE, 6)
    assert (cusum[:, -1] > cusum[:, 1]).all()
    assert np.isneginf(detector.log_weight.diagonal()).all()
    assert (np.isfinite(detector.log_weight).sum(1) == SIZE - 1).all()
    np.testing.assert_allclose(np.exp(detector.log_weight).sum(1), 1.0)
    for h in (1, 2, 3, 5):
        a, b = detector.evidence(labels, z[:, :h] + 20, q)
        np.testing.assert_allclose(single[:, :h], a, atol=1e-10)
        np.testing.assert_allclose(cusum[:, :h], b, atol=1e-10)
    np.testing.assert_array_equal(x, before)
    with pytest.raises(ValueError):
        detector.evidence(labels[::-1], z, q)
    with pytest.raises(ValueError):
        detector.evidence(labels, z[:, :, :-1], q)
    with pytest.raises(ValueError):
        detector.evidence(labels, z, q - 1)
    z[4, 0, 3] = np.nan
    with pytest.raises(ValueError):
        detector.evidence(labels, z, q)
    with pytest.raises(ValueError):
        fit(labels, x[y != 1], y[y != 1], flags[y != 1])


def test_path_limit_accounts_for_every_look_and_does_not_fit_to_swaps():
    g = np.random.default_rng(20261224)
    a = np.arange(99) % SIZE
    paths = g.normal(size=(len(a), 13))
    cuts = limits(paths, a)
    assert cuts.shape == (SIZE,)
    assert ((paths > cuts[a, None]).any(1)).sum() <= 5
    np.testing.assert_allclose(limits(paths[:, ::-1], a), cuts)
    with pytest.raises(ValueError):
        limits(paths[:5], a[:5])
    with pytest.raises(ValueError):
        limits(paths, np.full(len(a), SIZE))
