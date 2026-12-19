import json
import sqlite3
from types import SimpleNamespace

import pytest

from amo import ml
from amo import reply_prediction as rp


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, "home", lambda: tmp_path)
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE replies(id,conversation_id,client,source,phase,record,raw)"
    )
    state = SimpleNamespace(
        db=db,
        key=lambda *parts: "/".join(parts),
        settings={"inference_enabled": True, "features_enabled": True},
    )
    yield state
    db.close()


def decision(label, *, scheme="A", scope="full_response"):
    return {
        "scheme": scheme,
        "status": "known",
        "reason": "unique_supported_candidate",
        "uses_metadata": (scheme == "C"),
        "label": label,
        "candidates": [label],
        "calibration_scope": scope,
    }


def record(index, *, inference=None, features=None, reported=None):
    row = {
        "inference": inference or {},
        "reported_model": reported,
        "features": features or {},
        "metadata": {"background_main": True, "configured_model": "requested"},
    }
    index.db.execute(
        "INSERT INTO replies VALUES(?,?,?,?,?,?,?)",
        (
            "codex/live/thread/turn",
            "codex/live/thread",
            "codex",
            "live",
            "final",
            json.dumps(row),
            "private answer that must never be returned",
        ),
    )


def apply(index, state="active", draft=None, **values):
    return rp.reply_prediction(
        index, "thread", "turn", {"state": state, **values}, draft=draft
    )


def active(tmp_path):
    file = tmp_path / "models/codex/active.json"
    file.parent.mkdir(parents=True)
    file.write_text("{}", encoding="utf8")


def test_cache_is_same_turn_and_only_accepts_independent_text(index):
    score = decision("text-model")
    record(
        index,
        inference={
            "label": "requested",
            "primary": "C",
            "schemes": {"C": decision("requested", scheme="C"), "A": score},
        },
    )
    result = apply(index, "final")
    assert result["label"] == "text-model"
    assert rp.prediction_text(result) == "行为推测 text-model"
    assert (
        rp.reply_prediction(index, "thread", "other", {"state": "final"})["reason"]
        == "untrained"
    )
    assert apply(index, reported_model="server") is None
    assert apply(index, reported_models=["one", "two"]) is None
    index.settings["inference_enabled"] = False
    assert apply(index)["reason"] == "disabled"


@pytest.mark.parametrize(
    "modify,expected",
    [
        ({"label": "A", "candidates": ["A", "B"]}, "unverified_candidate"),
        (
            {"status": "unknown", "reason": "outside_registered_profiles"},
            "outside_registered_profiles",
        ),
        (
            {"status": "insufficient", "reason": "ambiguous_candidates"},
            "ambiguous_candidates",
        ),
    ],
)
def test_rejection_is_preserved(index, modify, expected):
    record(index, inference={"schemes": {"A": decision("A") | modify}})
    result = apply(index, "final")
    assert result["label"] is None and result["reason"] == expected


def test_true_registered_class_score_is_preserved_through_open_set_rejection(index):
    score = decision("high") | {
        "status": "unknown",
        "label": None,
        "reason": "outside_registered_profiles",
        "probabilities": {"high": 0.86, "low": 0.14},
        "probability_scope": "conditional_on_registered_classes",
    }
    record(
        index,
        inference={
            "primary": "C",
            "schemes": {
                "A": score,
                "C": decision("requested", scheme="C")
                | {"probabilities": {"requested": 1.0}},
            },
        },
    )
    result = apply(index, "final")
    assert result["status"] == "unknown" and result["label"] is None
    assert result["top_labels"] == ["high"] and result["top_score"] == 0.86
    assert result["score_scope"] == "conditional_on_registered_classes"
    rendered = rp.prediction_text(result)
    assert (
        rendered.startswith("行为推测：high")
        and "登记模型内最高分 86.0/100" in rendered
    )
    assert "分类器拒识" in rendered and "requested" not in rendered


def test_ties_report_all_without_naming_a_winner():
    score = decision("A", scope="matching_prefix") | {
        "status": "insufficient",
        "label": None,
        "reason": "ambiguous_candidates",
        "probabilities": {"B": 0.45, "A": 0.45, "C": 0.10},
    }
    result = rp._text_decision(score, draft=True)
    assert result["label"] is None and result["top_labels"] == ["A", "B"]
    text = rp.prediction_text(result)
    assert (
        text.startswith("草稿行为推测 ")
        and "并列最高分" in text
        and "多个候选无法区分" in text
    )


@pytest.mark.parametrize(
    "probabilities",
    [
        {"A": float("nan"), "B": 0.5},
        {"A": float("inf"), "B": 0.0},
        {"A": 1.1, "B": -0.1},
        {"A": True, "B": 0.0},
        {"A": "0.5", "B": 0.5},
        {"A": 0.5, "B": 0.4},
        {"invalid\ntext": 0.8, "B": 0.2},
    ],
)
def test_invalid_distributions_never_supply_a_rank(probabilities):
    result = rp._text_decision(decision("A") | {"probabilities": probabilities})
    assert result["label"] == "A" and "top_labels" not in result


def test_draft_processed_locally_without_configuration_or_writes(
    index, tmp_path, monkeypatch
):
    assert apply(index, draft="not used")["reason"] == "untrained"
    active(tmp_path)
    assert apply(index)["reason"] == "awaiting_sample"
    assert apply(index, "final")["reason"] == "awaiting_capture"
    draft = "First compare the two samples and then repeat the measurement. " * 20
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)

    def predict(features, client, directory, *, partial):
        assert partial is True and client == "codex"
        assert features["behavior"] and draft not in str(features)
        return {"schemes": {"A": decision("A", scope="full_response_transfer")}}

    monkeypatch.setattr(ml, "predict", predict)
    result = apply(index, configured_model="must-not-influence", draft=draft)
    assert result["label"] == "A" and result["draft"] is True
    assert "草稿" in rp.prediction_text(result)
    assert index.db.total_changes == 0


def test_completed_record_uses_saved_features_and_excludes_server_reports(
    index, tmp_path, monkeypatch
):
    active(tmp_path)
    record(
        index, inference={"reason": "untrained"}, features={"behavior": {"heading": 1}}
    )

    def predict(features, client, directory, *, partial):
        assert partial is False and features == {"behavior": {"heading": 1}}
        return {"schemes": {"A": decision("A")}}

    monkeypatch.setattr(ml, "predict", predict)
    assert apply(index, "final")["label"] == "A"
    index.db.execute(
        "UPDATE replies SET record=json_set(record,'$.reported_model','server')"
    )
    assert apply(index, "final") is None


def test_damaged_or_missing_model_and_bad_sample_do_not_interrupt_footer(
    index, tmp_path
):
    active(tmp_path)
    pointer = tmp_path / "models/codex/active.json"
    pointer.write_text("{", encoding="utf8")
    assert "分类器不可用" in rp.prediction_text(apply(index, draft="some text"))
    pointer.write_text(
        json.dumps({"version": "a" * 32, "sha256": "b" * 64}), encoding="utf8"
    )
    assert "分类器不可用" in rp.prediction_text(apply(index, draft="some text"))
    record(index)
    index.db.execute("UPDATE replies SET record='{'")
    assert apply(index, "final")["reason"] == "sample_unavailable"
