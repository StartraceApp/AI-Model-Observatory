"""Isolation and invariants of the offline, matched-response experiment."""

from dataclasses import replace

import numpy as np
import pytest

from experiments import reader_contrast as rc


def controls():
    rng = np.random.default_rng(67528)
    k = rc.SIZE
    labels = [f"m{i:02}" for i in range(k)]
    y = np.tile(np.arange(k), 3)
    x = rng.normal(size=(len(y), k))
    h = rng.normal(size=(len(y), rc.HIDDEN))
    groups = np.repeat(["a", "b", "c"], k)
    return labels, x, h, y, groups


def test_matched_targets_remove_prompt_component():
    _, _, _, y, cells = controls()
    use = np.arange(len(y)) < 39
    t = rc._targets(y[use], cells[use])
    np.testing.assert_allclose(t[:34].sum(0), 0.0, atol=1e-12)
    np.testing.assert_allclose(t[34:].sum(0), 0.0, atol=1e-12)
    np.testing.assert_equal(t[34:, 5:], 0.0)


def test_single_row_inference_is_offset_and_batch_invariant():
    labels, x, h, y, cells = controls()
    head = rc.fit(labels, x, h, y, cells)
    before = x.copy()
    z = head.predict(labels, x, h)
    assert z.shape == x.shape and np.any(z != before)
    one = head.predict(labels, x[2:3] + 3, h[2:3])
    np.testing.assert_allclose(one - 3, z[2:3], atol=1e-10)
    np.testing.assert_array_equal(x, before)
    np.testing.assert_array_equal(
        z.argmax(1), head.predict(labels, x[::-1], h[::-1])[::-1].argmax(1)
    )


def test_catalog_permutation_treats_every_model_equally():
    labels, x, h, y, cells = controls()
    a = rc.fit(labels, x, h, y, cells).predict(labels, x, h)
    b = rc.fit(labels, x[:, ::-1], h, rc.SIZE - 1 - y, cells)
    np.testing.assert_allclose(a, b.predict(labels, x[:, ::-1], h)[:, ::-1], atol=1e-10)


def test_small_or_narrower_reversals_do_not_change_a_winner():
    x = np.array([[1.0, 0.0], [0.1, 0.0], [0.1, 0.0]])
    d = np.array([[0.0, 1.8], [0.0, 0.4], [0.0, 0.7]])
    z = rc._confirm(x, d)
    np.testing.assert_equal(z[:2], x[:2])
    np.testing.assert_equal(z[-1], x[-1] + d[-1])


def test_invalid_or_unmatched_data_fail_closed():
    labels, x, h, y, cells = controls()
    head = rc.fit(labels, x, h, y, cells)
    for invalid in [np.zeros_like(y), np.arange(len(y)), [" "] * len(y), cells[:-1]]:
        with pytest.raises(ValueError):
            rc.fit(labels, x, h, y, invalid)
    with pytest.raises(ValueError):
        rc.fit(labels, x, h, y.clip(1), cells)
    with pytest.raises(ValueError):
        head.predict(labels[::-1], x, h)
    with pytest.raises(ValueError):
        head.predict(labels, x, h[:, :-1])
    with pytest.raises(ValueError):
        head.predict(labels, x * np.nan, h)
    with pytest.raises(ValueError):
        replace(head, weights=head.weights * np.nan)
    with pytest.raises(ValueError):
        replace(head, scale=-head.scale)
    with pytest.raises(ValueError):
        rc.fit(labels, np.zeros_like(x), np.zeros_like(h), y, cells)
