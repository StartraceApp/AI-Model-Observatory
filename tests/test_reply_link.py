import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from amo.reply_link import (
    CAPTION_PATH,
    _console_instructions,
    _draft_instructions,
    caption_grant,
    caption_target,
    reply_context,
    reply_url,
)
from amo.storage import Store


@pytest.fixture
def monitored_chat(tmp_path, monkeypatch):
    store = Store(tmp_path / "amo")
    sessions = tmp_path / "codex" / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("AMO_HOME", str(store.root))
    monkeypatch.setenv("AMO_PORT", "18775")
    monkeypatch.setenv("CODEX_HOME", str(sessions.parent))
    with store.db(True) as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('monitor_enabled','true')")
    thread = str(uuid4())
    path = sessions / "rollout-fixture.jsonl"
    header = {"type": "session_meta", "payload": {"id": thread, "source": "cli"}}
    path.write_text(json.dumps(header) + "\n", encoding="utf8")
    return store, {
        "hook_event_name": "UserPromptSubmit",
        "transcript_path": str(path),
        "session_id": thread,
        "turn_id": str(uuid4()),
    }


@pytest.mark.skipif(os.name != "nt", reason="Windows verbatim paths")
def test_desktop_verbatim_session_path_preserves_link_and_root_boundary(monitored_chat):
    _, event = monitored_chat
    path = Path(event["transcript_path"])
    expected = reply_context(event)
    assert expected
    event["transcript_path"] = "\\\\?\\" + str(path)
    assert reply_context(event) == expected
    outside = path.parent.parent / path.name
    outside.write_bytes(path.read_bytes())
    event["transcript_path"] = "\\\\?\\" + str(outside)
    assert reply_context(event) == {}


def test_desktop_draft_hint_survives_snapshot_and_link(monitored_chat, monkeypatch):
    from amo.background import reset_epoch
    from amo.reply_snapshot import format_snapshot, snapshot

    store, event = monitored_chat
    with store.db(True) as db:
        reset_epoch(db)
    path = Path(event["transcript_path"])
    thread, turn = event["session_id"], event["turn_id"]
    stamp = datetime.now(UTC).isoformat()
    with path.open("w", encoding="utf8") as stream:
        for kind, payload in (
            (
                "session_meta",
                {"id": thread, "source": "vscode", "originator": "Codex Desktop"},
            ),
            ("event_msg", {"type": "task_started", "turn_id": turn}),
            ("turn_context", {"model": "configured", "turn_id": turn}),
        ):
            stream.write(
                json.dumps({"timestamp": stamp, "type": kind, "payload": payload})
                + "\n"
            )
    monkeypatch.setattr("amo.reply_snapshot.logged_models", lambda *args: [])
    monkeypatch.setattr("amo.reply_display.gray_names", lambda names: [])
    monkeypatch.setattr("amo.receipt_setup.connection_state", lambda root: "restart")
    item = snapshot(thread, turn, transcript=path, draft="example")
    caption = format_snapshot(item)
    assert "重启 Codex 接收回执" in caption
    assert "回报未捕获" not in caption
    assert caption.endswith("](" + reply_url(store, thread, turn) + ")")


