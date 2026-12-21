"""Exercise the same synthetic turn before and after the background capture."""

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from amo.api import create_app
from amo.background import configure
from amo.ml.features import extract
from amo.monitor_capture import SessionTails
from amo.reply_link import reply_id, reply_url
from amo.reply_snapshot import draft_snapshot, format_snapshot, snapshot
from amo.reply_terms import term_counts
from amo.storage import Store, dump

BODY = "A synthetic fixture comparing three independent text profiles. " * 9
SPECIALISTS = ["small-a", "small-b"]
WIDE = [*SPECIALISTS, "additional"]


def _personal(*args, partial=False, **kwargs):
    return {
        "scheme": "A",
        "uses_metadata": False,
        "calibration_scope": "matching_prefix" if partial else "full_response",
        "status": "known",
        "reason": "unique_supported_candidate",
        "label": "personal",
        "candidates": ["personal"],
        "probabilities": {"personal": 0.99, "alternate": 0.01},
    }


def _library(store, monkeypatch, winner):
    # Use the real term scorer with just one synthetic feature per vocabulary.
    key = next(iter(term_counts(BODY)))
    catalog = {
        "id": "a" * 64,
        "labels": WIDE,
        "terms": {
            "bias": [0, 0, 0],
            "weights": {key: [1, *(4 if label == winner else 0 for label in WIDE)]},
        },
    }
    artifact = {
        "labels": SPECIALISTS,
        "source_version": "test",
        "ensemble": {
            "catalog": catalog,
            "terms": {"id": "b" * 64, "bias": [0, 0], "weights": {key: [1, 2, 0]}},
        },
    }
    document = {
        "format": "amo-reply-controls-v1",
        "source_kind": "codex_controlled",
        "source_label": "Fixture",
        "version": "test",
        "samples": [
            {"features": extract(BODY), "configured_model": name, "prompt_id": "p"}
            for name in SPECIALISTS
        ],
    }
    reference = {
        "pool": "controlled_reference",
        "method": "style_ensemble",
        "version": "test",
        "labels": ["small-a"],
        "candidate_shares": {"small-a": 0.8, "small-b": 0.2},
        "samples_by_config": {"small-a": 1, "small-b": 1},
    }
    for path in ("references/reply-controls-v1.json", "models/codex/active.json"):
        file = store.root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text("{}", encoding="utf8")
    monkeypatch.setattr("amo.ml.predict", _personal)
    monkeypatch.setattr(
        "amo.reply_similarity._load_snapshot", lambda _: (document, artifact)
    )
    monkeypatch.setattr(
        "amo.reply_style.predict_reference", lambda *_: reference.copy()
    )
    monkeypatch.setattr(
        "amo.reply_explanation.explain_score", lambda e, f, i: {"share": (0.8, 0.2)[i]}
    )


