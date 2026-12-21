"""Entirely synthetic ranking inputs. No profile or network access."""

import pytest

from amo.ml.features import extract, sanitize
from amo.rank_text import clean_rank_text
from amo.schema import reply_body


def test_link_retains_chinese_after_destination_and_excludes_its_contents():
    sentence = "这段文字说明后来发生了什么。"
    raw = "[说明](https://example.test/r?id=123456)" + sentence
    assert sentence not in reply_body(raw)
    cleaned = clean_rank_text(raw)
    assert cleaned == "[说明]()" + sentence
    assert clean_rank_text("[说明](http://example.test/another)" + sentence) == cleaned
    assert clean_rank_text(cleaned) == cleaned


@pytest.mark.parametrize(
    "prefix",
    [
        "https://example.test/name)",
        "[说明](https://example.test/name(",
        r"[说明](https://example.test/name\)",
        "[说明](https://example.test/(nested))",
        "[说明](https://example.test/name)query=",
    ],
)
def test_ambiguous_boundary_still_scrubs_whole_url(prefix):
    assert "隐去后文" not in clean_rank_text(prefix + "隐去后文")


def test_normalize_only_long_mixed_runs(monkeypatch):
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    start = "这一段文字详细解释用户在本机查看"
    end = "请求结果时需要注意的影响以及如何恢复之前的状态"
    mixed = start + "API" + end
    assert not sanitize(mixed)
    clean = clean_rank_text(mixed)
    assert start in clean and end in clean
    assert extract(clean)["usable_tokens"] >= 32
    assert sanitize(clean) == clean
    for text in (start + end, "简单API调用", "A plain sentence.", "价格从6.2到6.3。"):
        assert clean_rank_text(text) == text


@pytest.mark.parametrize(
    "model",
    [
        "6.2-sol",
        "6.3 Astra",
        "6.2_ASTRA_HEALTHCARE",
        "chat-latest",
        "gpt-6.3-astra",
        "GPT 6.2 Sol",
    ],
)
def test_no_explicit_model_hints(model):
    assert clean_rank_text(f"本轮报告{model}但还需核对。") == "本轮报告 但还需核对。"


def test_identity_and_credentials_stay_filtered(monkeypatch):
    monkeypatch.setenv("AMO_MODEL_ALIASES", "HiddenAlias")
    prose = "并且" * 18
    mixed = prose + "API" + prose
    for text in (
        "password=" + mixed,
        "授权码：" + mixed,
        "密钥：6.2-sol" + mixed,
        "Bearer " + mixed,
        "我是" + mixed,
        "x" + prose,
        prose + "_123",
        prose + "M" * 35 + prose,
        prose + "X3y" + prose,
        prose + "eyJ" + prose,
        prose + "AKIA" + prose,
        "HiddenAlias",
    ):
        assert clean_rank_text(text) in ("", "[已过滤]")
    raw = "[说明](https://example.test/details)这是后续的说明。密钥：" + mixed
    assert clean_rank_text(raw) == "[说明]()这是后续的说明。"
    assert "HiddenAlias" not in clean_rank_text("说明HiddenAlias现在的工作情况。")
