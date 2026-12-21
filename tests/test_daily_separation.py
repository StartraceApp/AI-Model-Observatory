"""Synthetic evidence only. The daily selector has no receipt or user inputs."""

import math

import pytest

from amo import live_audit, multiturn
from amo.model_inventory import UNIFORM_RANKING, catalog_ranking

NAMES = ["m" + str(i) for i in range(34)]
KEY = "c" * 64


@pytest.fixture
def artifact(monkeypatch):
    calibration = {
        "reference": KEY,
        "temperature": 1.0,
        "gap": math.log(17.65),
        "shift": [0.0] * 34,
    }
    monkeypatch.setattr(multiturn, "profile", lambda: calibration)
    cat = {
        "labels": NAMES,
        "id": KEY,
        "auxiliary": {"version": 1, "labels": NAMES, "weight": 0.5},
    }
    return {"ensemble": {"catalog": cat}}


def signals(a, b):
    return {
        "id": KEY,
        "ranking": UNIFORM_RANKING,
        "values": [math.log(a)] + [0.0] * 33,
        "auxiliary": [math.log(b)] + [0.0] * 33,
    }


def score(artifact, ev):
    return catalog_ranking(artifact, {"catalog_evidence": ev}, None)


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (1, 1, {"weak": True}),
        (2, 2, {"weak": True}),
        (16, 0.9, {"weak": True}),
        (1.5, 900, {"weak": True, "tentative": True}),
        (8, 2, {"weak": True, "tentative": True}),
        (2.01, 2.01, {"weak": False}),
    ],
)
def test_independent_channel_margins_and_ties(artifact, a, b, expected):
    ev = signals(a, b)
    rank = score(artifact, ev)
    assert live_audit.separation(artifact, ev, rank) == expected
    assert rank == score(artifact, signals(a, b)) and len(rank) == 34


def test_calibration_can_veto_and_station_keeps_its_own_rule(artifact):
    ev = signals(3, 4)
    rank = score(artifact, ev)
    assert live_audit.unsure(artifact, ev, rank)
    assert live_audit.separation(artifact, ev, rank) == {"weak": False}
    assert live_audit.separation(artifact, ev | {"reader": {}}, rank)["weak"]
    assert live_audit.separation(artifact, ev | {"id": "d" * 64}, rank)["weak"]
    assert live_audit.separation(artifact, ev | {"auxiliary": []}, rank)["weak"]
    multiturn.profile()["shift"][0] = 1
    assert live_audit.separation(artifact, ev, rank) == {"weak": True}
    multiturn.profile()["shift"][0] = 4
    assert live_audit.separation(artifact, ev, rank) == {"weak": True}


def test_frozen_final_is_not_relabelled(artifact, monkeypatch):
    from amo import reply_similarity as sim

    doc = {
        "format": "amo-reply-controls-v1",
        "source_kind": "codex_controlled",
        "source_label": "demo",
        "version": "test",
        "samples": [],
    }
    monkeypatch.setattr(sim, "_reference_path", lambda _: "demo")
    monkeypatch.setattr(sim, "_snapshot_for_reply", lambda *_: (doc, artifact))
    monkeypatch.setattr("amo.reply_style.predict_reference", lambda *_: None)
    features = {"catalog_evidence": signals(8, 1.5)}

    def read(frozen=None):
        return sim._reference_match(None, None, "zh", "answer", features, frozen=frozen)

    fresh = read()
    assert fresh["weak"] and fresh["tentative"]
    saved = {"catalog": KEY, "top": NAMES[:3], "weak": False}
    assert not read(saved)["weak"] and not read(saved).get("tentative")
    assert read({})["weak"] and not read({}).get("tentative")
    assert read(saved | {"top": ["m1"]})["weak"]
    assert read(saved | {"catalog": "old"})["weak"]
    assert read(saved | {"weak": True, "tentative": True}) == fresh
