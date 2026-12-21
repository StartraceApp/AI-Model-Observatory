"""Full-catalog auxiliary scores, with synthetic text and no local store."""

import json
import math
from copy import deepcopy

import pytest

from amo.model_inventory import catalog_ranking
from amo.reply_terms import attach_term_scores, term_counts

SOL, ASTRA = "gpt-6.2-sol", "gpt-6.2-astra"
HEALTH = "gpt-6.2-sol-healthcare"
LABELS = [ASTRA, HEALTH, *(f"fixture-{i}" for i in range(31)), SOL]
FIVE = [SOL, "fixture-8", "fixture-0", ASTRA, "fixture-11"]
REFERENCE = {"candidate_shares": {k: float(k == SOL) for k in FIVE}}
TEXT = "SyntheticSundial marks the shadow of a little tree in a tiled garden. " * 6
TERM = next(iter(term_counts(TEXT)))
PRIMARY = [1.0] + [0.0] * 33
SECOND = [0.0, 4.0] + [0.0] * 32


@pytest.fixture
def artifact(monkeypatch):
    monkeypatch.delenv("AMO_MODEL_ALIASES", raising=False)
    catalog = {
        "id": "c" * 64,
        "labels": LABELS.copy(),
        "terms": {"bias": PRIMARY.copy(), "weights": {TERM: [1] + [0] * 34}},
        # The legacy blend would give all five models' mass to Sol.
        "specialist_weight": 1.0,
        "auxiliary": {
            "version": 1,
            "labels": LABELS.copy(),
            "weight": 0.3,
            "terms": {"bias": [0] * 34, "weights": {TERM: [1] + SECOND}},
        },
    }
    terms = {"id": "a" * 64, "bias": [0] * 5, "weights": {TERM: [1] + [0] * 5}}
    return {"labels": FIVE.copy(), "ensemble": {"catalog": catalog, "terms": terms}}


def capture(artifact, **metadata):
    f = {"usable_tokens": 50, "language": "en", "behavior": {"heading": 4}, **metadata}
    attach_term_scores(f, TEXT, artifact)
    return f


def distribution(logits):
    weights = [math.exp(v) for v in logits]
    return dict(zip(LABELS, (w / math.fsum(weights) for w in weights), strict=True))


def test_every_label_can_win_without_five_model_bias(artifact):
    aux = artifact["ensemble"]["catalog"]["auxiliary"]
    for i, model in enumerate(LABELS):
        aux["terms"]["weights"][TERM] = [1] + [4 * (k == i) for k in range(34)]
        f = capture(artifact)
        result = catalog_ranking(artifact, f, REFERENCE)
        logits = [0.7 * v for v in PRIMARY]
        logits[i] += 1.2
        assert result == pytest.approx(distribution(logits))
        assert max(result, key=result.get) == model
        assert catalog_ranking(artifact, f, None) == result


def test_legacy_blend_and_version_isolation(artifact):
    catalog = artifact["ensemble"]["catalog"]
    fresh = capture(artifact)
    del catalog["auxiliary"]
    catalog["id"] = "e" * 64
    assert catalog_ranking(artifact, fresh, REFERENCE) is None
    old = capture(artifact)
    assert catalog_ranking(artifact, old, REFERENCE) == pytest.approx(
        distribution(PRIMARY)
    )
    old["catalog_evidence"].pop("ranking")  # unversioned archive
    assert set(old["catalog_evidence"]) == {"id", "values"}
    expected = distribution(PRIMARY)
    total = math.fsum(expected[k] for k in FIVE)
    expected.update({k: total if k == SOL else 0 for k in FIVE})
    assert catalog_ranking(artifact, old, REFERENCE) == pytest.approx(expected)


