"""Invariants for the experimental ranker. Only synthetic scores are used."""

import numpy as np
import pytest

from experiments.kernel_rank import KernelRank, fit

NAMES = tuple(f"candidate-{i:02d}" for i in range(34))


def controls():
    rng = np.random.default_rng(221)
    y = np.tile(np.arange(34), 4)
    # The strongest score consistently points to the next class.
    x = np.eye(34)[(y + 1) % 34] + rng.normal(0, 0.03, (len(y), 34))
    n = rng.integers(32, 300, len(y))
    return x, n, y


def test_fit_does_not_depend_on_catalog_positions_or_common_offset():
    x, n, y = controls()
    model = fit(NAMES, x, n, y)
    result = model.predict(NAMES, x, n)
    assert np.any(result.argmax(axis=1) != x.argmax(axis=1))
    assert np.isfinite(result).all()
    shifted = model.predict(NAMES, x + 8.5, n)
    np.testing.assert_allclose(shifted, result + 8.5)
    one = model.predict(NAMES, x[:1], n[:1])
    np.testing.assert_allclose(one, result[:1])
    perm = np.random.default_rng(29).permutation(34)
    other = fit(NAMES, x[:, perm], n, np.argsort(perm)[y])
    np.testing.assert_allclose(
        other.predict(NAMES, x[:, perm], n), result[:, perm], atol=1e-10
    )
    with pytest.raises(ValueError, match="order"):
        model.predict(NAMES[::-1], x, n)


@pytest.mark.parametrize("veto", (0, 1, 2))
def test_no_change_when_one_penalty_disagrees(veto):
    x, n, y = controls()
    model = fit(NAMES, x, n, y)
    weakened = model.weights.copy()
    weakened[veto] = 0
    guarded = KernelRank(NAMES, model.anchors, model.gamma, weakened)
    np.testing.assert_array_equal(guarded.predict(NAMES, x, n), x)


def test_missing_or_invalid_features_do_not_create_a_rank():
    x, n, y = controls()
    with pytest.raises(ValueError, match="Missing"):
        fit(NAMES, x[y != 2], n[y != 2], y[y != 2])
    with pytest.raises(ValueError, match="Degenerate"):
        fit(NAMES, np.zeros_like(x), np.ones_like(n), y)
    with pytest.raises(ValueError, match="length"):
        fit(NAMES, x, np.full(len(n), np.nan), y)
    with pytest.raises(ValueError, match="length"):
        fit(NAMES, x, n[:-1], y)
    with pytest.raises(ValueError, match="catalog"):
        fit(NAMES[:-1], x, n, y)
    x[1, 2] = np.inf
    with pytest.raises(ValueError, match="finite"):
        fit(NAMES, x, n, y)
