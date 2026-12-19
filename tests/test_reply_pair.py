"""Synthetic tests for the optional Sol/Astra split within a three-way reranker."""

import json
import math

import pytest

from amo import reply_ensemble as ensemble
from amo import reply_pair as pair
from amo import reply_terms as terms

LABELS = ["gpt-6.2-astra", "other", "gpt-6.3-astra", "gpt-6.2-sol"]
SOL, ASTRA = 3, 0
TEXT = "Each morning the workshop opens with a short drawing exercise. " * 6


def _shape():
    # Frozen v1 schema: 99 behavioral columns, log token count, English indicator.
    return {
        "version": 1,
        "center": [0.0] * 101,
        "scale": [1.0] * 101,
        "weight": [1.0] + [0.0] * 100,
        "threshold": 0.25,
    }


@pytest.fixture
def panel(monkeypatch):
    # Fix the unrelated forest scores. All downstream calculations run unmocked.
    monkeypatch.setattr(ensemble, "forest_logits", lambda *_: [0.7, -0.1, 0.4, -0.2])
    key = next(iter(terms.term_counts(TEXT)))
    base = {
        "labels": LABELS,
        "ensemble": {
            "forest": {},
            "forest_temperature": 2.0,
            "weights": [1.2, 0.8],
            "terms": {"bias": [0.0] * 4, "weights": {key: [1, 0.4, 0.2, -0.1, 0.1]}},
        },
    }
    trio = {
        "indices": [2, ASTRA, SOL],
        "blend": 0.6,
        "terms": {"bias": [0.0] * 3, "weights": {key: [1, 0.5, -0.3, 0.2]}},
    }
    split = {
        "indices": [SOL, ASTRA],
        "heads": [
            {"mode": "binary", "weights": {key: [2, -2]}, "weight": 0.5, "bias": 0.25}
        ],
        "shape": _shape(),
        "base_weight": 0.25,
        "lexical_weight": 1.5,
        "shape_weight": 0.5,
    }
    return base, trio, split


def _live(artifact):
    f = {"language": "en", "usable_tokens": 54, "behavior": {"log_chars": 4.0}}
    terms.attach_term_scores(f, TEXT, artifact)
    return f


@pytest.mark.parametrize("margin", [-1e4, -0.7, 0.0, 2.5, 1e4])
def test_stable_pair_log_mass_and_no_mutation(margin):
    original = [999.0, -1.0, 1002.0, 1000.0]
    after = pair.replace_margin(original, [SOL, ASTRA], margin)
    assert original == [999.0, -1.0, 1002.0, 1000.0]
    assert after[1:3] == original[1:3]
    assert after[SOL] - after[ASTRA] == pytest.approx(margin)
    assert all(map(math.isfinite, after))
    assert math.fsum(math.exp(after[i] - 1000) for i in (SOL, ASTRA)) == pytest.approx(
        1 + math.exp(-1)
    )


@pytest.mark.parametrize(
    ("mode", "freq"), [("binary", 1), ("sqrt", 3), ("rate", 6), ("tf", 1 + math.log(9))]
)
def test_weighted_normalized_lexical_heads(mode, freq):
    head = {
        "mode": mode,
        "weights": {"a": [2, 3], "b": [1, -2]},
        "weight": 0.5,
        "bias": 1,
    }
    model = {"heads": [head, head | {"weight": -0.25}]}
    expected = 0.25 * (1 + (6 * freq - 2) / math.hypot(2 * freq, 1))
    assert pair.lexical_margin(model, {"a": 9, "b": 1, "unused": 8}) == pytest.approx(
        expected
    )
    assert pair.lexical_margin(model, {"unused": 8}) == 0


def test_shape_transform_clipping_and_fixed_column_order():
    model = _shape()
    model["weight"][-2:] = [2, -1]
    model["center"][0] = 1.0
    model["scale"][0] = 2.0
    f = {
        "behavior": {"log_chars": 100, "unknown": 35},
        "usable_tokens": 54,
        "language": "en",
    }
    expected = 3 + 2 * math.sqrt(math.log(55)) - 1 - 0.25
    assert pair.shape_margin(model, f) == pytest.approx(expected)
    assert pair.shape_margin(model, f | {"language": "zh"}) == pytest.approx(
        expected + 1
    )