def test_optional_shape_and_replay_only_save_scores(artifact):
    aux = artifact["ensemble"]["catalog"]["auxiliary"]
    aux["shape"] = {
        "version": 1,
        "labels": LABELS.copy(),
        "columns": ["heading"],
        "center": [1, 0, 0],
        "scale": [1, 1, 1],
        "weights": [[1, 0, 2]] + [[0, 0, 0]] * 33,
        "bias": [0] * 34,
    }
    f = capture(artifact)
    alternate = capture(
        artifact,
        configured_model=HEALTH,
        requested_models=[ASTRA],
        response_model=SOL,
        timing={"total_ms": 930},
        metadata={"model_slug": "fixture-0"},
        behavior={"heading": 4, "json_valid": 1, "question_coverage": 0.9},
    )
    evidence = f["catalog_evidence"]
    assert evidence == alternate["catalog_evidence"]
    assert evidence == {
        "id": "c" * 64,
        "ranking": "uniform-v1",
        "values": PRIMARY,
        "auxiliary": [3, 4] + [0] * 32,
    }
    saved = json.dumps(f)
    assert "syntheticsundial" not in saved.lower()
    assert not any(key in saved for key in term_counts(TEXT))
    before = deepcopy((artifact, f))
    result = catalog_ranking(artifact, json.loads(saved), REFERENCE)
    assert result == catalog_ranking(artifact, f, REFERENCE)
    assert (artifact, f) == before
    assert "catalog_evidence" not in capture(artifact, usable_tokens=31)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        [0] * 33,
        [0] * 35,
        *([v] + [0] * 33 for v in (True, "1", math.nan, math.inf)),
    ],
)
def test_bad_auxiliary_evidence_never_reactivates_legacy_blend(artifact, bad):
    f = capture(artifact)
    f["catalog_evidence"]["auxiliary"] = bad
    result = catalog_ranking(artifact, f, REFERENCE)
    assert result == pytest.approx(distribution(PRIMARY))
    f["catalog_evidence"]["values"] = []
    assert catalog_ranking(artifact, f, REFERENCE) is None


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"labels": LABELS[::-1]},
        {"labels": LABELS[:-1]},
        {"weight": True},
        {"weight": -0.1},
        {"weight": 1.1},
        {"weight": math.nan},
    ],
)
def test_invalid_auxiliary_cannot_reuse_an_existing_vector(artifact, change):
    f = capture(artifact)
    artifact["ensemble"]["catalog"]["auxiliary"].update(change)
    assert catalog_ranking(artifact, f, REFERENCE) == pytest.approx(
        distribution(PRIMARY)
    )


@pytest.mark.parametrize(
    "bad",
    [None, {}, {TERM: [1, 2]}, {TERM: [1] + [0] * 35}, {TERM: [1, math.nan]}],
)
def test_broken_auxiliary_vocabulary_retains_primary_and_alert_scores(artifact, bad):
    artifact["ensemble"]["catalog"]["auxiliary"]["terms"]["weights"] = bad
    f = capture(artifact)
    assert f["catalog_evidence"] == {
        "id": "c" * 64,
        "values": PRIMARY,
        "ranking": "uniform-v1",
    }
    assert f["style_evidence"] == {"id": "a" * 64, "values": [0] * 5}
    assert catalog_ranking(artifact, f, REFERENCE) == pytest.approx(
        distribution(PRIMARY)
    )


def test_boosters_add_per_label_or_discard_the_whole_auxiliary_on_corruption(artifact):
    aux = artifact["ensemble"]["catalog"]["auxiliary"]
    aux["boosted"] = {
        "columns": ["heading"],
        "terms": [],
        "bias": [0.5] * 34,
        "trees": [[[[0, 1, 1, 2], [0], [i]]] for i in range(34)],
    }
    f = capture(artifact)
    assert f["catalog_evidence"]["auxiliary"] == [
        score + i + 0.5 for i, score in enumerate(SECOND)
    ]
    assert (
        max(catalog_ranking(artifact, f, REFERENCE).items(), key=lambda v: v[1])[0]
        == SOL
    )
    aux["boosted"]["trees"][-1][0][0][2] = 0  # child points back to the root
    f = capture(artifact)
    assert "auxiliary" not in f["catalog_evidence"]
    assert catalog_ranking(artifact, f, REFERENCE) == pytest.approx(
        distribution(PRIMARY)
    )


@pytest.mark.parametrize("missing", [False, True])
def test_uniform_ignores_pair_and_only_pre_upgrade_records_replay_it(artifact, missing):
    catalog = artifact["ensemble"]["catalog"]
    catalog["pair"] = {
        "version": 1,
        "labels": [SOL, ASTRA],
        "base_weight": 0.5,
        "heads": [
            {"weight": 1, "mode": "binary", "bias": 0, "weights": {TERM: [1, 2]}}
        ],
        "boosters": [],
    }
    f = capture(artifact)
    if missing:
        del f["catalog_evidence"]["auxiliary"]
    base = distribution(PRIMARY if missing else [0.7, 1.2] + [0] * 32)
    assert "pair" not in f["catalog_evidence"]
    assert catalog_ranking(artifact, f, REFERENCE) == pytest.approx(base)
    f["catalog_evidence"]["pair"] = 2.0
    assert catalog_ranking(artifact, f, REFERENCE) == pytest.approx(base)
    f["catalog_evidence"].pop("ranking")
    out = catalog_ranking(artifact, f, REFERENCE)
    assert math.fsum(out.values()) == pytest.approx(1)
    assert math.log(out[SOL] / out[ASTRA]) == pytest.approx(
        2 - (1 if missing else 0.7) / 2
    )
    assert out[SOL] + out[ASTRA] == pytest.approx(base[SOL] + base[ASTRA])
    for label in LABELS:
        if label not in (SOL, ASTRA):
            assert out[label] == pytest.approx(base[label])
