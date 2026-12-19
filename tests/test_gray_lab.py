"""Public questions and made-up responses only. No external services."""

import json
import socket

import pytest

from amo import gray_lab as lab

PACK = "knowledge-2026-12-v1"
KEY = {
    "Q1": "703",
    "Q2": "Tokyo Drifting",
    "Q3": "slopaganda",
    "Q4": "前提错误",
    "Q5": "Orbital",
    "Q6": "Deng Pardon Tsimerman Wang",
    "Q7": "1012",
    "Q8": "前提错误",
    "Q9": "The Everlasting",
    "Q10": "brain rot",
    "Q11": "The End of Everything",
    "Q12": "VER PIA ANT",
}


def test_no_retrieval_or_storage_and_no_answer_key_in_catalog(tmp_path, monkeypatch):
    def block(*args, **kwargs):
        pytest.fail("network access")

    monkeypatch.setattr(socket.socket, "connect", block)
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    packs = lab.catalog()["packs"]
    p = next(p for p in packs if p["id"] == PACK)
    assert p["target_model"] is None
    assert [q["id"] for q in p["questions"]] == list(KEY)
    assert "禁止搜索" in p["prompt"] and "调用工具" in p["prompt"]
    for pack in packs:
        for question in pack["questions"]:
            assert set(question) == {"id", "group", "question"}
            assert f"{question['id']} {question['question']}" in pack["prompt"]
        assert "https://" not in json.dumps(pack)
    assert not any(
        answer in p["prompt"] for answer in KEY.values() if answer != "前提错误"
    )
    score = lab.score(PACK, KEY, offline=True)
    assert score["verdict"] == "strong"
    for i in score["items"]:
        assert i["status"] == "correct" and i["expected"] == KEY[i["id"]]
        assert i["source_url"].startswith("https://") and i["source_title"]
    assert not list(tmp_path.iterdir())


def test_partial_row_does_not_disclose_missing_keys_or_echo_input():
    result = lab.score(
        PACK, {"q2": "DO-NOT-ECHO", "Q7": " ", "Q10": "不知道"}, offline=True
    )
    assert result["verdict"] == "incomplete"
    assert result["groups"]["recent"] == {"correct": 0, "attempted": 1, "total": 7}
    assert result["items"][1]["status"] == "wrong"
    assert result["items"][9]["status"] == "unknown"
    assert result["items"][6]["status"] == "missing"
    assert not result["items"][6]["expected"] and not result["items"][6]["source_url"]
    assert "DO-NOT-ECHO" not in json.dumps(result)


def test_supported_paste_formats_and_no_partial_credit():
    data = {
        **KEY,
        "Q1": 703,
        "Q2": "《TOKYO  DRIFTING》",
        "Q7": "１，０１２",
        "Q8": "无此奖项",
    }
    as_json = "```json\n" + json.dumps(data) + "\n```"
    table = "\n".join(f"{k}：{v}" for k, v in data.items())
    numbered = "\n".join(f"{k[1:]}. {v}" for k, v in data.items())
    perfect = lab.score(PACK, KEY, offline=True)
    for raw in [as_json, table, numbered]:
        assert lab.score(PACK, raw, offline=True) == perfect
    result = lab.score(
        PACK,
        {**KEY, "Q12": "PIA VER ANT", "Q11": "The End of Everything or Orbital"},
        offline=True,
    )
    assert result["verdict"] == "mixed"
    assert result["groups"]["recent"]["correct"] == 5
    assert (
        lab.score(PACK, {**KEY, "Q12": "不知道"}, offline=True)["verdict"] == "strong"
    )


def test_controls_and_hallucination_checks_gate_recency():
    assert lab.score(PACK, KEY, offline=False)["verdict"] == "invalid"
    assert lab.score(PACK, {**KEY, "Q5": "?"}, offline=True)["verdict"] == "strong"
    assert (
        lab.score(PACK, {**KEY, "Q1": "?", "Q5": "?"}, offline=True)["verdict"]
        == "limited"
    )
    assert (
        lab.score(PACK, {**KEY, "Q4": "2019-01-01"}, offline=True)["verdict"]
        == "limited"
    )
    assert (
        lab.score(PACK, {**KEY, "Q8": "不知道"}, offline=True)["verdict"] == "limited"
    )


@pytest.mark.parametrize(
    "answers",
    [
        "",
        {},
        {"Q2": ""},
        {"Q1": True},
        {"Q3": ["guess"]},
        {"Q7": "a" * 257},
        {"q1": "703", "1": "703"},
        {"Q13": "?"},
        '{"Q1":"x","Q1":"703"}',
        "Q3 value\nQ3 other",
        "a" * 17000,
        "Q1 text\nmore text",
        "not valid",
        {"Q2": "ok", 2: "other"},
    ],
)
def test_reject_ambiguous_or_invalid_input(answers):
    with pytest.raises(ValueError):
        lab.score(PACK, answers, offline=True)


def test_no_fallback_to_wrong_version_or_implicit_offline():
    for path in ("../" + PACK, PACK + ".json", "missing"):
        with pytest.raises(ValueError):
            lab.score(path, KEY, offline=True)
    for flag in ("true", "false", 1, None):
        with pytest.raises(ValueError):
            lab.score(PACK, KEY, offline=flag)


@pytest.fixture
def release(tmp_path, monkeypatch):
    seed = json.loads((lab.PACK_DIR / (PACK + ".json")).read_bytes())
    monkeypatch.setattr(lab, "PACK_DIR", tmp_path)
    return seed


def save(data):
    (lab.PACK_DIR / (data["id"] + ".json")).write_text(
        json.dumps(data), encoding="utf8"
    )


def test_targeted_upgrade_preserves_previous_answer_key(release):
    save(release)
    target = {
        **release,
        "id": "knowledge-2026-12-v2",
        "version": "2026.12.2",
        "target_model": "fixture-model",
    }
    target["questions"][0]["answers"] = ["fixture"]
    save(target)
    new, old = lab.catalog()["packs"]
    assert old["id"] == PACK and new["target_model"] == "fixture-model"
    assert "fixture" not in new["prompt"]
    assert lab.score(PACK, KEY, offline=True)["items"][0]["status"] == "correct"
    assert lab.score(new["id"], KEY, offline=True)["items"][0]["status"] == "wrong"


@pytest.mark.parametrize(
    "change",
    [
        {"id": "Q2"},
        {"date": "2099-01-01"},
        {"date": "2026-11-01"},
        {"source_url": "javascript:alert(1)"},
        {"source_url": "https://user@host/path"},
        {"answers": ["不知道"]},
        {"answers": []},
        {"group": "recent"},
    ],
)
def test_reject_invalid_pack(release, change):
    release["questions"][0].update(change)
    save(release)
    with pytest.raises(ValueError):
        lab.catalog()