def test_stop_message_after_reply_before_task_complete(monitored_chat, monkeypatch):
    from amo.background import configure, reset_epoch
    from amo.receipt_cache import save_event
    from amo.reply_link import reply_url, stop_output

    store, base = monitored_chat
    with store.db(True) as db:
        reset_epoch(db)
    thread, turn = base["session_id"], base["turn_id"]
    url = reply_url(store, thread, turn)
    e = {
        **base,
        "hook_event_name": "Stop",
        "last_assistant_message": "example\n[AMO](" + url + ")",
    }

    def add(kind, **kw):
        data = {
            "timestamp": datetime.now(UTC).isoformat(),
            "type": kind,
            "payload": {"turn_id": turn, "thread_id": thread, **kw},
        }
        with Path(base["transcript_path"]).open("a", encoding="utf8") as f:
            f.write(json.dumps(data) + "\n")

    add("event_msg", type="task_started")
    add("turn_context", model="expected")
    add("event_msg", type="model_reroute", from_model="expected", to_model="other")
    add("token_usage_record", response_id="resp_step", model="expected")
    monkeypatch.setattr("amo.reply_display.gray_names", lambda names: [])
    monkeypatch.setattr("amo.reply_link.time.sleep", lambda s: None)
    assert save_event({"id": "resp_step", "model": "tool", "terminal": False})
    assert stop_output(e) == {}
    add("token_usage_record", response_id="resp_last", model="expected")
    assert save_event(
        {"id": "resp_last", "model": "confirmed", "terminal": True, "final": True}
    )
    assert stop_output(e) == {
        "systemMessage": "AMO · 终稿响应体 confirmed · 与请求不符"
    }
    import subprocess
    import sys

    reply = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-m", "amo.reply_link", "--receipt"],
        input=json.dumps(e).encode(),
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert not reply.stderr
    assert json.loads(reply.stdout) == stop_output(e)
    assert not stop_output(dict(e, stop_hook_active=True))
    assert not stop_output(dict(e, turn_id=str(uuid4())))
    assert not stop_output(dict(e, last_assistant_message="plain code"))
    assert not stop_output(dict(e, session_id=str(uuid4())))
    with store.db(True) as db:
        configure(db, {"desktop_reminders": False})
    assert stop_output(e) == json.loads(reply.stdout)
    with store.db(True) as db:
        configure(db, {"reply_reminders": False, "desktop_reminders": True})
    assert not stop_output(e)
    from amo.reply_snapshot import format_snapshot, snapshot

    caption = format_snapshot(snapshot(thread, turn, base["transcript_path"]))
    assert "配置 expected" in caption and "⚠" not in caption and url in caption
    with store.db(True) as db:
        configure(db, {"reminders_enabled": False, "reply_reminders": True})
    assert not stop_output(e)


def test_stop_link_only_supplement_is_local_and_bound(monitored_chat, monkeypatch):
    from amo import reply_snapshot
    from amo.reply_link import stop_output

    store, base = monitored_chat
    thread, turn = base["session_id"], base["turn_id"]
    url = reply_url(store, thread, turn)
    receipt = {"detail_url": url, "reported_model": "demo"}
    monkeypatch.setattr(reply_snapshot, "snapshot", lambda *a, **kw: receipt)
    monkeypatch.setattr("amo.reply_link.time.sleep", lambda _: None)
    monkeypatch.setattr("amo.reply_display.gray_names", lambda _: [])
    event = {**base, "hook_event_name": "Stop", "prompt": "excluded"}
    calls = []

    def score(sid, tid, *, draft):
        calls.append((sid, tid, draft))
        return {
            "detail_url": url,
            "behavior_summary": {
                "source": "inferred",
                "weak": True,
                "models": [{"name": "other", "percent": 31.8, "gray": False}],
            },
        }

    monkeypatch.setattr(reply_snapshot, "draft_snapshot", score)
    body = "这是一条独立的测试回复。"
    link = f"[demo（配置）]({url})"
    text = body + "\r\n\r\n" + link
    e = dict(event, last_assistant_message=text)
    assert stop_output(e) == {
        "systemMessage": "AMO · 终稿型号头 demo · 指纹 other（31.8%） · 难以区分"
    }
    assert calls == [(thread, turn, body)]
    calls.clear()
    for sample in (
        text.replace("demo（配置）", "demo（31.8%）"),
        text.replace("demo（配置）", "回报 demo · 指纹 demo（31.8%）"),
        text.replace("demo（配置）", "普通链接"),
        text.replace(url, url + "0"),
        link,
    ):
        assert "指纹" not in str(stop_output(dict(e, last_assistant_message=sample)))
    assert not stop_output(dict(e, agent_type="subagent"))
    assert not stop_output(dict(e, stop_hook_active=True))
    assert not calls
    receipt.pop("reported_model")
    assert stop_output(e) == {"systemMessage": "AMO · 指纹 other（31.8%） · 难以区分"}
    receipt["response_model"] = "body"
    monkeypatch.setattr(reply_snapshot, "draft_snapshot", lambda *a, **kw: None)
    assert stop_output(e) == {"systemMessage": "AMO · 终稿响应体 body"}

    def fail(*a, **kw):
        raise ValueError("invalid evidence")

    monkeypatch.setattr(reply_snapshot, "draft_snapshot", fail)
    assert stop_output(e) == {"systemMessage": "AMO · 终稿响应体 body"}
    receipt["routing_conflict"] = True
    assert "冲突" in stop_output(e)["systemMessage"]


