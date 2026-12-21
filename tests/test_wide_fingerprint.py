"""Tiny synthetic controls for the full text catalog. No live AMO store required."""

import json
import math

import pytest

from amo.model_inventory import catalog_ranking
from amo.reply_terms import attach_term_scores, catalog_logits, term_counts

BODY = "Synthetic sunlight reflected from the ceramic tile into the quiet workshop."
KEY = "a" * 64
STYLE = "b" * 64


@pytest.fixture
def artifact(monkeypatch):
    monkeypatch.delenv("AMO_MODEL_ALIASES", raising=False)
    key = next(iter(term_counts(BODY)))
    # The full panel and the specialist have deliberately different label orders.
    names = ["beta", "alpha", "other"]
    return {
        "labels": ["alpha", "beta"],
        "ensemble": {
            "terms": {
                "id": STYLE,
                "bias": [0, 0],
                "weights": {key: [1, 1, -1]},
            },
            "catalog": {
                "id": KEY,
                "labels": names,
                "terms": {
                    "bias": [0.5, -0.5, 0],
                    "weights": {key: [1, 0.5, -0.5, 0]},
                },
                "shape": {
                    "version": 1,
                    "labels": names.copy(),
                    "columns": ["heading", "list"],
                    "center": [1, 1, 0, 0],
                    "scale": [0.25, 0.25, 1, 1],
                    "weights": [[0.5, 0.5, 0, 0], [-1, 0, 1, 0], [0, -1, 0, 1]],
                    "bias": [0.125, -0.25, 0.75],
                },
            },
        },
    }


def features():
    return {"behavior": {"heading": 4}, "language": "en", "usable_tokens": 99}


def test_score_order_normalization_clipping_and_missing_column(artifact):
    cat = artifact["ensemble"]["catalog"]
    counts = term_counts(BODY)
    # Standardized inputs are +3, -3 (missing list), sqrt(log(100)), 1.
    expected = [1.125, math.sqrt(math.log(100)) - 4.25, 4.75]
    assert catalog_logits(cat, counts, features()) == pytest.approx(expected)
    cn = features() | {"language": "zh"}
    assert catalog_logits(cat, counts, cn) == pytest.approx([*expected[:2], 3.75])
    assert catalog_logits(cat, {}, features()) is None


def test_legacy_catalog_needs_no_structural_input(artifact):
    cat = artifact["ensemble"]["catalog"]
    del cat["shape"]
    assert catalog_logits(cat, term_counts(BODY), {}) == pytest.approx([1, -1, 0])


def test_only_store_bound_scores_ignore_metadata_and_prompt_features(artifact):
    base = features()
    alternate = features() | {
        "configured_model": "other",
        "requested_models": ["beta"],
        "response_model": "alpha",
        "metadata": {"configured_model": "alpha", "model_slug": "other"},
        "timing": {"total_ms": 456},
        "behavior": {"heading": 4, "json_valid": 1, "question_coverage": 0.75},
    }
    for x in (base, alternate):
        original = set(x)
        attach_term_scores(x, BODY, artifact)
        assert x.keys() - original == {"catalog_evidence", "style_evidence"}
        scores = {k: x[k] for k in x.keys() - original}
        assert scores["catalog_evidence"]["id"] == KEY
        assert scores["style_evidence"] == {"id": STYLE, "values": [1, -1]}
        assert set(scores["catalog_evidence"]) == {"id", "values", "ranking"}
        assert scores["catalog_evidence"]["ranking"] == "uniform-v1"
        serialized = json.dumps(scores)
        assert BODY not in serialized
        assert not any(key in serialized for key in term_counts(BODY))
    assert base["catalog_evidence"] == alternate["catalog_evidence"]
    short = features() | {"usable_tokens": 31}
    attach_term_scores(short, BODY, artifact)
    assert "catalog_evidence" not in short and "style_evidence" not in short


@pytest.mark.parametrize("bad", [-1, math.nan, math.inf, -math.inf])
def test_invalid_input_is_not_evidence(artifact, bad):
    x = features()
    x["behavior"]["heading"] = bad
    with pytest.raises(ValueError):
        catalog_logits(artifact["ensemble"]["catalog"], term_counts(BODY), x)
    attach_term_scores(x, BODY, artifact)
    assert "catalog_evidence" not in x and "style_evidence" in x


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("labels", ["alpha", "beta", "other"]),
        ("version", 2),
        ("columns", ["heading"]),
        ("scale", [1, 1, 1]),
        ("scale", [0, 1, 1, 1]),
        ("scale", [-1, 1, 1, 1]),
        ("scale", [math.nan, 1, 1, 1]),
        ("center", [1, math.inf, 0, 0]),
        ("weights", [[0], [1], [2]]),
        ("bias", [0, 0]),
        ("bias", [0, 0, math.nan]),
    ],
)
def test_incompatible_catalog_keeps_the_specialist_available(artifact, field, value):
    artifact["ensemble"]["catalog"]["shape"][field] = value
    x = features()
    attach_term_scores(x, BODY, artifact)
    assert "catalog_evidence" not in x
    assert x["style_evidence"] == {"id": STYLE, "values": [1, -1]}


def test_corrupt_optional_vocabulary_row_does_not_abort_capture(artifact):
    weights = artifact["ensemble"]["catalog"]["terms"]["weights"]
    next(iter(weights.values())).append(7)
    x = features()
    attach_term_scores(x, BODY, artifact)
    assert "catalog_evidence" not in x and "style_evidence" in x


def evidence():
    return {
        "catalog_evidence": {
            "id": KEY,
            "values": [math.log(s) for s in (0.25, 0.15, 0.60)],
        },
        "style_evidence": {"id": STYLE, "values": [1, -1]},
    }


@pytest.mark.parametrize("blend", [None, 0, 0.25, 1])
def test_specialist_redistributes_only_its_own_mass(artifact, blend):
    if blend is not None:
        artifact["ensemble"]["catalog"]["specialist_weight"] = blend
    weight = 0.5 if blend is None else blend
    small = {"candidate_shares": {"alpha": 0.8, "beta": 0.2}}
    result = catalog_ranking(artifact, evidence(), small)
    assert result == pytest.approx(
        {
            "alpha": 0.15 * (1 - weight) + 0.32 * weight,
            "beta": 0.25 * (1 - weight) + 0.08 * weight,
            "other": 0.60,
        }
    )
    assert math.fsum(result.values()) == pytest.approx(1)
    x = evidence()
    x["style_evidence"]["id"] = "old"
    assert catalog_ranking(artifact, x, small) == pytest.approx(
        {"alpha": 0.15, "beta": 0.25, "other": 0.60}
    )
    x["catalog_evidence"]["id"] = "old"
    assert catalog_ranking(artifact, x, small) is None


@pytest.mark.parametrize("bad", [True, None, "0.5", -0.01, 1.01, math.nan, math.inf])
def test_invalid_specialist_weight_is_never_used(artifact, bad):
    artifact["ensemble"]["catalog"]["specialist_weight"] = bad
    assert catalog_ranking(artifact, evidence(), None) is None
