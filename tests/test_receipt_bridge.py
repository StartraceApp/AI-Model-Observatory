"""No credentials, no live model calls, and no access to the desktop profile."""

import json
import os
import secrets
import subprocess
import sys
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from amo import receipt_bridge as bridge
from amo.background import configure
from amo.engine import without_monitor_footer
from amo.monitor_policy import ReadOnlyIndex
from amo.observed import launch_env
from amo.receipt_cache import TTL, combine, observed, prune, save_event
from amo.reply_compare import comparison_caption
from amo.storage import Store

RID = "resp_fresh_example"
OUT = {
    "role": "assistant",
    "type": "message",
    "phase": "final_answer",
    "content": ["private text"],
}


def envelope(event, *, ws=False):
    source = "tungstenite::protocol" if ws else "codex_api::sse::responses"
    prefix = "Received message " if ws else "SSE event: "
    return (
        json.dumps(
            {
                "target": "log" if ws else source,
                "level": "TRACE",
                "fields": {"log.target": source, "message": prefix + json.dumps(event)},
            }
        ).encode()
        + b"\n"
    )


def completed(output=None, **kw):
    return {
        "type": "response.completed",
        "response": {
            "id": RID,
            "model": "body",
            "status": "completed",
            "output": [OUT] if output is None else output,
            **kw,
        },
    }


@pytest.mark.parametrize("ws", [False, True])
def test_only_incoming_valid_frames_and_content_never_reaches_queue(ws, monkeypatch):
    valid = envelope(completed(), ws=ws)
    monkeypatch.setattr(bridge, "_MAX_LINE", len(valid) + 1)
    bad = b"{" + b" " * len(valid) + valid
    saved = []
    bridge.consume(
        BytesIO(
            bad
            + valid.replace(b"TRACE", b"DEBUG")
            + valid.replace(b"Received message " if ws else b"SSE event: ", b"Sent ")
            + valid
        ),
        saved.append,
    )
    assert saved == [{"id": RID, "model": "body", "terminal": True, "final": True}]


def test_split_frames_tools_conflicts_and_bad_model():
    saved = []
    collector = bridge.Collector(saved.append)
    collector.feed(
        envelope(
            {"type": "response.created", "response": {"id": RID, "model": "first"}}
        )
    )
    collector.feed(
        envelope({"type": "response.output_item.done", "response_id": RID, "item": OUT})
    )
    assert not saved
    collector.feed(envelope(completed([], model="second")))
    assert saved[-1]["routing_conflict"] and saved[-1]["final"]
    for item in [
        {"type": "function_call"},
        dict(OUT, phase="commentary"),
        dict(OUT, end_turn=False),
    ]:
        collector.feed(envelope(completed([item])))
        assert not saved[-1]["terminal"] and not saved[-1]["final"]
    before = len(saved)
    collector.feed(envelope(completed(model="not a model")))
    collector.feed(envelope(completed(status="incomplete")))
    assert len(saved) == before


@pytest.mark.parametrize("ws", [True, False])
def test_backend_fingerprint_crosses_bridge_only_on_matching_completion(tmp_path, ws):
    store = Store(tmp_path)
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
    start = datetime.now(UTC)
    collector = bridge.Collector(lambda item: save_event(item, root=tmp_path))
    collector.feed(
        envelope(
            {
                "type": "response.created",
                "response": {"id": RID, "system_fingerprint": "fp_unique"},
            },
            ws=ws,
        )
    )
    collector.feed(
        envelope(
            completed(
                [{"type": "function_call"}],
                id="resp_helper",
                system_fingerprint="fp_ignored",
            ),
            ws=ws,
        )
    )
    collector.feed(envelope(completed(), ws=ws))
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, tmp_path)

        def fetch(ids, final=True):
            return observed(index, ids, start, datetime.now(UTC), final=final)

        assert fetch([RID], False) == {"step_model": "body"}
        assert fetch(["resp_helper"]) == {}
        assert fetch([RID, "resp_helper"]) == {}
        assert fetch(["resp_helper", RID]) == {
            "system_fingerprint": "fp_unique",
            "response_model": "body",
        }
        collector.feed(envelope(completed(system_fingerprint="fp_different"), ws=ws))
        assert fetch([RID]) == {"fingerprint_conflict": True, "response_model": "body"}
        rows = index.db.execute(
            "SELECT state FROM cursors WHERE id GLOB 'bg:receipt-v1:*'"
        ).fetchall()
        assert "fp_ignored" not in str(rows) and "private text" not in str(rows)
        assert combine(
            {"response_model": "X", "system_fingerprint": "fp_1"},
            {"response_model": "Y"},
        ) == {"routing_conflict": True}
        assert combine(
            {"system_fingerprint": "fp_1"}, {"system_fingerprint": "fp_2"}
        ) == {"fingerprint_conflict": True}


@pytest.mark.parametrize(
    "status, expected",
    [
        ("restart", "重启 Codex 接收回执"),
        ("unattached", "回执未接入"),
        ("repair", "回执入口异常"),
        ("listening", "待终稿回执"),
        ("disabled", "回执已关闭"),
    ],
)
def test_desktop_help_is_not_part_of_the_fingerprint(status, expected):
    sample = {
        "configured_model": "M",
        "model_summary": {"source": "configured"},
        "receipt_connection": status,
    }
    line = comparison_caption(sample)
    assert line == "配置 M · " + expected
    assert (
        without_monitor_footer(
            "text\n["
            + line
            + "](http://127.0.0.1:"
            + os.environ.get("AMO_PORT", "18765")
            + "/#reply/id)",
            "id",
        )
        == "text"
    )
    assert comparison_caption(dict(sample, step_model="N")) == "配置 M · 步骤回报 N"


