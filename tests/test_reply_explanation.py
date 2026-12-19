"""Candidate-specific explanations, built only from aggregate controls."""

from copy import deepcopy

import pytest

from amo import reply_explanation as report
from amo.ml.features import extract


def test_compare_uses_observed_values_and_inclusive_quartiles(monkeypatch):
    ensemble = {"forest": {"columns": ["newlines", "digits", "space", "bold"]}}
    peers = [
        {"newlines": v, "digits": 0, "space": v, "bold": 0}
        for v in (0, 0.01, 0.02, 0.03, 0.04)
    ]
    sample = {"behavior": {"newlines": 0.03, "digits": 0, "space": 0.1, "bold": 0.01}}
    original = deepcopy(sample)

    def score(e, f, i):
        assert i == 1
        return {"share": f["behavior"]["space"] + f["behavior"]["newlines"]}

    monkeypatch.setattr(report, "explain_score", score)
    assert report._compare(ensemble, sample, peers[:3], 1) == []
    rows = {r["key"]: r for r in report._compare(ensemble, sample, peers, 1)}
    assert set(rows) == {"newlines", "space", "bold"}
    assert rows["newlines"]["similar"] and rows["newlines"]["low"] == 0.01
    assert not rows["space"]["similar"]
    assert rows["space"]["at_median"] == pytest.approx(0.05)
    assert rows["newlines"]["at_median"] == pytest.approx(0.12)
    assert sample == original


def test_select_lower_candidate_and_reject_mismatched_explanations(monkeypatch):
    f = extract("A synthetic reply with several words. " * 8)
    a = {
        "labels": ["a", "b"],
        "source_version": "v1",
        "ensemble": {"forest": {"columns": ["digits"]}},
    }
    samples = [
        {"features": f | {"language": lang}, "configured_model": m, "prompt_id": j}
        for lang in ("en", "zh")
        for m in a["labels"]
        for j in range(5)
    ]
    # This prompt has no control for label a, so it must not influence b's profile.
    samples.append({"features": f, "configured_model": "b", "prompt_id": 7})
    monkeypatch.setattr(report, "_reference_path", lambda index: "library")
    monkeypatch.setattr(
        report, "_snapshot_for_reply", lambda *_: ({"samples": samples}, a)
    )
    monkeypatch.setattr(
        report, "explain_score", lambda e, f, i: {"share": (0.7, 0.3)[i]}
    )
    match = {
        "pool": "controlled_reference",
        "method": "style_ensemble",
        "version": "v1",
        "samples_by_config": {"a": 5, "b": 5},
        "candidate_shares": {"a": 0.7, "b": 0.3},
    }
    record = {
        "reference_match": match,
        "features": f,
        "model_summary": {"source": "inferred", "models": [{"name": "a"}]},
    }
    info = report.explain_match(None, record, "b")
    assert info["model"] == "b" and info["samples"] == 5 and info["language"] == "en"
    assert info["score"]["share"] == 0.3
    a["domains"] = {"en": {"geometry": [[0, j, "task", []] for j in range(5)]}}
    # An extra complete API panel can train the lexical head but does not
    # belong to the CLI structure distributions displayed in the report.
    samples.extend(
        {"features": f, "configured_model": m, "prompt_id": "api/1"}
        for m in a["labels"]
    )
    assert report.explain_match(None, record, "b")["samples"] == 5
    assert report.explain_match(None, record, "not-a-candidate")["model"] == "a"
    assert (
        report.explain_match(
            None, record | {"model_summary": {"source": "reported"}}, "b"
        )
        is None
    )
    match["candidate_shares"]["b"] = 0.32
    assert report.explain_match(None, record, "b") is None
    match["version"] = "v2"
    assert report.explain_match(None, record, "a") is None