def test_attached_evidence_and_conditional_shares_in_all_three_views(panel):
    base, trio, split = panel
    old = terms.bind_reranker(base, trio)
    new = terms.bind_reranker(base, trio | {"pair": split})
    before, after = _live(old), _live(new)
    evidence = after["style_evidence"]
    assert set(evidence) == {"id", "values", "trio", "pair"}
    assert evidence["pair"] == pytest.approx(-0.875)
    assert evidence["id"] != before["style_evidence"]["id"]
    assert "pair" not in before["style_evidence"]
    assert not set(terms.term_counts(TEXT)) & set(json.dumps(after).split('"'))
    e = new["ensemble"]
    z = ensemble.decisions(old["ensemble"], before)
    scored = ensemble.decisions(e, json.loads(json.dumps(after)))
    shape = 0.5 * (math.sqrt(4) - 0.25)
    word = 1.5 * -0.875 + 0.25 * (z[SOL] - z[ASTRA])
    assert scored[SOL] - scored[ASTRA] == pytest.approx(shape + word)
    a = [ensemble.explain_score(old["ensemble"], before, i) for i in range(4)]
    b = [ensemble.explain_score(e, after, i) for i in range(4)]
    for view, margin in (
        ("share", shape + word),
        ("structure_only", shape),
        ("wording_only", word),
    ):
        assert math.log(b[SOL][view] / b[ASTRA][view]) == pytest.approx(margin)
        assert b[SOL][view] + b[ASTRA][view] == pytest.approx(
            a[SOL][view] + a[ASTRA][view]
        )
        for i in (1, 2):
            assert b[i][view] == pytest.approx(a[i][view])
    for c in b:
        assert c["baseline"] + c["structure"] + c["wording"] == pytest.approx(
            c["share"]
        )


def test_no_pair_and_invalid_scalar_or_shape_keep_three_way_result(panel):
    base, trio, split = panel
    old = terms.bind_reranker(base, trio)
    new = terms.bind_reranker(base, trio | {"pair": split})
    f = _live(new)
    e = new["ensemble"]
    expected = ensemble.decisions(old["ensemble"], _live(old))
    assert ensemble.decisions(e, f) != expected
    evidence = f["style_evidence"].copy()
    evidence.pop("pair")
    for change in (
        {},
        {"pair": True},
        {"pair": "0"},
        {"pair": math.inf},
        {"pair": math.nan},
    ):
        sample = f | {"style_evidence": evidence | change}
        assert ensemble.decisions(e, sample) == expected
    for change in ({"scale": [0] * 101}, {"weight": []}, {"version": -1}):
        bad = split | {"shape": split["shape"] | change}
        assert pair.apply_pair(bad, f, expected, expected, expected) == (expected,) * 3
    assert ensemble.decisions(e, f | {"behavior": {"digits": math.nan}}) == expected
    assert ensemble.decisions(e, _live(old)) == ensemble.decisions(e, {})


def test_bad_head_missing_model_and_wrong_label_order(panel):
    base, trio, split = panel
    with pytest.raises(ValueError):
        terms.bind_reranker(base, trio | {"pair": split | {"indices": [ASTRA, SOL]}})
    bad = split | {"heads": [split["heads"][0] | {"mode": "unknown"}]}
    artifact = terms.bind_reranker(base, trio | {"pair": bad})
    f = _live(artifact)
    assert set(f["style_evidence"]) == {"id", "values", "trio"}
    old = terms.bind_reranker(base, trio)
    assert ensemble.decisions(artifact["ensemble"], f) == ensemble.decisions(
        old["ensemble"], _live(old)
    )
    assert "style_evidence" not in _live(None)


@pytest.mark.parametrize("indices", [[3, False], [3.0, 0], [-1, 0], [4, 0], [0, 0]])
def test_invalid_pair_indices_cannot_bind_or_change_scores(panel, indices):
    base, trio, split = panel
    invalid = split | {"indices": indices}
    with pytest.raises(ValueError):
        terms.bind_reranker(base, trio | {"pair": invalid})
    logits = [1, 2, 3, 4]
    with pytest.raises(ValueError):
        pair.replace_margin(logits, indices, 1.0)
    f = _live(terms.bind_reranker(base, trio | {"pair": split}))
    assert pair.apply_pair(invalid, f, logits, logits, logits) == (logits,) * 3


def test_pair_cannot_bypass_missing_or_invalid_trio(panel):
    base, trio, split = panel
    artifact = terms.bind_reranker(base, trio | {"pair": split})
    f = _live(artifact)
    e = artifact["ensemble"]
    evidence = f["style_evidence"]
    expected = ensemble.decisions(e, f | {"style_evidence": evidence | {"trio": None}})
    assert ensemble.decisions(e, f) != expected
    for value in ([], [0, 1], [True, 1, 2], [1, 0, math.inf], [0, math.nan, 1]):
        sample = f | {"style_evidence": evidence | {"trio": value}}
        assert ensemble.decisions(e, sample) == expected