def test_resumed_desktop_footer_uses_only_the_live_attempt(
    tmp_path, monkeypatch, capsys
):
    import os
    import sys

    from amo.receipt_cache import save_event

    sessions = tmp_path / "codex" / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(sessions.parent))
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "amo"))
    monkeypatch.setenv("AMO_PORT", "18765")
    store = Store()
    _library(store, monkeypatch, "additional")
    for module in ("amo.reply_snapshot", "amo.monitor_capture"):
        monkeypatch.setattr(module + ".logged_models", lambda *_: [])
        monkeypatch.setattr(module + ".receipts", lambda *_: {})
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
        settings = store.settings(db)
        epoch = json.loads(
            db.execute(
                "SELECT value FROM settings WHERE name='monitor_since'"
            ).fetchone()[0]
        )

    thread, old, new = (str(uuid4()) for _ in range(3))
    path = sessions / "2026/01/01/rollout-resumed.jsonl"
    path.parent.mkdir(parents=True)

    def append(outer, **payload):
        with path.open("a", encoding="utf8") as f:
            f.write(
                dump(
                    {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "type": outer,
                        "payload": payload,
                    }
                )
                + "\n"
            )

    append("session_meta", id=thread, source="vscode", originator="Codex Desktop")
    append("event_msg", type="task_started", turn_id=old)
    append("turn_context", model="old", turn_id=old)
    append("event_msg", type="model_rerouted", turn_id=old, to_model="old-report")
    append(
        "token_usage_record",
        thread_id=thread,
        turn_id=old,
        response_id="resp_old",
        model="old",
    )
    assert save_event({"id": "resp_old", "model": "old-step"})
    append("event_msg", type="turn_aborted", turn_id=old, reason="interrupted")
    append(
        "event_msg",
        type="task_started",
        turn_id=new,
        root_turn_id=new,
        turn_attribution={
            "turn_id": new,
            "turn_trigger": "resume_interrupted_task",
            "root_turn_id": new,
            "parent_turn_id": None,
            "initiating_agent_path": None,
        },
    )
    append("turn_context", model="selected", turn_id=new)
    append(
        "token_usage_record",
        thread_id=thread,
        turn_id=new,
        response_id="resp_step",
        model="selected",
    )
    assert save_event({"id": "resp_step", "model": "new-step"})

    # HTTP grants, Stop and lookups without a draft never follow another ID.
    assert (
        snapshot(thread, old, path, draft=BODY, data_root=store.root)["state"]
        == "cancelled"
    )
    assert snapshot(thread, old, path, stop_receipt=True) is None
    assert snapshot(thread, old, path, desktop_preview=True)["state"] == "cancelled"
    active = snapshot(thread, old, path, draft=BODY, desktop_preview=True)
    line = format_snapshot(active)
    assert active["state"] == "active" and active["requested_models"] == ["selected"]
    assert (
        "步骤回报 new-step" in line
        and "指纹 additional（" in line
        and "old" not in line
    )
    assert line.endswith(f"]({reply_url(store, thread, new)})")
    assert active == snapshot(thread, new, path, draft=BODY) | {
        "elapsed_ms": active["elapsed_ms"]
    }

    tails = SessionTails(store, sessions, epoch)
    assert tails.scan(settings, Event()) == (1, 0)
    assert (
        format_snapshot(draft_snapshot(thread, old, draft=BODY, desktop_preview=True))
        == line
    )
    if os.name == "nt":
        from amo.reply_snapshot import main

        with monkeypatch.context() as cli:
            cli.setattr(
                "amo.reply_snapshot._read_console_line", lambda _: BODY.encode()
            )
            cli.setattr(
                "amo.reply_snapshot.rollout_path",
                lambda *_: pytest.fail("transcript lookup"),
            )
            cli.setattr(sys.stdin, "isatty", lambda: True)
            cli.setattr(
                sys,
                "argv",
                ["amo", old, "--thread", thread, "--draft-stdin", "--console-json"],
            )
            cli.setenv("CODEX_THREAD_ID", thread)
            main()
            assert capsys.readouterr().out.splitlines() == ["AMO_READY", line]
            cli.setenv("CODEX_THREAD_ID", str(uuid4()))
            main()
            assert (
                capsys.readouterr()
                .out.strip()
                .endswith(f"]({reply_url(store, thread, old)})")
            )

    append(
        "token_usage_record",
        thread_id=thread,
        turn_id=new,
        response_id="resp_final",
        model="selected",
    )
    assert save_event(
        {"id": "resp_final", "model": "new-final", "terminal": True, "final": True}
    )
    append(
        "event_msg",
        type="task_complete",
        turn_id=new,
        last_agent_message=BODY.rstrip() + "\n\n" + line,
    )
    assert tails.scan(settings, Event()) == (1, 0)
    assert (
        snapshot(thread, old, path, draft=BODY, desktop_preview=True)["state"]
        == "cancelled"
    )
    final = snapshot(thread, new, path)
    assert final["state"] == "final" and final["response_model"] == "new-final"
    assert final["behavior_summary"] == active["behavior_summary"]
    with store.db() as db:
        row = db.execute(
            "SELECT raw,record FROM replies WHERE id=?", (reply_id(store, thread, new),)
        ).fetchone()
        assert row[0] is None
        record = json.loads(row[1])
        assert record["features"]["length_chars"] == len(BODY.rstrip())
        assert record["response_model"] == "new-final"
        assert record["caption_models"][0]["name"] == "additional"


