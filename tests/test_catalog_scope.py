"""Synthetic coverage checks. Never consult a real reply or make a probe."""

from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from amo import catalog_scope as scope
from amo import model_inventory, probe_screen, reply_link, reply_snapshot
from amo.api import create_app
from amo.engine import _caption_models, _split_monitor_footer, ingest
from amo.model_inventory import UNIFORM_RANKING
from amo.reply_display import model_summary
from amo.schema import Event
from amo.storage import Store, dump

KNOWN = "gpt-6.3-astra"
NEW = "gpt-next-experimental"
ALIAS = "released-alias"


@pytest.fixture
def catalog(monkeypatch):
    names = probe_screen.reference()[0]
    catalog = {
        "id": probe_screen.REFERENCE,
        "labels": names,
        "models": [{"id": k, "state": "ready"} for k in names]
        + [
            {"id": ALIAS, "state": "alias", "canonical": KNOWN},
            {"id": "image", "state": "unsupported"},
            {"id": "newly-listed", "state": "low"},
        ],
        "auxiliary": {"version": 1, "labels": names, "weight": 0.5},
    }
    monkeypatch.setattr(model_inventory, "_catalog", lambda _: catalog)
    return catalog


def classify(row, *, receipts=True, terminal=True):
    info = deepcopy(row)
    scope.annotate(None, info, None, receipts=receipts, terminal=terminal)
    return info.get("catalog_scope", {}).get("reason")


def test_independent_evidence(catalog):
    assert (
        classify({"configured_model": NEW, "requested_models": [NEW]})
        == "unlisted_target"
    )
    assert classify({"configured_model": NEW, "requested_models": [KNOWN]}) is None
    assert classify({"configured_model": NEW, "response_model": KNOWN}) is None
    assert classify({"configured_model": NEW, "reported_model": KNOWN}) is None
    assert (
        classify({"configured_model": NEW, "response_model": NEW}) == "unlisted_receipt"
    )
    assert classify({"reported_model": NEW}) is None
    assert classify({"step_model": NEW}) is None
    assert (
        classify({"state": "active", "step_model": NEW}, terminal=False)
        == "unlisted_step"
    )
    assert classify({"state": "active", "step_model": "image"}, terminal=False) is None
    assert classify({"response_model": NEW}) == "unlisted_receipt"
    assert classify({"response_header_model": NEW}) == "unlisted_receipt"
    assert classify({"response_model": NEW}, receipts=False) is None
    assert classify({"response_model": KNOWN.upper()}) is None
    assert classify({"response_model": ALIAS.upper()}) is None
    assert classify({"response_model": "image"}) == "unsupported"
    assert classify({"response_model": "newly-listed"}) == "unsupported"
    assert classify({"response_model": KNOWN + "-future"}) == "unlisted_receipt"
    assert classify({"response_model": NEW + "\ntext"}) is None
    catalog["models"].pop(0)
    assert classify({"response_model": NEW}) is None


@pytest.mark.parametrize(
    "invalid",
    [
        {"response_header_model": KNOWN},
        {"reported_model": KNOWN},
        {"reported_models": [NEW, KNOWN]},
        {"conflicts": ["disagreement"]},
        {"review": "quarantined"},
        {"metadata": {"mixed_configuration": True}},
        {"routing_conflict": True},
        {"fingerprint_conflict": True},
        {"metadata": {"error_code": "cancelled"}},
        {"reroute_count": 1},
    ],
)
def test_conflicts_never_establish_a_new_identifier(catalog, invalid):
    assert classify({"response_model": NEW, **invalid}) is None


def feature(catalog, values):
    return {
        "language": "zh",
        "usable_tokens": 120,
        "catalog_evidence": {
            "id": catalog["id"],
            "ranking": UNIFORM_RANKING,
            "values": values,
            "auxiliary": list(values),
        },
    }