def test_footer_uses_one_clickable_line_for_this_turn(monitored_chat):
    store, base = monitored_chat
    thread = base["session_id"]
    for model, label in [
        ("", "模型未知"),
        ("test-model", "test-model（配置）"),
    ]:
        turn = str(uuid4())
        event = {**base, "turn_id": turn, "model": model}
        text = reply_context(event)["hookSpecificOutput"]["additionalContext"]
        rid = store.key(store.key("codex", "live", store.key(thread)), turn)
        url = f"http://127.0.0.1:18775/#reply/{rid}"
        assert text.endswith(f"备用行：[{label}]({url})")
        assert "耗时" not in text and "用时" not in text
        assert text.count("http://") == 1
        assert f"amo.reply_snapshot {turn} --thread {thread}" in text
        assert "--preview" in text and "--transcript" not in text
        assert "Markdown 链接时原样输出" in text
        assert "成功但无输出时省略指标行" in text
        assert "纯代码、结构化输出" in text
        assert "--draft-stdin" not in text

    pointer = store.root / "models" / "codex" / "active.json"
    pointer.parent.mkdir(parents=True)
    pointer.write_text("fixture pointer, never opened by hook", encoding="utf8")
    text = reply_context(event)["hookSpecificOutput"]["additionalContext"]
    assert text.count("--draft-stdin") == 1
    if os.name == "nt":
        assert "--console-json" in text and "AMO_READY" in text
        assert "AMO-Reply " not in text and CAPTION_PATH not in text
    else:
        assert "http://127.0.0.1:18775/api/reply-caption" in text
    assert "不要读取或传入用户输入、思考过程、工具输出或聊天记录" in text
    assert text.count(url) == 1
    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('inference_enabled','false')"
        )
    text = reply_context(event)["hookSpecificOutput"]["additionalContext"]
    assert "--draft-stdin" not in text and "amo.reply_snapshot" in text
    assert CAPTION_PATH not in text


@pytest.mark.parametrize("automatic", [False, True], ids=["explicit", "automatic"])
def test_user_branch_footer_and_snapshot_share_explicit_scope(
    monitored_chat, monkeypatch, automatic
):
    from datetime import timezone

    from amo.monitor_policy import branch_setting, classification
    from amo.reply_snapshot import snapshot

    store, event = monitored_chat
    parent = str(uuid4())
    id_ = event["session_id"]
    created = datetime.now(UTC) - timedelta(minutes=5)
    path = Path(event["transcript_path"])
    meta = {
        "id": id_,
        "session_id": id_,
        "thread_source": "user",
        "source": "vscode",
        "timestamp": created.isoformat(),
        "history_mode": "paginated",
        "forked_from_id": parent,
        "forked_from_ordinal_exclusive": 10,
        "history_base": {
            "thread_id": parent,
            "end_ordinal_exclusive": 10,
            "end_byte_offset": 400,
        },
    }

    def write(header):
        rows = [{"type": "session_meta", "payload": header}]
        # Complete the inherited turn so only the time boundary excludes it.
        for tid, delta, kind in [
            (previous, -2, "task_started"),
            (previous, -1, "task_complete"),
            (event["turn_id"], 2, "task_started"),
        ]:
            rows.append(
                {
                    "timestamp": (created + timedelta(seconds=delta)).isoformat(),
                    "type": "event_msg",
                    "payload": {"type": kind, "turn_id": tid},
                }
            )
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")

    previous = str(uuid4())
    write(meta)
    monkeypatch.setattr("amo.reply_snapshot.logged_models", lambda *args: [])
    assert classification(meta) == "fork"
    assert reply_context(event) == {}
    with store.db(True) as db:
        db.execute(
            "INSERT INTO settings VALUES ('monitor_since',?)",
            (json.dumps((created - timedelta(hours=2)).isoformat()),),
        )
        if automatic:
            # Compare instants, not ISO strings. A local-time policy may use a
            # different offset than the UTC timestamps written by Codex.
            since = created.astimezone(timezone(timedelta(hours=8)))
            db.execute(
                "INSERT INTO settings VALUES ('monitor_user_branches_since',?)",
                (json.dumps(since.isoformat()),),
            )
        else:
            name = branch_setting(store, meta)
            assert name and id_ not in name and parent not in name
            db.execute("INSERT INTO settings VALUES (?, 'true')", (name,))
    expected = reply_url(store, id_, event["turn_id"])
    assert expected in reply_context(event)["hookSpecificOutput"]["additionalContext"]
    assert snapshot(id_, previous, path) is None
    assert snapshot(id_, event["turn_id"], path)["detail_url"] == expected
    assert reply_context(event | {"agent_id": "worker"}) == {}
    assert reply_context(event | {"session_id": parent}) == {}
    rejected = [
        {"thread_source": "agent_created_thread"},
        {"thread_source": None},
        {"source": "unknown"},
        {"source": {"subagent": {}}},
        {"agent_path": "/root/task"},
        {"parent_thread_id": parent},
        {"history_mode": "legacy"},
        {"session_id": parent},
        {"history_base": meta["history_base"] | {"thread_id": id_}},
        {"history_base": meta["history_base"] | {"end_byte_offset": -1}},
        {"forked_from_ordinal_exclusive": 11},
        {"timestamp": (created - timedelta(seconds=1)).isoformat()},
        {"timestamp": created.replace(tzinfo=None).isoformat()},
        {"timestamp": "invalid"},
    ]
    if not automatic:
        # A per-branch grant binds the exact pagination boundary.
        rejected.append(
            {"history_base": meta["history_base"] | {"end_byte_offset": 401}}
        )
    for changed in rejected:
        write(meta | changed)
        assert reply_context(event) == {}
        assert snapshot(id_, event["turn_id"], path) is None


