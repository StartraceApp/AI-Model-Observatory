"""Finite-sample checks for the offline open-set study. No public downloads."""

import numpy as np
import pytest

from experiments.ml.open_next import (
    FAMILY_TESTS,
    KNOWN,
    NOVEL,
    PROXY,
    TRANSFER,
    WIDTHS,
    assess,
    blocks,
    decisions,
    plan,
    rate,
    references,
)


def test_source_and_group_isolation():
    assert not set(KNOWN) & set(PROXY)
    assert not (set(KNOWN) | set(PROXY)) & set(NOVEL)
    assert set(TRANSFER.values()) & set(KNOWN) == {"gpt4_0613"}
    assert not set(TRANSFER.values()) & set(PROXY)
    assert FAMILY_TESTS == len(WIDTHS) * 2 * (len(KNOWN) + len(NOVEL) + len(TRANSFER))
    index = [("train", i) for i in range(300)] + [
        ("validation", 300),
        ("validation", 300),
        ("calibration", 301),
        ("test", 302),
    ]
    stages = plan(index)
    assert set(stages["alpaca"]) == {300, 302}
    assert sorted(stages["fit"] + stages["cal"]) == list(range(300))
    with pytest.raises(ValueError, match="crosses"):
        plan(index + [("test", 1)])


def test_disjoint_blocks_and_rare_calibration():
    np.testing.assert_array_equal(blocks(np.arange(11), 5), [2, 7])
    with pytest.raises(ValueError, match="incomplete"):
        blocks([1], 2)
    rows = [{"label": label} for label in KNOWN for _ in range(18)]
    scores = np.zeros((len(rows), len(KNOWN)))
    with pytest.raises(ValueError, match="too few"):
        references(rows, scores, 1)
    rows[0]["label"] = NOVEL[0]
    with pytest.raises(ValueError, match="only known"):
        references(rows, scores, 1)


def test_tail_ties_abstention_and_minimum_length():
    refs = [np.arange(19), np.arange(19)]
    # At 19 calibration scores, an observation strictly beyond all has p=.05.
    pred = decisions(
        refs,
        np.array([[19, 19], [18, 19], [19, 18], [18, 18], [19, 19]]),
        [32, 32, 32, 32, 31],
    )
    np.testing.assert_array_equal(pred, [-1, 0, 1, -2, -2])


def test_zero_events_are_uncertain_and_abstentions_are_counted():
    assert rate(0, 0) is None
    assert 0 < rate(0, 20)["ci95"][1] < 1
    unknown, passed = assess(NOVEL[0], np.array([-1, -2, -2, 0]))
    assert not passed
    assert unknown["unknown_recall"]["rate"] == unknown["false_accept"]["rate"] == 0.25
    assert unknown["decision_coverage"]["rate"] == 0.5
    stats, passed = assess(KNOWN[0], np.array([-2] * 20))
    assert not passed and stats["correct_given_named"] is None
    assert (
        stats["false_unknown"]["upper_simultaneous"] > stats["false_unknown"]["ci95"][1]
    )
