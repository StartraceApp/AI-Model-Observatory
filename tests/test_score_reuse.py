"""Synthetic checks for transient reuse in the daily separation hint."""

import math

import pytest

from amo import live_audit, model_inventory, multiturn


@pytest.fixture
def comparison(monkeypatch):
    labels = [f"m{i}" for i in range(34)]
    key = "a" * 64
    catalog = {
        "id": key,
        "labels": labels,
        "auxiliary": {"version": 1, "labels": labels, "weight": 0.5},
    }
    cfg = {
        "reference": key,
        "temperature": 1.0,
        "gap": math.log(10),
        "shift": [0.0] * 34,
    }
    monkeypatch.setattr(multiturn, "profile", lambda: cfg)
    artifact = {"ensemble": {"catalog": catalog}}
    ev = {
        "id": key,
        "ranking": model_inventory.UNIFORM_RANKING,
        "values": [math.log(4)] + [0.0] * 33,
        "auxiliary": [math.log(5)] + [0.0] * 33,
    }
    return artifact, ev


def rank(artifact, ev):
    return model_inventory.catalog_ranking(artifact, {"catalog_evidence": ev}, None)


def test_expansion_keeps_paired_audit_but_not_old_calibration(comparison):
    artifact, ev = comparison
    old = rank(artifact, ev)
    cat = artifact["ensemble"]["catalog"]
    labels = [*cat["labels"], "new-model"]
    cat.update(id="b" * 64, labels=labels)
    cat["auxiliary"] = {**cat["auxiliary"], "labels": labels}
    new = {
        **ev,
        "id": cat["id"],
        "values": [*ev["values"], 0.0],
        "auxiliary": [*ev["auxiliary"], 5.0],
    }
    scores = rank(artifact, new)
    top = sorted(scores, key=lambda k: (-scores[k], k))[:3]
    assert top[0] == "new-model"
    assert sorted(old, key=old.get, reverse=True) == sorted(
        old, key=scores.get, reverse=True
    )
    paired = live_audit._paired_choices
    assert paired(cat, new, top) == ("m0", "new-model")
    assert paired(cat, new, top[::-1]) is None
    assert paired(cat, ev, top) is None
    assert paired(cat, {**new, "auxiliary": ev["auxiliary"]}, top) is None
    assert paired(cat, {**new, "reader": {}}, top) is None
    assert multiturn.signal(artifact, new) is None


def test_each_channel_normalized_once_per_decision(comparison, monkeypatch):
    artifact, ev = comparison
    original = model_inventory.catalog_mix
    calls = []

    def counted(catalog, evidence):
        if evidence.keys() == {"id", "values"}:
            calls.append(evidence["values"])
        return original(catalog, evidence)

    monkeypatch.setattr(model_inventory, "catalog_mix", counted)
    scores = rank(artifact, ev)
    assert live_audit.separation(artifact, ev, scores) == {"weak": False}
    assert calls == [ev["values"], ev["auxiliary"]]

    calls.clear()
    ev["auxiliary"][0] = math.log(1.5)
    assert live_audit.separation(artifact, ev, rank(artifact, ev)) == {
        "weak": True,
        "tentative": True,
    }
    assert calls == [ev["values"], ev["auxiliary"]]


def test_no_extra_fields_or_trust_in_supplied_ranking(comparison):
    artifact, ev = comparison
    scores = rank(artifact, ev)
    check = multiturn.signal(artifact, ev)
    assert set(check) == {"version", "scores", "top", "agreement", "plausible", "weak"}
    assert "auxiliary" not in check and check["agreement"] and check["weak"]
    assert live_audit.unsure(artifact, ev, scores)
    assert live_audit.separation(artifact, ev, scores) == {"weak": False}
    assert live_audit.separation(artifact, ev, scores | {"m1": 1}) == {"weak": True}

    # Same winner, but the actual evidence does not support the supplied lead.
    ev["values"][0] = ev["auxiliary"][0] = math.log(1.5)
    assert live_audit.separation(artifact, ev, scores) == {"weak": True}


def test_legacy_reader_and_missing_auxiliary_keep_their_rules(comparison):
    artifact, ev = comparison
    legacy = ev | {"pair": 0.0}
    legacy.pop("ranking")
    reader = {"head": "b" * 64, "version": 1, "values": ev["values"]}
    for other in (legacy, ev | {"reader": reader}):
        assert live_audit.separation(artifact, other, rank(artifact, other)) == {
            "weak": True
        }
    single = ev.copy()
    single.pop("auxiliary")
    assert multiturn.signal(artifact, single) is None
    assert live_audit.separation(artifact, single, rank(artifact, single)) == {
        "weak": True
    }