def test_frozen_text_hint_is_independent_of_receipt(tmp_path, catalog, monkeypatch):
    store = Store(tmp_path)
    epoch = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?,?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(epoch))],
        )
    monkeypatch.setattr(
        "amo.live_audit._load_snapshot",
        lambda _: ({}, {"ensemble": {"catalog": catalog}}),
    )

    def attach(root, features, text):
        features["catalog_evidence"] = feature(catalog, [0.0] * 34)["catalog_evidence"]
        return catalog["labels"]

    monkeypatch.setattr("amo.reply_similarity.add_text_evidence", attach)
    checks = []
    for identifier in (NEW, KNOWN, None):
        event = Event(
            event_id=str(uuid4()),
            client="codex",
            source="live",
            conversation_id=str(uuid4()),
            message_id=str(uuid4()),
            observed_at=datetime.now(UTC).isoformat(),
            phase="final",
            sequence=1,
            metadata={"rollout_audited": True, "configured_model": KNOWN},
            timing={
                "started_at": (datetime.now(UTC) - timedelta(seconds=4)).isoformat()
            },
            text="明天上午去公园散步，记得带上雨伞。回来的路上顺便去取快递。" * 4,
        )
        rec = ingest(
            store,
            event,
            background_epoch=epoch,
            private_only=True,
            response_receipt={"response_model": identifier} if identifier else {},
        )["record"]
        checks.append(rec["text_check"])
    assert checks[0] == checks[1] == checks[2]
    assert checks[0]["text_scope"] == "ambiguous"
    assert checks[0]["top"] == sorted(catalog["labels"])[:3]


def test_text_requires_more_than_a_small_lead(catalog):
    def hint(f, weak=True):
        shares = model_inventory._shares(catalog, f["catalog_evidence"])
        saved = deepcopy((f, shares))
        result = scope.text_reason(catalog, f, shares, weak)
        assert (f, shares) == saved
        return result

    x = [0.72 if j % 2 else -0.72 for j in range(34)]
    x[1] += 0.45
    f = feature(catalog, x)
    assert hint(f) == "atypical"
    assert hint(f, False) is None
    assert hint(feature(catalog, [0.0] * 34)) == "ambiguous"
    assert hint(feature(catalog, [6.0] + [0.0] * 33)) is None
    # A deliberately soft score vector aligned with a known centroid.
    v = probe_screen.reference()[1][0]
    u = [(a - min(v)) / (max(v) - min(v)) * 1.55 for a in v]
    assert hint(feature(catalog, u)) != "atypical"
    for key, value in (
        ("language", "en"),
        ("usable_tokens", 256),
        ("usable_tokens", 31),
    ):
        assert hint({**f, key: value}) is None
    for edit in (
        {"ranking": "old"},
        {"reader": {}},
        {"id": "b" * 64},
        {"auxiliary": []},
        {"values": [1.0]},
    ):
        bad = deepcopy(f)
        bad["catalog_evidence"].update(edit)
        assert hint(bad) is None


@pytest.mark.parametrize("reason", list(scope.CAPTIONS))
def test_footer_and_replay_keep_catalog_values(reason, monkeypatch):
    monkeypatch.setenv("AMO_PORT", "18765")
    key = "a" * 32
    guess = {
        "source": "inferred",
        "models": [{"name": KNOWN, "percent": 17.1, "gray": True}],
        "candidate_count": 34,
        "weak": True,
    }
    d = {
        "model_summary": guess,
        "behavior_summary": guess,
        "configured_model": KNOWN,
        "state": "active",
        "step_model": NEW,
        "catalog_scope": {"reason": reason},
        "show_comparison": True,
        "detail_url": "http://127.0.0.1:18765/#reply/" + key,
    }
    line = reply_snapshot.format_snapshot(d)
    assert (
        scope.CAPTIONS[reason] in line
        and "库内最像 " + KNOWN + "（17.1%）【灰测】" in line
    )
    text = "示例正文\n" + line
    cleaned, parsed = _split_monitor_footer(text, key)
    assert cleaned == "示例正文" and _caption_models(parsed, [KNOWN]) == guess["models"]
    assert _split_monitor_footer(text, "b" * 32) == (text, None)
    fake = text.replace(scope.CAPTIONS[reason] + " · ", "")
    assert _split_monitor_footer(fake, key) == (fake, None)