def test_draft_transport_keeps_text_out_of_commands():
    console = _console_instructions(
        "& 'D:\\app folder\\python.exe' -I -m amo.reply_snapshot"
    )
    assert "tty:true" in console and "AMO_READY" in console
    assert "raw=JSON.stringify(draft)" in console and "chars:frame" in console
    assert "String(b*65536+a)+':'+raw" in console
    assert r"[^\x20-\x7e]" in console
    assert "padStart(4,'0')" in console and "'A1:'" in console
    assert "AMO-Reply " not in console and "Authorization" not in console
    assert "draft" not in console.split("cmd:", 1)[1].split("--draft-stdin", 1)[0]
    remote = _draft_instructions(
        ["python", "-I", "-m", "amo.reply_snapshot"], "fixture"
    )
    assert "redirect:'error'" in remote and "body:Buffer.from(draft,'utf8')" in remote
    assert "JSON.stringify" in remote and "shell:false" in remote
    assert "input:Buffer.from(draft,'utf8')" in remote


def test_caption_grant_expires_and_is_bound_to_a_single_turn(
    monitored_chat, monkeypatch
):
    store, event = monitored_chat
    thread, turn = event["session_id"], event["turn_id"]
    monkeypatch.setattr("amo.reply_link.time.time", lambda: 1_800_000_000)
    auth = caption_grant(store, thread, turn)
    assert caption_target(store, auth) == (thread, turn)
    for key in (thread, turn):
        assert caption_target(store, auth.replace(key, str(uuid4()))) is None
    monkeypatch.setattr("amo.reply_link.time.time", lambda: 1_800_014_401)
    assert caption_target(store, auth) is None