@pytest.mark.skipif(os.name != "nt", reason="Windows profile event")
def test_profile_active_status_expires_with_last_handle(tmp_path):
    assert not bridge.bridge_active(tmp_path)
    with ExitStack() as stack:
        bridge._mark_bridge(stack, tmp_path)
        assert bridge.bridge_active(tmp_path)
        assert not bridge.bridge_active(tmp_path / "other")
    assert not bridge.bridge_active(tmp_path)


def test_cache_uses_exact_latest_id_epoch_and_policy(tmp_path):
    store = Store(tmp_path)
    data = {
        "id": RID,
        "model": "body",
        "terminal": True,
        "final": True,
        "prompt": "never store",
    }
    assert not save_event(data, root=tmp_path)
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
    start = datetime.now(UTC)
    end = start + timedelta(seconds=2)
    assert save_event(data, root=tmp_path, now=end)
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, tmp_path)
        row = index.db.execute(
            "SELECT id,state FROM cursors WHERE id GLOB 'bg:receipt-v1:*'"
        ).fetchone()
        assert RID not in str(row) and "never store" not in str(row)
        assert observed(index, [RID], start, end, final=False) == {"step_model": "body"}
        assert observed(index, [RID, "resp_next"], start, end, final=True) == {}
        assert observed(index, ["resp_other", RID], start, end, final=True) == {
            "response_model": "body"
        }
        assert save_event(dict(data, model="changed"), root=tmp_path, now=end)
        assert observed(index, [RID], start, end, final=True) == {
            "routing_conflict": True
        }
        with store.db(True) as db:
            prune(db, end + TTL + timedelta(seconds=1))
        assert not observed(index, [RID], start, end, final=True)
        assert save_event(dict(data, terminal=False), root=tmp_path, now=end)
        assert not observed(index, [RID], start, end, final=True, witnessed=True)
        with store.db(True) as db:
            configure(db, {"rollouts_enabled": False})
        assert save_event(data, root=tmp_path, now=end)
        with store.db(True) as db:
            configure(db, {"receipts_enabled": False})
        assert not save_event(data, root=tmp_path, now=end)
        with store.db(True) as db:
            configure(db, {"rollouts_enabled": True})
        assert not save_event(data, root=tmp_path, now=end)
        with store.db(True) as db:
            configure(db, {"receipts_enabled": True})
        assert not observed(index, [RID], start, end, final=False)
        with store.db(True) as db:
            configure(db, {"store_vectors": True})
        assert not save_event(data, root=tmp_path)
    assert combine({"response_model": "A"}, {"response_model": "B"}) == {
        "routing_conflict": True
    }


def test_split_retains_a_legacy_receipt_opt_out(tmp_path):
    store = Store(tmp_path)
    with store.db(True) as db:
        assert store.settings(db)["receipts_enabled"]
        db.execute("INSERT INTO settings VALUES ('rollouts_enabled','false')")
        assert not store.settings(db)["receipts_enabled"]
        configure(db, {"rollouts_enabled": True})
    with Store(tmp_path).db(True) as db:
        assert not store.settings(db)["receipts_enabled"]
        configure(db, {"receipts_enabled": True, "rollouts_enabled": False})
        assert store.settings(db)["receipts_enabled"]
        assert not store.settings(db)["rollouts_enabled"]


def test_caption_and_footer_keep_intermediate_evidence_separate():
    label = comparison_caption(
        {
            "configured_model": "A",
            "step_model": "B",
            "model_summary": {"source": "configured"},
        }
    )
    assert label == "配置 A · 步骤回报 B"
    assert (
        without_monitor_footer(
            "text\n["
            + label
            + "](http://127.0.0.1:"
            + os.environ.get("AMO_PORT", "18765")
            + "/#reply/id)",
            "id",
        )
        == "text"
    )


def test_desktop_launch_flags_are_scoped_and_keep_argv():
    assert bridge._is_app_server(
        [
            "-c",
            "features.code_mode_host=true",
            "app-server",
            "--analytics-default-enabled",
        ]
    )
    assert bridge._is_app_server(["app-server", "-c", "a=b"])
    assert bridge._is_app_server(["--config=a=b", "app-server"])
    for args in [
        [],
        ["-c", "app-server"],
        ["exec", "app-server"],
        ["app-server", "generate-ts"],
        ["app-server", "--help"],
        ["--version"],
    ]:
        assert not bridge._is_app_server(args)
    parent = {"untouched": "1"}
    child = launch_env(parent, "bridge.exe", "codex.exe")
    assert "RUST_LOG" not in child and parent == {"untouched": "1"}
    assert (
        child["AMO_RECEIPT_CLI"] == "codex.exe"
        and child["CODEX_CLI_PATH"] == "bridge.exe"
    )
    with pytest.raises(ValueError):
        launch_env(child, "another.exe", "codex.exe")


@pytest.mark.skipif(os.name != "nt", reason="Windows desktop launch acknowledgement")
def test_desktop_launch_confirmation_is_process_scoped():
    nonce = secrets.token_hex(16)
    with bridge.launch_event(nonce) as (kernel, handle):
        bridge._signal_launch(secrets.token_hex(16))
        assert kernel.WaitForSingleObject(handle, 0) == 258
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "from amo.receipt_bridge import _signal_launch; import sys; _signal_launch(sys.argv[1])",
                nonce,
            ],
            check=True,
            timeout=15,
        )
        assert kernel.WaitForSingleObject(handle, 1000) == 0