def test_terminal_notice_and_mismatch_keep_precedence(catalog, monkeypatch):
    url = "http://127.0.0.1:18765/#reply/" + "e" * 32
    record = {"response_model": NEW, "configured_model": KNOWN, "detail_url": url}
    scope.annotate(None, record, None, receipts=True, terminal=True)
    monkeypatch.setattr(reply_snapshot, "snapshot", lambda *a, **k: record)
    monkeypatch.setattr("amo.reply_display.gray_names", lambda _: [])
    monkeypatch.setattr(
        reply_link,
        "_missing_fingerprint",
        lambda *a: ("demo（36%）", {"reason": "unlisted_target"}),
    )
    event = {
        "hook_event_name": "Stop",
        "session_id": "session",
        "turn_id": "test",
        "last_assistant_message": f"示例\n[模型未知]({url})",
    }
    note = reply_link.stop_output(event)["systemMessage"]
    assert (
        "终稿型号未收录" in note
        and "与配置不符" in note
        and "库内最像 demo（36%）" in note
    )
    record["routing_conflict"] = True
    assert "未收录" not in reply_link.stop_output(event)["systemMessage"]
    record.update(routing_conflict=False, response_model=KNOWN, configured_model=NEW)
    scope.annotate(None, record, None, receipts=True, terminal=True)
    note = reply_link.stop_output(event)["systemMessage"]
    assert "未收录" not in note and "指纹 demo（36%）" in note


@pytest.mark.parametrize(
    ("configured", "identifier", "reason"),
    [
        (KNOWN, NEW, "unlisted_receipt"),
        (NEW, None, "unlisted_target"),
        (NEW, KNOWN, "ambiguous"),
    ],
)
def test_detail_and_timeline_agree_with_separate_final_receipt(
    tmp_path, catalog, monkeypatch, configured, identifier, reason
):
    store = Store(tmp_path)
    epoch = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)",
            [
                (k, "true")
                for k in (
                    "monitor_enabled",
                    "inference_enabled",
                    "receipts_enabled",
                    "features_enabled",
                )
            ]
            + [("monitor_since", dump(epoch))],
        )
    monkeypatch.setattr("amo.reply_display._gray_models", lambda: frozenset())
    origin = "http://127.0.0.1:18765"
    scores = {k: 1 / 34 for k in catalog["labels"]}
    match = {"catalog_shares": scores, "weak": True, "text_scope": "ambiguous"}
    monkeypatch.setattr("amo.reply_similarity.match_stored", lambda *_: match)
    event = Event(
        event_id=str(uuid4()),
        client="codex",
        source="live",
        conversation_id=str(uuid4()),
        message_id=str(uuid4()),
        observed_at=datetime.now(UTC).isoformat(),
        phase="final",
        sequence=1,
        metadata={"rollout_audited": True, "configured_model": configured},
        text="合成答复。" * 15,
    )
    rec = ingest(
        store,
        event,
        background_epoch=epoch,
        private_only=True,
        response_receipt={"response_model": identifier} if identifier else None,
    )["record"]
    assert rec.get("response_model") == identifier
    rid = rec["id"]
    with closing(TestClient(create_app(store, 18765), base_url=origin)) as client:
        client.headers["authorization"] = "Bearer " + store.pair(
            store.pairing(), origin
        )
        detail = client.get("/api/records/" + rid).json()
        timeline = client.post("/api/timeline/behavior", json={"ids": [rid]}).json()[
            rid
        ]
        assert (
            timeline.pop("catalog_scope")
            == detail["catalog_scope"]
            == {"reason": reason}
        )
        assert detail["catalog_shares"] == scores
        assert (
            detail["behavior_summary"]
            == timeline
            == model_summary({"historical_match": match}, rollouts_enabled=False)
        )
