"""Checks with synthetic scores only. No model identity may affect the weights."""

import math
from datetime import UTC, datetime, timedelta

import pytest

from amo import dynamic_evidence as de
from amo import live_audit as trial
from amo.multiturn import distribution, winner


def dist(first=0.0, second=0.0):
    scores = {f"m{i}": 0.0 for i in range(34)}
    scores.update(m0=first, m1=second)
    return distribution(scores)


def test_three_turn_influence_bound_in_both_directions():
    old = dist(12)
    near = dist(0, math.log(3))
    strong = dist(0, math.log(4.01))
    out, _ = de.evaluate(near, [old, old])
    assert len(out) == 34 and winner(out) == "m0"
    assert out["m0"] / out["m1"] == pytest.approx(4 / 3)
    out, _ = de.evaluate(strong, [old, old])
    assert winner(out) == "m1"
    assert sum(out.values()) == pytest.approx(1)
    assert out["m1"] / out["m0"] == pytest.approx(4.01 / 4)
    swapped = {k: f"other-{33 - i}" for i, k in enumerate(strong)}

    def rename(row):
        return {swapped[k]: row[k] for k in reversed(row)}

    result, _ = de.evaluate(rename(strong), [rename(old), rename(old)])
    assert result == pytest.approx(rename(out))


def test_change_sensitive_to_both_turns_and_uses_natural_units():
    old = dict.fromkeys(dist(), 0.0) | {"m1": 1.0}
    new = dict.fromkeys(dist(), 0.0) | {"m0": 1.0}
    _, changed = de.evaluate(new, [old, old])
    _, same = de.evaluate(new, [old, new])
    assert changed == pytest.approx(math.log(2)) and changed > de.SHIFT_CUTOFF
    assert same == 0
    assert de.evaluate(new, [old]) is None
    assert de.evaluate(new, [dict(old, strange=0), old]) is None
    assert de.evaluate(new, [dict(old, m1=0.95), old]) is None
    assert de.evaluate(new, [dict(old, m1=float("nan")), old]) is None
    assert de.evaluate({"only": 1}, [{"only": 1}] * 2) is None


def test_bounded_trial_refuses_blended_expired_and_foreign_scores():
    reference = trial.codex_calibration.REFERENCE
    cat = {"id": reference}
    ev = {"ranking": trial.UNIFORM_RANKING, "id": reference, "auxiliary": [1.0] * 34}
    features = {"language": "zh", "catalog_evidence": ev}
    start = datetime.now(UTC)
    prior = [
        (dist(8), ev, 150, start - timedelta(minutes=1)),
        (dist(9), ev, 180, start - timedelta(minutes=3)),
    ]

    def test(data=features, rows=prior, when=start, catalog=cat):
        return trial._bounded_check(catalog, data, dist(0, 9), rows, when.isoformat())

    assert test() == {"top": "m1", "version": de.VERSION, "zh": True, "shift": True}
    assert not test(rows=prior[:1])
    assert not test(when=start + timedelta(minutes=31))
    assert not test(catalog={"id": "other"})
    assert not test(data=features | {"catalog_evidence": dict(ev, reader=[1])})
    assert not test(
        rows=[
            prior[0],
            (dist(8), dict(ev, ranking="old"), 100, start - timedelta(minutes=2)),
        ]
    )
