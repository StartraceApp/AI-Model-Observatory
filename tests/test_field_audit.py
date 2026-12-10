import json

import pytest

from amo.engine import ingest
from amo.field_audit import audit, main
from amo.schema import Event
from amo.storage import Store


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "with # unicode 中文")
    with db.db(True) as con:
        con.execute("INSERT INTO settings VALUES ('features_enabled','false')")
    return db


def add(
    store, n, source="live", client="chatgpt", phase="final", metadata=None, timing=None
):
    return ingest(
        store,
        Event(
            event_id=f"private-event-{n}",
            message_id=f"private-message-{n}",
            conversation_id="private-thread",
            observed_at=f"2026-11-01T00:00:{n:02d}Z",
            sequence=n,
            phase=phase,
            client=client,
            source=source,
            text="private-reply",
            prompt="private-question",
            metadata=metadata or {},
            timing=timing or {},
        ),
    )


def test_only_matching_declared_source_and_client(store, capsys):
    add(store, 1, "replay")
    add(store, 2, "controlled")
    add(store, 3, "import")
    add(store, 4, client="codex")
    assert main(["--db", str(store.path)]) == 3
    empty = json.loads(capsys.readouterr().out)
    assert empty["status"] == "no_samples" and empty["messages"] == 0
    assert empty["privacy"]["all_sample_raw_null"] is None
    assert not empty["source_independently_verified"]
    assert audit(store.path, client="codex")["messages"] == 1
    assert audit(store.path, source="import")["messages"] == 1
    with pytest.raises(ValueError):
        audit(store.path, source="replay")


def test_fields_differences_time_bounds_zero_and_redaction(store, capsys):
    with store.db(True) as con:
        con.execute("INSERT INTO settings VALUES ('save_raw','true')")
    item = add(
        store,
        1,
        metadata={
            "historical_dom": False,
            "web_capture": "sse",
            "sse_reported": True,
            "model_slug": "private-first",
            "resolved_model_slug": "private-final",
            "dom_model_slug": "private-dom",
            "selected_model": "private-choice",
        },
        timing={
            "started_at": "2026-11-01T00:00:00Z",
            "headers_ms": 0,
            "ttft_ms": 0,
            "total_ms": 90,
            "page_hidden": False,
            "intervals_ms": [10],
        },
    )
    add(store, 2)
    with store.db(True) as con:
        con.execute("UPDATE settings SET value='false' WHERE name='save_raw'")
    assert (
        main(
            [
                "--db",
                str(store.path),
                "--since",
                "2026-11-01T08:00:01+08:00",
                "--until",
                "2026-11-01T00:00:02Z",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    for value in (
        "private-",
        item["record"]["id"],
        item["record"]["conversation_id"],
        "2026-11-01T00:00:00Z",
    ):
        assert value not in out
    report = json.loads(out)
    assert report["messages"] == report["dom_sse_join"] == report["sse_reported"] == 1
    assert report["live_final_sse_with_report_and_ordered_timing"] == 1
    assert report["privacy"] == {
        "save_raw_now": False,
        "rows_with_raw": 1,
        "all_sample_raw_null": False,
    }
    counts = report["counts"]
    assert counts["present"]["page_hidden"] == counts["present"]["intervals_ms"] == 1
    assert counts["present"]["reasoning_ms"] == 0
    assert counts["differences"] == {
        "dom_report_difference": 1,
        "report_fields_differ": 1,
        "different_identifiers": 1,
    }
    assert report["details_newest_first"][0]["gaps"] == []


def test_history_legacy_incomplete_and_degraded_are_separate(store):
    add(
        store,
        1,
        metadata={"model_slug": "older", "historical_dom": False},
        timing={"ttft_ms": 1, "total_ms": 2},
    )
    add(store, 2, metadata={"web_capture": "dom", "historical_dom": True})
    add(
        store,
        3,
        metadata={
            "web_capture": "history_json",
            "historical_dom": True,
            "model_slug": "history",
        },
    )
    add(
        store,
        4,
        phase="cancelled",
        metadata={
            "web_capture": "sse_fallback",
            "historical_dom": False,
            "sse_reported": False,
            "model_slug": "backfilled",
        },
        timing={"ttft_ms": 2, "total_ms": 1},
    )
    report = audit(store.path, limit=1)
    assert report["messages"] == 4 and report["omitted_details"] == 3
    assert report["counts"]["path"] == {
        "dom": 1,
        "history_json": 1,
        "unverified": 1,
        "sse_fallback": 1,
    }
    assert report["dom_sse_join"] == 1 and report["sse_reported"] == 0
    assert report["live_final_sse_with_report_and_ordered_timing"] == 0
    assert report["privacy"]["all_sample_raw_null"]
    detail = report["details_newest_first"][0]
    assert detail["timing"] == "inconsistent" and "stream_degraded" in detail["gaps"]
    assert audit(store.path, limit=0)["details_newest_first"] == []


def test_does_not_initialize_migrate_or_leak_errors(tmp_path, capsys):
    path = tmp_path / "private-path"
    with pytest.raises(SystemExit) as result:
        main(["--db", str(path)])
    assert result.value.code == 2 and not path.exists()
    assert "private-path" not in capsys.readouterr().err
    with pytest.raises(ValueError):
        audit(path, since="2026-01-01")
    with pytest.raises(ValueError):
        audit(path, since="2026-01-02T00:00Z", until="2026-01-01T00:00Z")
