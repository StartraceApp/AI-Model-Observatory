"""Exercise the optional Sol/Astra refinement with a synthetic 34-way catalog."""

import json
import math
from copy import deepcopy

import pytest

from amo.model_inventory import catalog_ranking
from amo.reply_pair import catalog_margin, refine_catalog
from amo.reply_terms import attach_term_scores, term_counts

SOL, ASTRA = "gpt-6.2-sol", "gpt-6.2-astra"
TEXT = "SyntheticCanary. A garden workshop opens each morning after sunrise. " * 6
KEY = next(iter(term_counts(TEXT)))
OTHER = [f"fixture-{i:02}" for i in range(32)]
SMALL = [OTHER[0], SOL, OTHER[1], ASTRA, OTHER[2]]
REF = {"candidate_shares": dict(zip(SMALL, [0.1, 0.05, 0.1, 0.6, 0.15], strict=True))}


def _model():
    # Behavior, token count, language, and ephemeral term frequency, in that order.
    booster = {
        "columns": ["digits"],
        "terms": [KEY],
        "bias": 0.25,
        "weight": 0.5,
        "trees": [
            [[0, 0.25, 1, 2], [1], [-1]],
            [[1, 40, 1, 2], [-2], [2]],
            [[2, 0, 1, 2], [-3], [3]],
            [[3, 0, 1, 2], [-4], [4]],
        ],
    }
    return {
        "version": 1,
        "labels": [SOL, ASTRA],
        "base_weight": 0.4,
        "heads": [
            {"weight": 1, "mode": "binary", "bias": 0.5, "weights": {KEY: [1, -2]}}
        ],
        "boosters": [booster],
    }


def _artifact(pair):
    labels = [ASTRA, *OTHER, SOL]
    catalog = {
        "id": "c" * 64,
        "labels": labels,
        "specialist_weight": 0.7,
        "terms": {"bias": [0] * 34, "weights": {KEY: [1] + [0] * 34}},
    }
    if pair is not None:
        catalog["pair"] = pair
    terms = {"id": "specialist", "bias": [0] * 5, "weights": {KEY: [1] + [0] * 5}}
    return {"labels": SMALL, "ensemble": {"catalog": catalog, "terms": terms}}


def _live(artifact, **metadata):
    f = {
        "usable_tokens": 50,
        "language": "en",
        "behavior": {"digits": 0.25},
        **metadata,
    }
    attach_term_scores(f, TEXT, artifact)
    return f


def test_optional_heads_and_private_inputs():
    model = _model()
    f = _live(_artifact(model))
    counts = term_counts(TEXT)
    assert catalog_margin(model | {"boosters": []}, f, counts) == pytest.approx(-1.5)
    assert catalog_margin(model | {"heads": []}, f, counts) == pytest.approx(5.125)
    assert catalog_margin(model, f, {}) == pytest.approx(1.125)
    evidence = f["catalog_evidence"]
    assert set(evidence) == {"id", "values", "ranking"}
    assert evidence["ranking"] == "uniform-v1"
    assert len(evidence["values"]) == 34
    assert set(f) == {
        "usable_tokens",
        "language",
        "behavior",
        "catalog_evidence",
        "style_evidence",
    }
    saved = json.dumps(f)
    assert "syntheticcanary" not in saved.lower()
    assert not set(counts).intersection(saved.split('"'))
    for name in (SOL, ASTRA):
        extra = _live(
            _artifact(model), configured_model=name, reported_model=name, effort="high"
        )
        assert extra["catalog_evidence"] == evidence
        assert extra["style_evidence"] == f["style_evidence"]


@pytest.mark.parametrize("reversed_order", [False, True])
def test_catalog_reorders_only_pair_after_specialist_blend_and_replays(reversed_order):
    artifact = _artifact(_model())
    if reversed_order:
        artifact["ensemble"]["catalog"]["labels"].reverse()
    features = json.loads(json.dumps(_live(artifact)))
    uniform = catalog_ranking(artifact, features, REF)
    assert uniform == catalog_ranking(_artifact(None), features, None)
    assert uniform[SOL] == uniform[ASTRA]
    features["catalog_evidence"].pop("ranking")
    features["catalog_evidence"]["pair"] = 3.625  # archived scalar
    original = deepcopy((artifact, features, REF))
    old = catalog_ranking(_artifact(None), features, REF)
    result = catalog_ranking(artifact, features, REF)
    assert len(result) == 34 and math.fsum(result.values()) == pytest.approx(1)
    assert old[ASTRA] > old[SOL] and result[SOL] > result[ASTRA]
    assert result[SOL] + result[ASTRA] == pytest.approx(old[SOL] + old[ASTRA])
    assert math.log(result[SOL] / result[ASTRA]) == pytest.approx(
        0.4 * math.log(old[SOL] / old[ASTRA]) + 3.625
    )
    assert all(result[k] == old[k] for k in OTHER)
    assert catalog_ranking(artifact, features, REF) == result
    assert (artifact, features, REF) == original
    features["catalog_evidence"]["id"] = "e" * 64
    assert catalog_ranking(artifact, features, REF) is None


@pytest.mark.parametrize(
    "damage",
    [
        {"columns": ["json_valid"]},
        {"columns": ["question_coverage"]},
        {"trees": [[[0, 1, 0, 1], [0]]]},  # self-loop
        {"trees": [[[0, 1, 1, 2], [0, 1, 0, 2], [0]]]},  # jump back to root
        {"trees": [[[4, 0, 1, 2], [0], [1]]]},
        {"trees": [[[math.nan]]]},
        {"trees": [[[True]]]},
    ],
)
def test_corrupt_tree_keeps_original_evidence_and_ranking(damage):
    model = _model()
    model["boosters"][0].update(damage)
    artifact = _artifact(model)
    f = _live(artifact)
    assert f == _live(_artifact(None))
    assert "pair" not in f["catalog_evidence"]
    assert catalog_ranking(artifact, f, REF) == catalog_ranking(_artifact(None), f, REF)


def test_bad_pair_evidence_and_incompatible_models_are_ignored():
    shares = {SOL: 0.2, ASTRA: 0.3, "other": 0.5}
    model = _model()
    for change in (
        {"version": 2},
        {"labels": [ASTRA, SOL]},
        {"base_weight": True},
        {"base_weight": 1.1},
    ):
        before = shares.copy()
        refine_catalog(shares, model | change, {"pair": 5.0})
        assert shares == before
    for score in (None, True, "1", math.inf, math.nan):
        before = shares.copy()
        refine_catalog(shares, model, {"pair": score})
        assert shares == before
    for score, winner in ((1e6, SOL), (-1e6, ASTRA)):
        fresh = shares.copy()
        refine_catalog(fresh, model, {"pair": score})
        assert fresh[winner] == pytest.approx(0.5)
        assert math.fsum(fresh.values()) == pytest.approx(1)