def test_caption_service_scores_active_draft_without_saving_it(
    monitored_chat, monkeypatch
):
    from fastapi.testclient import TestClient

    from amo.api import create_app
    from amo.ml.features import extract

    store, event = monitored_chat
    thread, turn = event["session_id"], event["turn_id"]
    start = datetime.now(UTC) - timedelta(seconds=60)
    path = Path(event["transcript_path"])
    with path.open("a", encoding="utf8") as stream:
        for kind, fields in (
            ("event_msg", {"type": "task_started"}),
            ("turn_context", {"model": "selected"}),
        ):
            stream.write(
                json.dumps(
                    {
                        "type": kind,
                        "timestamp": start.isoformat(),
                        "payload": {"turn_id": turn, **fields},
                    }
                )
                + "\n"
            )

    def forbidden(*args, **kwargs):
        pytest.fail("draft scoring accessed Codex session data")

    for name in (
        "session_root",
        "rollout_path",
        "snapshot",
        "logged_models",
        "receipts",
    ):
        monkeypatch.setattr("amo.reply_snapshot." + name, forbidden)
    draft = "这是一个本地测试，统计这段内容的结构特征。每一份样本都有独立的标识。\n\n另外两段也已记录。"
    features = extract(draft)
    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('monitor_since',?)",
            (json.dumps((start - timedelta(hours=1)).isoformat()),),
        )
        for name in ("fixture-a", "fixture-b"):
            row = {
                "metadata": {"background_main": True, "configured_model": name},
                "features": features,
            }
            stamp = (start - timedelta(minutes=1)).isoformat()
            db.execute(
                """INSERT INTO replies(id,client,source,conversation_id,message_id,
                    observed_at,updated_at,sequence,phase,profile,record)
                    VALUES(?,'codex','live',?,?,?, ?,1,'final','fixture',?)""",
                (name, name, name, stamp, stamp, json.dumps(row)),
            )
    auth = caption_grant(store, thread, turn)
    if os.name != "nt":
        context = reply_context(event)["hookSpecificOutput"]["additionalContext"]
        auth = re.search(r'Authorization:"(AMO-Reply [^"]+)"', context)[1]
    url = reply_url(store, thread, turn)
    client = TestClient(create_app(store, 18775), base_url="http://127.0.0.1:18775")
    headers = {"Authorization": auth, "Content-Type": "text/plain;charset=utf-8"}
    assert client.post(CAPTION_PATH, content=draft).status_code == 401
    assert (
        client.post(
            CAPTION_PATH,
            headers=headers | {"Origin": "https://example.org"},
            content=draft,
        ).status_code
        == 403
    )
    assert client.get("/api/state", headers=headers).status_code == 401
    assert (
        client.post(CAPTION_PATH, headers=headers, content=b"\xff").status_code == 400
    )
    assert (
        client.post(CAPTION_PATH, headers=headers, content="a" * 500001).status_code
        == 413
    )
    from amo.monitor_capture import MainTail

    with store.db() as db:
        settings = store.settings(db)
    epoch = (start - timedelta(hours=1)).isoformat()
    header, *events = path.read_text(encoding="utf8").splitlines()
    path.write_text(
        json.dumps(dict(json.loads(header), timestamp=epoch))
        + "\n"
        + "\n".join(events)
        + "\n",
        encoding="utf8",
    )
    tail = MainTail(store, path, epoch)
    tail.read(settings, datetime.now(UTC))
    assert client.post(CAPTION_PATH, headers=headers, content="   ").text == ""
    response = client.post(CAPTION_PATH, headers=headers, content=draft)
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    assert (
        response.text
        == f"[配置 selected · 回报未捕获 · 指纹 fixture-a（100%） · fixture-b（100%）]({url})"
    )
    with path.open("a", encoding="utf8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "event_msg",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "payload": {
                        "type": "model_rerouted",
                        "turn_id": turn,
                        "to_model": "reported",
                    },
                }
            )
            + "\n"
        )
    tail.read(settings, datetime.now(UTC))
    assert (
        client.post(CAPTION_PATH, headers=headers, content=draft).text
        == f"[配置 selected · 本轮回报 reported · ⚠ 回报不符]({url})"
    )
    with store.db(True) as db:
        assert db.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        db.execute("UPDATE settings SET value='false' WHERE name='monitor_enabled'")
    assert client.post(CAPTION_PATH, headers=headers, content=draft).text == ""


def test_anonymous_history_enables_draft_only_within_monitor_coverage(monitored_chat):
    from amo.ml.features import extract

    store, event = monitored_chat
    stamp = datetime.now(UTC) - timedelta(minutes=1)
    epoch = stamp - timedelta(hours=1)
    record = {
        "metadata": {"background_main": True, "configured_model": "test-model"},
        "features": extract("This is a synthetic observation for a comparison. " * 12),
    }

    def instructions():
        return reply_context(event)["hookSpecificOutput"]["additionalContext"]

    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('monitor_since',?)",
            (json.dumps(epoch.isoformat()),),
        )
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,
                   observed_at,updated_at,sequence,phase,profile,record)
                   VALUES('fixture','codex','live','other','other',?,?,1,'final','fixture',?)""",
            (stamp.isoformat(), stamp.isoformat(), json.dumps(record)),
        )
    assert "--draft-stdin" in instructions()
    with store.db(True) as db:
        db.execute("UPDATE replies SET review='quarantined'")
    assert "--draft-stdin" not in instructions()
    with store.db(True) as db:
        db.execute("UPDATE replies SET review='pending'")
        db.execute(
            "UPDATE settings SET value=? WHERE name='monitor_since'",
            (json.dumps((stamp + timedelta(seconds=1)).isoformat()),),
        )
    assert "--draft-stdin" not in instructions()