@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.parametrize("winner", ["additional", "small-a"])
def test_catalog_follows_one_turn_across_caption_and_dashboard(
    tmp_path, monkeypatch, reported, winner
):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "amo"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("AMO_PORT", "18765")
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    monkeypatch.delenv("AMO_MODEL_ALIASES", raising=False)
    store = Store()
    _library(store, monkeypatch, winner)
    for module in ("amo.reply_snapshot", "amo.monitor_capture"):
        monkeypatch.setattr(
            module + ".logged_models", lambda *_: ["server"] if reported else []
        )

    start = datetime.now(UTC) - timedelta(seconds=10)
    epoch = (start - timedelta(seconds=1)).isoformat()
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
        db.execute(
            "UPDATE settings SET value=? WHERE name='monitor_since'", (dump(epoch),)
        )
        settings = store.settings(db)

    thread, turn = str(uuid4()), str(uuid4())
    sessions = tmp_path / "codex" / "sessions"
    path = sessions / "2026/01/01/rollout-fixture.jsonl"
    path.parent.mkdir(parents=True)

    def append(kind, stamp=start, **data):
        with path.open("a", encoding="utf8") as f:
            f.write(
                dump({"type": kind, "timestamp": stamp.isoformat(), "payload": data})
                + "\n"
            )

    append("session_meta", source="cli", id=thread, thread_source="user")
    append("event_msg", type="task_started", turn_id=turn)
    append("turn_context", model="server", turn_id=turn)
    active = snapshot(thread, turn, path, draft=BODY)
    caption = format_snapshot(active)
    assert SessionTails(store, sessions, epoch).scan(settings, Event()) == (0, 0)
    with monkeypatch.context() as guard:

        def forbidden(*args, **kwargs):
            pytest.fail("draft scoring accessed Codex session data")

        for name in (
            "session_root",
            "rollout_path",
            "logged_models",
            "receipts",
            "snapshot",
        ):
            guard.setattr("amo.reply_snapshot." + name, forbidden)
        isolated = draft_snapshot(thread, turn, draft=BODY)
        assert isolated["behavior_summary"] == active["behavior_summary"]
        assert isolated["detail_url"] == active["detail_url"]
        assert not isolated.get("reported_model")
    assert active["state"] == "active"
    if not reported:
        assert active["prediction"]["label"] == "personal"
    assert ("本轮回报 server" in caption) == reported
    assert f"指纹 {winner}（" in caption and "personal" not in caption
    assert caption.endswith(f"]({reply_url(store, thread, turn)})")
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 0

    append(
        "event_msg",
        start + timedelta(seconds=2),
        type="task_complete",
        turn_id=turn,
        last_agent_message=BODY.rstrip() + "\n\n" + caption,
    )
    assert SessionTails(store, sessions, epoch).scan(settings, Event()) == (1, 0)
    rid = reply_id(store, thread, turn)
    with store.db() as db:
        raw, encoded = db.execute(
            "SELECT raw,record FROM replies WHERE id=?", (rid,)
        ).fetchone()
        assert raw is None and "synthetic fixture" not in encoded
        record = json.loads(encoded)
        assert record["inference"]["label"] == "personal"
        assert (
            record["features"]["usable_tokens"]
            == extract(BODY.rstrip())["usable_tokens"]
        )
        assert record["features"]["catalog_evidence"]["id"] == "a" * 64

    origin = "http://127.0.0.1:18765"
    # Skip service lifespan to keep the monitor and update worker offline.
    with closing(TestClient(create_app(store, 18765), base_url=origin)) as client:
        client.headers["authorization"] = "Bearer " + store.pair(
            store.pairing(), origin
        )
        timeline = client.post("/api/timeline/behavior", json={"ids": [rid]}).json()[
            rid
        ]
        resource = f"/api/records/{rid}"
        detail = client.get(resource, params={"explain": "additional"}).json()
        small = client.get(resource, params={"explain": "small-a"}).json()
    final = snapshot(thread, turn, path)
    assert final["state"] == "final"
    assert active["behavior_summary"] == final["behavior_summary"] == timeline
    assert detail["behavior_summary"] == timeline
    assert detail["model_summary"] == active["model_summary"]
    assert detail["model_summary"]["source"] == ("reported" if reported else "inferred")
    shares = detail["catalog_shares"]
    assert set(shares) == set(WIDE)
    assert max(shares, key=shares.get) == winner
    assert timeline["models"][0]["percent"] == round(shares[winner] * 100, 1)
    assert "catalog_evidence" not in detail["features"]
    for result, model in [(detail, "additional"), (small, "small-a")]:
        info = result["match_explanation"]
        assert info["model"] == model and info["scope"] == "catalog"
        score = info["score"]
        assert score["classes"] == len(WIDE)
        assert score["share"] == shares[model]
        assert score["baseline"] + sum(
            p["delta"] for p in score["parts"]
        ) == pytest.approx(shares[model])
