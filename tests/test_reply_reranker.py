"""The optional specialist changes only relative odds within the target trio."""

import json
import math

import pytest

from amo.ml.features import VERSION, extract
from amo.reply_ensemble import CALIBRATION, METHOD, decisions, explain_score
from amo.reply_style import (
    FORMAT,
    _digest,
    _geometry,
    artifact_matches,
    predict_reference,
    source_digest,
)
from amo.reply_terms import attach_term_scores, bind_reranker, term_counts

TEXT = (
    "旅客可以提前阅读站台上的指引。新开通的车站允许线上购票，请根据发车时间合理安排出行。"
    * 3
)
LABELS = ["a", "b", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra"]
INDICES = [4, 2, 3]
TRIO = [3.0, -2.0, 0.1]


@pytest.fixture
def panel():
    f = extract(TEXT)
    doc = {
        "version": "dev",
        "source_kind": "codex_controlled",
        "source_label": "synthetic",
        "samples": [{"configured_model": label} for label in LABELS],
    }
    key = next(iter(term_counts(TEXT)))
    terms = {"bias": [0.2, 0.0, 1.0, 0.3, -0.2], "weights": {key: [1.0] + [0] * 5}}
    terms["id"] = _digest(terms)
    geometry = [[i, "panel", "general", _geometry(f)] for i in range(5)]
    model = {
        "format": FORMAT,
        "extractor": VERSION,
        "method": METHOD,
        "calibration": {"method": CALIBRATION},
        "labels": LABELS,
        "source_version": doc["version"],
        "source_kind": doc["source_kind"],
        "source_label": doc["source_label"],
        "source_sha256": source_digest(doc),
        "domains": {f["language"]: {"geometry": geometry}},
        "ensemble": {
            "forest": {
                "version": VERSION,
                "classes": 5,
                "columns": ["digits"],
                "mean": [0.0],
                "scale": [1.0],
                "trees": [[{"p": [0.1, 0.1, 0.4, 0.2, 0.2]}]] * 300,
            },
            "terms": terms,
            "weights": [1.1, 1.5],
            "forest_temperature": 0.9,
        },
    }
    model["artifact_sha256"] = _digest(model)
    reranker = {
        "indices": INDICES,
        "blend": 0.6,
        "terms": {"bias": [0.0] * 3, "weights": {key: [1.0] + TRIO}},
    }
    return doc, model, reranker


@pytest.mark.parametrize("blend", [0.0, 0.6, 1.0])
def test_live_and_saved_odds_attribution_and_mass(panel, blend):
    doc, base, spec = panel
    model = bind_reranker(base, spec | {"blend": blend})
    assert artifact_matches(base, doc) and artifact_matches(model, doc)
    old, live = extract(TEXT), extract(TEXT)
    attach_term_scores(old, TEXT, base)
    attach_term_scores(live, TEXT, model)
    evidence = live["style_evidence"]
    assert set(evidence) == {"id", "values", "trio"}
    assert evidence["trio"] == pytest.approx(TRIO)
    assert evidence["values"] == old["style_evidence"]["values"]
    assert evidence["id"] != old["style_evidence"]["id"]
    assert not set(term_counts(TEXT)) & set(json.dumps(live).split('"'))
    before = predict_reference(base, old)
    after = predict_reference(model, live)
    assert predict_reference(model, json.loads(json.dumps(live))) == after
    assert before["label"] == LABELS[2]
    assert after["label"] == LABELS[4 if blend else 2]
    for i, label in enumerate(LABELS):
        a = explain_score(base["ensemble"], old, i)
        b = explain_score(model["ensemble"], live, i)
        assert b["share"] == pytest.approx(after["candidate_shares"][label])
        assert b["structure_only"] == pytest.approx(a["structure_only"])
        assert b["baseline"] + b["structure"] + b["wording"] == pytest.approx(
            b["share"]
        )
        if i not in INDICES or not blend:
            assert b == pytest.approx(a)

    def odds(artifact, features, key):
        x, y = [
            explain_score(artifact["ensemble"], features, i)[key] for i in INDICES[:2]
        ]
        return math.log(x / y)

    for key in ("share", "wording_only"):
        expected = (1 - blend) * odds(base, old, key) + blend * (TRIO[0] - TRIO[1])
        assert odds(model, live, key) == pytest.approx(expected)


def test_binding_covers_coefficients_order_and_strength(panel):
    doc, base, spec = panel
    model = bind_reranker(base, spec)
    assert bind_reranker(model, spec) == model
    keys = {
        bind_reranker(base, spec | change)["ensemble"]["terms"]["id"]
        for change in (
            {},
            {"blend": 0.2},
            {"indices": INDICES[::-1]},
            {"terms": spec["terms"] | {"bias": TRIO}},
        )
    }
    assert len(keys) == 4
    model["ensemble"]["reranker"]["blend"] = 0.2
    model.pop("artifact_sha256")
    model["artifact_sha256"] = _digest(model)
    assert not artifact_matches(model, doc)
    for bad in ([1, 2, 3], [4, 4, 2], [2, -1, 4], [2, 3, 5]):
        with pytest.raises(ValueError):
            bind_reranker(base, spec | {"indices": bad})
    for bad in (True, -0.2, 1.1, float("nan")):
        with pytest.raises(ValueError):
            bind_reranker(base, spec | {"blend": bad})


def test_missing_or_unusable_secondary_evidence_keeps_primary(panel):
    _, base, spec = panel
    missing = spec["terms"] | {"weights": {"absent": [1.0] + TRIO}}
    model = bind_reranker(base, spec | {"terms": missing})
    live = extract(TEXT)
    attach_term_scores(live, TEXT, model)
    assert "trio" not in live["style_evidence"]
    ensemble = model["ensemble"]
    expected = decisions(ensemble, live)
    assert expected != decisions(ensemble, extract(TEXT))
    for bad in ([], [1, 2], [True, 2, 3], [float("inf"), 1, 2]):
        live["style_evidence"]["trio"] = bad
        assert decisions(ensemble, live) == expected
    live["style_evidence"]["trio"] = [1e6, 0, -1e6]
    assert all(map(math.isfinite, decisions(ensemble, live)))
    live["style_evidence"]["id"] = base["ensemble"]["terms"]["id"]
    assert decisions(ensemble, live) == decisions(ensemble, extract(TEXT))
