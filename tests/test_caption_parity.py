"""Synthetic end-to-end comparison of the live caption and the archived score."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from amo.engine import ingest, without_monitor_footer
from amo.reply_link import reply_id, reply_url, stop_output
from amo.reply_similarity import historical_match, match_stored
from amo.reply_terms import term_counts
from amo.schema import Event
from amo.storage import Store, dump

BODY = (
    "本轮离线检查已结束。导入了两份配置，先核对了它们的名称和字段。"
    "一项检查仍在等待确认，完整结果可在对应的本地面板里查看。"
)
CITATION = """<oai-mem-citation>
<citation_entries>
MEMORY.md:12-15|note=[test notes]
examples/sample.md:1-2|note=[example]
</citation_entries>
<rollout_ids>
00000000-1234-5678-9abc-123456789abc
</rollout_ids>
</oai-mem-citation>"""


def footer(url):
    return (
        "[配置 demo · 步骤回报 demo · 指纹 demo-healthcare（30.1%）"
        f" · demo（28%）]({url})"
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("ids", [True, False])
def test_only_own_footer_is_removed_before_terminal_citation(monkeypatch, newline, ids):
    monkeypatch.setenv("AMO_PORT", "19876")
    rid = "a" * 32
    caption = footer(f"http://127.0.0.1:19876/#reply/{rid}")
    text = f"{BODY}\n\n{caption}\n\n{CITATION}\n"
    if not ids:
        text = text.replace("00000000-1234-5678-9abc-123456789abc\n", "")
    text = text.replace("\n", newline)
    assert without_monitor_footer(text, rid) == BODY
    for original in (
        text.replace(caption, "普通段落"),
        text.replace(rid, "b" * 32),
        text.replace("127.0.0.1", "example.com"),
        text.replace("19876", "18765"),
        text.replace("配置 demo", "正文链接"),
        text.replace("MEMORY.md:12-15|note=[test notes]", "引用示例"),
        text.replace("</rollout_ids>", ""),
        text.replace(caption, caption + newline + "另外一段正文"),
        text + "尾注",
    ):
        assert without_monitor_footer(original, rid) == original


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_active_and_ingested_reply_have_identical_catalog_scores(
    tmp_path, monkeypatch, newline
):
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    monkeypatch.delenv("AMO_MODEL_ALIASES", raising=False)
    store = Store(tmp_path)
    thread, turn = str(uuid4()), str(uuid4())
    now = datetime.now(UTC)
    start = (now - timedelta(minutes=1)).isoformat()
    epoch = (now - timedelta(minutes=2)).isoformat()
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(epoch))],
        )
    path = tmp_path / "references" / "reply-controls-v1.json"
    path.parent.mkdir(exist_ok=True)
    path.touch()
    key = next(iter(term_counts(BODY)))
    marker = next(iter(term_counts("citation")))
    terms = {"weights": {key: [1, 1, -1], marker: [1, -4, 4]}, "bias": [0, 0]}
    panel = {"id": "a" * 64, "labels": ["demo", "demo-healthcare"], "terms": terms}
    doc = {
        "format": "amo-reply-controls-v1",
        "source_kind": "codex_controlled",
        "source_label": "demo",
        "version": "test",
        "samples": [],
    }
    model = {"ensemble": {"catalog": panel, "terms": dict(terms, id="b" * 64)}}
    monkeypatch.setattr("amo.reply_similarity._load_snapshot", lambda _: (doc, model))
    rid = reply_id(store, thread, turn)
    with store.db() as db:
        index = SimpleNamespace(db=db, key=store.key, settings=store.settings(db))
        sample = BODY + "\n\n**合成** · 校验正文\n\n| A | B |\n|---|---|\n| 3 | 4 |"
        preview = historical_match(
            index, thread, turn, {"state": "active", "started_at": start}, draft=sample
        )
    assert preview["catalog_shares"]["demo"] > 0.8
    caption = footer(reply_url(store, thread, turn))
    event = Event(
        event_id="synthetic-live",
        client="codex",
        source="live",
        conversation_id=store.key(thread),
        message_id=turn,
        phase="final",
        sequence=1,
        timing={"started_at": start},
        observed_at=now,
        text=f" \n{sample}\n\n{caption}\n\n{CITATION}".replace("\n", newline),
    )
    result = ingest(store, event, background_epoch=epoch, private_only=True)
    assert result["accepted"]
    with store.db() as db:
        index = SimpleNamespace(db=db, key=store.key, settings=store.settings(db))
        final = match_stored(index, rid)
        assert (
            db.execute("SELECT raw FROM replies WHERE id=?", (rid,)).fetchone()[0]
            is None
        )
    assert final["catalog_shares"] == preview["catalog_shares"]
    assert result["record"]["features"]["length_chars"] == len(sample)
    assert result["record"]["caption_models"] == [
        {"name": "demo-healthcare", "percent": 30.1, "gray": False},
        {"name": "demo", "percent": 28, "gray": False},
    ]
    assert "caption_models" not in result["record"]["features"]
    assert caption not in dump(result["record"])


def test_caption_models_are_bound_to_record_and_catalog(monkeypatch):
    from amo.engine import _caption_models, _split_monitor_footer

    monkeypatch.setenv("AMO_PORT", "18765")
    rid = "b" * 32
    url = "http://127.0.0.1:18765/#reply/" + rid
    text = BODY + "\n" + footer(url).replace("30.1%）", "30.1%）【灰测】")
    labels = ["demo", "demo-healthcare"]
    _, caption = _split_monitor_footer(text, rid)
    assert _caption_models(caption, labels)[0]["gray"]
    assert not _split_monitor_footer(text, "c" * 32)[1]
    assert not _caption_models(caption, ["demo"])
    assert not _caption_models(caption.replace("30.1", "200"), labels)
    assert not _caption_models(caption.replace("30.1", "12.2"), labels)
    assert not _caption_models(caption.replace("30.1", "95.2"), labels)
    assert not _caption_models(caption.replace("demo-healthcare", "demo"), labels)
    assert not _caption_models("步骤回报 demo · 其他内容", labels)


def test_stop_receipt_after_citation_checks_exact_reply(monkeypatch):
    url = "http://127.0.0.1:18765/#reply/" + "a" * 32
    event = {
        "hook_event_name": "Stop",
        "session_id": str(uuid4()),
        "turn_id": str(uuid4()),
    }
    monkeypatch.setattr("amo.reply_display.gray_names", lambda _: [])
    monkeypatch.setattr(
        "amo.reply_snapshot.snapshot",
        lambda *_args, **_kwargs: {"detail_url": url, "response_model": "demo"},
    )
    text = f"{BODY}\n\n{footer(url)}\n\n{CITATION}"
    assert stop_output(dict(event, last_assistant_message=text)) == {
        "systemMessage": "AMO · 终稿响应体 demo"
    }
    wrong = text.replace("a" * 32, "b" * 32)
    assert not stop_output(dict(event, last_assistant_message=wrong))
