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
@pytest.mark.parametrize(
    "mark",
    [
        "",
        " · 难 以区分",
        " · 难以　区分",
        " · 难以区\u00a0分",
        " · 弱 倾向",
        " · 难以区分 · 近期双测 demo",
        " · 弱倾向 · 综合参考 demo【灰测】",
        " · 难以区分 · 近期TraceOne demo",
        " · 难以区分 · 近期数字 demo",
        " · 难以区分 · 近期专测分歧",
    ],
)
def test_active_and_ingested_reply_have_identical_catalog_scores(
    tmp_path, monkeypatch, newline, mark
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
        sample = (
            BODY
            + "\n这段连续的中文说明专门用于确认在没有任何空格或标点的情况下仍可参加评分。"
            + "核对API结果。\n\n**合成** · 校验正文\n\n| A | B |\n|---|---|\n| 3 | 4 |"
        )
        preview = historical_match(
            index, thread, turn, {"state": "active", "started_at": start}, draft=sample
        )
    assert preview["catalog_shares"]["demo"] > 0.8
    caption = footer(reply_url(store, thread, turn)).replace("](", mark + "](")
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
    assert result["record"]["footer_present"] is True
    with store.db() as db:
        index = SimpleNamespace(db=db, key=store.key, settings=store.settings(db))
        final = match_stored(index, rid)
        assert (
            db.execute("SELECT raw FROM replies WHERE id=?", (rid,)).fetchone()[0]
            is None
        )
    assert final["catalog_shares"] == preview["catalog_shares"]
    assert result["record"]["features"]["length_chars"] == len(sample)
    assert result["record"]["features"]["usable_tokens"] > 100
    assert result["record"]["caption_models"] == [
        {"name": "demo-healthcare", "percent": 30.1, "gray": False},
        {"name": "demo", "percent": 28, "gray": False},
    ]
    assert result["record"]["caption_weak"] is bool(mark)
    assert bool(result["record"].get("caption_tentative")) == ("倾向" in mark)
    assert "caption_models" not in result["record"]["features"]
    assert caption not in dump(result["record"])


def test_footer_status_uses_latest_bound_link_even_without_a_ranking(tmp_path):
    from amo.hook_review import _last_footer

    store = Store(tmp_path)
    thread = str(uuid4())
    now = datetime.now(UTC)
    epoch = (now - timedelta(minutes=2)).isoformat()
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(epoch))],
        )
    assert _last_footer(store) == "none"
    previous = ""
    for sequence, kind in enumerate(("own", "other", "no_link"), start=1):
        turn = str(uuid4())
        link = reply_url(store, thread, turn)
        suffix = (
            ""
            if kind == "no_link"
            else f"\n\n[demo（配置）]({link if kind == 'own' else previous})"
        )
        stamp = now - timedelta(seconds=10 - sequence)
        event = Event(
            event_id=f"synthetic-{sequence}",
            client="codex",
            source="live",
            phase="final",
            sequence=sequence,
            conversation_id=store.key(thread),
            message_id=turn,
            timing={"started_at": stamp.isoformat()},
            observed_at=stamp,
            text=BODY + suffix,
        )
        result = ingest(store, event, background_epoch=epoch, private_only=True)
        assert result["accepted"]
        assert "caption_models" not in result["record"]
        assert result["record"]["footer_present"] is (kind == "own")
        assert _last_footer(store) == ("seen" if kind == "own" else "missing")
        previous = link


def test_padding_fix_is_limited_to_a_valid_local_footer(monkeypatch):
    from amo.engine import _caption_models, _split_monitor_footer

    monkeypatch.setenv("AMO_PORT", "18765")
    rid = "b" * 32
    target = f"(http://127.0.0.1:18765/#reply/{rid})"
    body = BODY + "\n\n难 以区分 · 普通 模型 （例）"
    line = "[配置 demo · 步 骤回报 demo · 指 纹 demo （72.8% ） 【灰 测】 ·  难 以区分 · ⚠ 回报 不符]"
    text = body + "\n" + line + target
    clean, caption = _split_monitor_footer(text, rid)
    assert clean == body and "难以区分" in caption
    both = text.replace("⚠ 回报 不符", "提示 多轮指纹偏离，建议核对")
    assert without_monitor_footer(both, rid) == body
    assert without_monitor_footer(both.replace("提示 多轮", "提 示 多 轮"), rid) == body
    assert _caption_models(caption, ["demo"]) == [
        {"name": "demo", "percent": 72.8, "gray": True}
    ]
    for other in (
        text.replace(rid, "e" * 32),
        text.replace("127.0.0.1", "example.org"),
        text.replace("指 纹", "个人说明"),
        text.replace("难 以区分 · ⚠", "难判断 · ⚠"),
        text + "\n别的正文",
    ):
        assert without_monitor_footer(other, rid) == other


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


def test_weak_label_survives_without_becoming_part_of_scored_text(monkeypatch):
    from amo.engine import _caption_models, _split_monitor_footer
    from amo.reply_compare import behavior_summary, comparison_caption
    from amo.reply_display import model_caption

    monkeypatch.setenv("AMO_PORT", "18765")
    weak = behavior_summary(
        {
            "catalog_shares": {"first": 0.39, "second": 0.33, "third": 0.28},
            "weak": True,
        },
        rollouts_enabled=False,
    )
    line = comparison_caption(
        {
            "configured_model": "A",
            "step_model": "B",
            "model_summary": weak,
            "behavior_summary": weak,
            "reminders_enabled": False,
        }
    )
    assert line.endswith("指纹 first（39%） · second（33%） · 难以区分")
    rid = "a" * 32
    link = f"(http://127.0.0.1:18765/#reply/{rid})"
    clean, caption = _split_monitor_footer(
        f"{BODY}\n\n[{line}]{link}\n\n{CITATION}", rid
    )
    assert clean == BODY
    assert [
        m["name"] for m in _caption_models(caption, ["first", "second", "third"])
    ] == ["first", "second"]
    assert without_monitor_footer(f"{BODY}\n[{model_caption(weak)}]{link}", rid) == BODY
    assert "难以区分" not in model_caption({**weak, "weak": False})
    tentative = behavior_summary(
        {
            "catalog_shares": {"first": 0.79, "second": 0.21},
            "weak": True,
            "tentative": True,
        }
    )
    assert model_caption(tentative) == "first（79%） · 弱倾向"
    assert (
        without_monitor_footer(f"{BODY}\n[{model_caption(tentative)}]{link}", rid)
        == BODY
    )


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
