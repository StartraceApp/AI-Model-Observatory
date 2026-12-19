"""A single extreme score or duplicate task must not trigger a sibling alert."""

import pytest

from amo.fingerprint_trend import ASTRA, NEXT, SOL, trend


def sequence(target=SOL, exceptions=(2, 5, 7), favorable=(0.49, 0.18)):
    other = ASTRA if target == SOL else SOL
    rows = []
    for i in range(12):
        alt, actual = (0.22, 0.45) if i in exceptions else favorable
        scores = {other: alt, target: actual, NEXT: 0.09, "other": 0.91 - alt - actual}
        rows.append(
            {
                "style": {"id": "locked", "values": [i, 1.0, 7.0, 10.0]},
                "score": {"shares": scores, "version": "fixed"},
                "row": {"id": str(i), "family": str(i), "turn": str(i)},
                "basis": "requested",
                "name": target,
            }
        )
    return rows


@pytest.mark.parametrize("target,other", [(SOL, ASTRA), (ASTRA, SOL)])
def test_sustained_sibling_evidence(target, other):
    turns = sequence(target)
    assert not trend(turns[:11])
    details, refs = trend(turns)
    assert details["requested"] == target and details["candidate"] == other
    assert details["support_n"] == 9 and details["reference_n"] == 12
    assert refs == [str(i) for i in reversed(range(12))]
    turns[0]["row"] = None
    assert trend(turns) == (details, refs[:-1])


def test_sibling_evidence_is_bounded():
    assert not trend(sequence(exceptions=(2, 4, 5, 7)))
    assert not trend(sequence(exceptions=(0, 3, 5)))
    assert not trend(sequence(favorable=(0.18, 0.02)))
    weak = sequence(favorable=(0.34, 0.33))
    weak[0]["score"]["shares"] = {ASTRA: 0.91, SOL: 0.0, NEXT: 0.09, "other": 0.0}
    assert not trend(weak)
    repeated = sequence()
    repeated[-1]["row"]["family"] = repeated[0]["row"]["family"]
    assert not trend(repeated)
    repeated = sequence()
    repeated[-1]["score"]["version"] = "other"
    assert not trend(repeated)
