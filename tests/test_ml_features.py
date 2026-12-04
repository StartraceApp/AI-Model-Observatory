import json

from amo.ml import extract, predict, prefixes, sanitize


def test_anonymous_features_and_timing(monkeypatch):
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    monkeypatch.setenv("AMO_MODEL_ALIASES", "CustomModel123")
    text = "我是私有模型。Hello example@domain.com CustomModel123 sk-testsecret88888888\n## 计划\n首先检查，然后完成。"
    f = extract(
        text,
        "请写 Python 代码",
        {
            "ttft_ms": 100,
            "total_ms": 1100,
            "intervals_ms": [0, 50, 3000, None],
            "network_ms": -2,
            "model_slug": "hidden-example",
        },
        [
            {"name": "private_search", "status": "failed"},
            {"name": "web", "status": "ok"},
        ],
    )
    payload = json.dumps(f, ensure_ascii=False, allow_nan=False)
    for value in (
        "私有模型",
        "example@domain.com",
        "CustomModel123",
        "testsecret",
        "hidden-example",
        "private_search",
    ):
        assert value not in payload
    assert f["task"] == "code"
    assert f["tools"]["tool_retries"] == 1
    assert f["timing"]["chars_per_second"] == len(sanitize(text))
    assert "network_ms" not in f["timing"]
    assert f["behavior"]["heading"] > 0
    assert f["behavior"]["planning"] > 0
    assert "ttft_ms" not in f["behavior"]


def test_prefixes_multilingual_and_code():
    text = "汉" * 128 + "a" * 512
    assert [n for n, _ in prefixes(text)] == [64, 128, 256]
    assert all(extract(t)["estimated_tokens"] == n for n, t in prefixes(text))
    assert not list(prefixes("ok"))
    answer = "\x60\x60\x60python\ndef add(a, b):\n    return a+b\n\x60\x60\x60"
    assert extract(answer)["behavior"]["python_FunctionDef"] == 1
    assert extract("{}", "output JSON")["behavior"]["json_valid"] == 1


def test_unavailable_encoder_and_missing_model(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_ENCODER_DIR", str(tmp_path))
    f = extract("private answer", "", {}, [])
    assert f["semantic_status"].startswith("unavailable")
    assert not f["semantic"]
    assert predict(f, "chatgpt", tmp_path)["status"] == "insufficient"
    assert predict(f, "../other", tmp_path)["status"] == "insufficient"
