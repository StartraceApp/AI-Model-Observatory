import numpy as np
import pytest

from experiments.conditional_shift import SIZE, fit
from experiments.shift_windows import WIDTH, permutation_tail


def test_no_rival_selected_after_seeing_the_answer():
    labels = [f"m{i:02d}" for i in range(SIZE)]
    y = np.arange(SIZE)
    bank = fit(labels, np.eye(SIZE), y, np.zeros(SIZE, dtype=bool))
    base = np.zeros((WIDTH, 3, SIZE))
    base[:, :, 0] = 1
    for rival in (1, 17, 33):
        current = np.zeros_like(base)
        current[:, :, rival] = 1
        assert permutation_tail(
            bank, labels, base, current, labels[0]
        ) == pytest.approx(1 / 3432)
        assert permutation_tail(bank, labels, current, base, labels[0]) == 1
    assert permutation_tail(bank, labels, base, base, labels[0]) == 1
    assert permutation_tail(bank, labels, base, base + 100, labels[0]) == 1
    with pytest.raises(ValueError):
        permutation_tail(bank, labels, base, base[:5], labels[0])
    with pytest.raises(ValueError):
        permutation_tail(bank, labels, base, base, "unexpected")


def test_permutation_uses_tasks_and_preserves_all_turns_and_correlations():
    labels = [f"m{i:02d}" for i in range(SIZE)]
    y = np.arange(SIZE)
    bank = fit(labels, np.eye(SIZE), y, np.zeros(SIZE, dtype=bool))
    a, b = np.random.default_rng(101).normal(size=(2, WIDTH, 3, SIZE))
    v = permutation_tail(bank, labels, a, b, labels[7])
    assert v == permutation_tail(bank, labels, a[::-1], b, labels[7])
    assert v == permutation_tail(
        bank, labels, a.repeat(3, 1), b.repeat(3, 1), labels[7]
    )
    assert v == permutation_tail(
        bank, labels, a + np.arange(SIZE), b + np.arange(SIZE), labels[7]
    )
