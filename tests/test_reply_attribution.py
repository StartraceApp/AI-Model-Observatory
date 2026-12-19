import math

import pytest

from amo import reply_ensemble as scoring

VOTES = [0.0, 0.6, 0.3, 0.1]


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(scoring, "predict_forest", lambda forest, features: VOTES)
    return {
        "forest": {"trees": [None] * 300},
        "terms": {"id": "terms-v2"},
        "weights": [2.0, 0.5],
        "forest_temperature": 3.0,
    }


def shares(logits):
    weights = [math.exp(x) for x in logits]
    return [w / sum(weights) for w in weights]


def test_averages_both_orders_with_deployed_weights(model):
    values = [30.0, -2.0, -4.0, 1.0]
    features = {"style_evidence": {"id": "terms-v2", "values": values}}
    tree = [2 * math.log(v + 0.5 / 300) for v in VOTES]
    words = [0.5 * v for v in values]
    total = [x + y for x, y in zip(tree, words, strict=True)]
    assert scoring.decisions(model, features) == total
    for i, share in enumerate(shares(total)):
        s, w = shares(tree)[i], shares(words)[i]
        result = scoring.explain_score(model, features, i)
        assert result == pytest.approx(
            {
                "classes": 4,
                "baseline": 0.25,
                "structure_only": s,
                "wording_only": w,
                "share": share,
                "structure": ((s - 0.25) + (share - w)) / 2,
                "wording": ((w - 0.25) + (share - s)) / 2,
            }
        )
        reconstructed = result["baseline"] + result["structure"] + result["wording"]
        assert reconstructed == pytest.approx(share)
    assert scoring.explain_score(model, features, 0)["structure"] < 0
    assert scoring.explain_score(model, features, 1)["wording"] < 0


@pytest.mark.parametrize(
    "evidence",
    [
        None,
        {"id": "old-model", "values": [4, 3, 2, 1]},
        {"id": "terms-v2", "values": [1, 2]},
        {"id": "terms-v2", "values": [1, 2, 3, float("nan")]},
    ],
)
def test_missing_or_incompatible_words_use_temperature(model, evidence):
    features = {"style_evidence": evidence} if evidence else {}
    expected = [math.log(v + 0.5 / 300) / 3 for v in VOTES]
    assert scoring.decisions(model, features) == expected
    result = scoring.explain_score(model, features, 0)
    assert result["wording"] is result["wording_only"] is None
    assert (
        result["share"]
        == result["structure_only"]
        == pytest.approx(shares(expected)[0])
    )
    assert result["structure"] == pytest.approx(result["share"] - 0.25)


def test_extreme_values_and_unavailable_scores(model, monkeypatch):
    features = {"style_evidence": {"id": "terms-v2", "values": [1e6, -1e6, 0, 0]}}
    assert scoring.explain_score(model, features, 0)["share"] == 1
    assert scoring.explain_score(model, features, 1)["share"] == 0
    for index in (-1, 4, True, None):
        assert scoring.explain_score(model, features, index) is None
    assert scoring.explain_score(model | {"forest_temperature": 0}, {}, 0) is None
    monkeypatch.setattr(scoring, "predict_forest", lambda forest, features: None)
    assert scoring.decisions(model, features) is None
    assert scoring.explain_score(model, features, 0) is None
