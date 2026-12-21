"""Compare synthetic previews with all access to Codex conversation files denied."""

import io
import json
import sys
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest

from amo.background import configure
from amo.monitor_capture import SessionTails, epoch_from
from amo.reference_setup import SOURCE, install
from amo.reply_snapshot import draft_snapshot, main, snapshot
from amo.storage import Store, dump


def test_stdin_refuses_any_transcript_argument(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amo",
            str(uuid4()),
            "--thread",
            str(uuid4()),
            "--transcript",
            "never.jsonl",
            "--draft-stdin",
        ],
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


@pytest.mark.skipif(not SOURCE.exists(), reason="requires bundled 34-model reference")
def test_body_only_catalog_parity_before_and_after_scan(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "amo"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    store = Store()
    install(store.root)
    # A simulated post-opt-in turn must start strictly after the epoch, even
    # on Windows hosts where two clock reads can return the same timestamp.
    now = datetime.now(UTC)
    since = (now - timedelta(seconds=2)).isoformat()
    with store.db(True) as db, monkeypatch.context() as clock:
        clock.setattr("amo.background.now", lambda: since)
        configure(db, {"monitor_enabled": True})
        settings, epoch = store.settings(db), epoch_from(db)
    thread, turn = str(uuid4()), str(uuid4())
    root = tmp_path / "codex/sessions"
    path = root / "2026/01/01/rollout-example.jsonl"
    path.parent.mkdir(parents=True)
    rows = [
        ("session_meta", {"id": thread, "source": "cli", "thread_source": "user"}),
        ("event_msg", {"type": "task_started", "turn_id": turn}),
        ("turn_context", {"turn_id": turn, "model": "fixture-a"}),
        ("event_msg", {"type": "user_message", "message": "ignored synthetic input"}),
    ]
    path.write_text(
        "".join(
            dump(
                {
                    "timestamp": (
                        now - timedelta(seconds=1) if i == 0 else now
                    ).isoformat(),
                    "type": kind,
                    "payload": payload,
                }
            )
            + "\n"
            for i, (kind, payload) in enumerate(rows)
        ),
        encoding="utf8",
    )
    texts = (
        "我检查了日志，发现导出时把空日期当成了今天。现在保留空值，旧文件也能打开。两份样表都跑过了，行数和总金额与原表一致。",
        "先打开设置，选择左侧的通知，再把声音关掉。这样会保留桌面弹窗，重要消息依然能看到。想恢复声音，随时把这个开关打开即可。",
        "这两次用的题目不同，样本量也不一样。先用同一组新题做对照，再分别统计三款模型的命中次数，这样才能看出是哪一款变化最大。",
        "如果报错只在第一次启动时出现，可以先检查启动顺序。我在空目录里重跑了三次，发现服务还没准备好，页面就已经开始拉取数据了。",
    )
    baseline = [snapshot(thread, turn, path, draft=text) for text in texts]

    def forbidden(*args, **kwargs):
        pytest.fail("preview tried to load session metadata")

    for name in (
        "session_root",
        "rollout_path",
        "logged_models",
        "receipts",
        "snapshot",
    ):
        monkeypatch.setattr("amo.reply_snapshot." + name, forbidden)

    for scanned in (False, True):
        if scanned:
            assert SessionTails(store, root, epoch).scan(settings, Event()) == (0, 0)
            root.rename(tmp_path / "offline-fixtures")
        for original, text in zip(baseline, texts):
            observed = draft_snapshot(thread, turn, draft=text, configured="fixture-b")
            expected = original["historical_match"]["catalog_shares"]
            assert len(expected) == 34
            assert observed["historical_match"]["catalog_shares"] == expected
            assert observed["detail_url"] == original["detail_url"]
            assert observed["configured_model"] == (
                "fixture-a" if scanned else "fixture-b"
            )
            assert not observed.get("reported_model")
            assert not observed.get("fingerprint_warning")
            assert text not in dump(observed)
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 0
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(texts[0].encode())))
    monkeypatch.setattr(
        sys, "argv", ["amo", turn, "--thread", thread, "--draft-stdin", "--json"]
    )
    main()
    output = json.loads(capsys.readouterr().out)
    assert output["behavior_summary"] == baseline[0]["behavior_summary"]
    assert texts[0] not in dump(output)
