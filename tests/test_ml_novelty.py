import numpy as np
import pytest

from amo.ml.novelty import NoveltyRank
from experiments.ml.open_sensitivity import grouped


def panel(offset, columns=2):
    x = np.tile(np.arange(20.0)[:, None], (1, columns))
    return (
        np.vstack([x, x + 1]),
        ["a"] * 20 + ["b"] * 20,
        list(range(offset, offset + 20)) * 2,
    )


@pytest.mark.parametrize("method", ["rank", "smooth", "direct"])
def test_recalibration_and_resolution(method):
    n = 1 if method == "direct" else 2
    detector = NoveltyRank.fit(["a", "b"], panel(0, n), panel(20, n), method)
    assert detector.minimum_p == 1 / 21
    assert detector.p_values([[0] * n])[0] == 1
    assert not detector.flag([[20] * n], 0.05)[0]  # tied with or below class b maximum
    assert detector.flag([[22] * n], 0.05)[0]
    with pytest.raises(ValueError, match="unattainable"):
        detector.flag([[99] * n], 0.01)
    with pytest.raises(ValueError, match="finite"):
        detector.p_values([[np.nan] * n])


def test_calibration_guards():
    with pytest.raises(ValueError, match="overlap"):
        NoveltyRank.fit(["a", "b"], panel(0), panel(19))
    x, y, g = panel(0)
    with pytest.raises(ValueError, match="duplicate"):
        NoveltyRank.fit(["a", "b"], (x, y, [0] * len(g)), panel(20))
    with pytest.raises(ValueError, match="classes"):
        NoveltyRank.fit(["a", "novel"], panel(0), panel(20))


def test_paired_panel_order_and_disjoint_blocks():
    rows = [
        {"label": label, "features": {"usable_tokens": 1}}
        for _ in range(8)
        for label in ("a", "b")
    ]
    values = np.arange(16)[:, None]
    x, labels, groups, lengths = grouped(rows, values, 2, start=3)
    assert groups == [3, 5, 3, 5]
    assert labels.tolist() == ["a", "a", "b", "b"]
    assert lengths.tolist() == [2] * 4
    assert x[:, 0].tolist() == [7, 11, 8, 12]
    with pytest.raises(ValueError, match="paired"):
        grouped(rows[:-1], values[:-1], 2)
