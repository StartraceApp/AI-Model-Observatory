import json
from datetime import UTC, datetime, timedelta

from amo.reply_display import model_summary
from amo.reply_snapshot import _desktop_preview_turn, format_snapshot, read_turn

START = datetime(2026, 1, 2, tzinfo=UTC)
TURN = "15ea09d5-619d-4813-a0af-765d739b7437"
OTHER = "a1b0f4ed-fa33-43e8-aa9a-19df0c61172f"


def entry(outer, **payload):
    return (
        json.dumps({"type": outer, "timestamp": START.isoformat(), "payload": payload})
        + "\n"
    ).encode()


def event(kind, owner=TURN, **fields):
    return entry("event_msg", type=kind, turn_id=owner, **fields)


def read(data, since=START):
    return read_turn(data, TURN, since, START + timedelta(seconds=8))


def test_active_snapshot_uses_exact_turn_and_never_promotes_a_selected_model():
    data = event("task_started") + entry("turn_context", turn_id=TURN, model="chosen")
    data += event("model_rerouted", OTHER, to_model="other")
    data += entry("response_item", type="task_complete", turn_id=TURN, duration_ms=1)
    data += event("task_complete", duration_ms=12)[:-1]  # still being appended
    assert read(data) == {
        "state": "active",
        "started_at": START.isoformat(),
        "configured_model": "chosen",
        "reported_model": None,
        "elapsed_ms": 8000,
    }
    assert format_snapshot(read(data)) == "chosen（配置）"
    assert read(data, START + timedelta(seconds=1)) is None


def test_terminal_snapshot_uses_reported_duration_and_remains_bound_to_turn():
    data = event("task_started") + event("model_rerouted", to_model="resolved")
    assert read(data)["reroute_count"] == 1
    data += event("task_complete", duration_ms=1450)
    data += event("task_started", OTHER) + event(
        "task_complete", OTHER, duration_ms=9999
    )
    result = read(data)
    assert result == {
        "state": "final",
        "started_at": START.isoformat(),
        "configured_model": None,
        "reported_model": "resolved",
        "total_ms": 1450,
    }
    assert format_snapshot(result) == "resolved（服务端）"


def test_preview_identifies_assisted_and_mixed_turns():
    data = event("task_started") + entry("turn_context", turn_id=TURN, model="first")
    data += event("item_completed", OTHER, item={"type": "SubAgentActivity"})
    assert "assisted" not in read(data)
    data += event("item_completed", item={"type": "SubAgentActivity"})
    data += entry("turn_context", turn_id=TURN, model="second")
    result = read(data)
    assert result["assisted"] and result["mixed_configuration"]


def test_non_echo_console_frame_preserves_unicode_and_rejects_invalid_input():
    import json

    import pytest

    from amo.reply_snapshot import _read_console_line

    class Console:
        def __init__(self, value):
            self.chars = iter(value + "\r")

        def kbhit(self):
            return True

        def getwch(self):
            return next(self.chars)

    sample = '模型、中文、\n新的一行。引号 " 和路径 D:\\目录\\文件。'
    frame = json.dumps(sample, ensure_ascii=False)[:-1] + '\ud83d\ude80"'
    assert _read_console_line(Console(frame)).decode() == sample + "🚀"
    assert (
        _read_console_line(Console(json.dumps(sample + "🚀"))).decode() == sample + "🚀"
    )
    import zlib

    sample += " · “第一项”和“第二项”，表格 | **42%** 🚀"
    encoded = json.dumps(sample, ensure_ascii=True)
    packet = f"A1:{zlib.adler32(encoded.encode('ascii'))}:{encoded}"
    assert _read_console_line(Console(packet)).decode() == sample
    for bad in (
        packet.replace(r"\u00b7", ""),
        packet.replace(r"\u201c", "").replace(r"\u201d", ""),
        packet.replace("42%", "43%"),
        packet.replace(r"\u00b7", "·"),
        "A1:0:" + encoded,
    ):
        with pytest.raises(ValueError):
            _read_console_line(Console(bad))
    for bad in ("{", "null", "42", '"\0"', '"\x03"', '"\x1a"'):
        with pytest.raises(ValueError):
            _read_console_line(Console(bad))
    console = Console("")
    console.kbhit = lambda: False
    with pytest.raises(TimeoutError):
        _read_console_line(console, timeout=0)


def test_missing_start_superseded_turn_and_aborted_turn():
    assert read(entry("turn_context", turn_id=TURN, model="chosen")) is None
    assert read(event("task_started") + event("task_started", OTHER)) is None
    assert read(event("task_started") + event("turn_aborted")) == {
        "state": "cancelled",
        "started_at": START.isoformat(),
        "configured_model": None,
        "reported_model": None,
    }


def test_desktop_preview_only_follows_consecutive_live_resumes():
    thread = "4f0d53a5-b370-45a0-be86-f1a627b22cb4"
    third = "794552d7-6151-47f1-9fd1-aaa1f7d53f31"

    def selected(data, since=START):
        return _desktop_preview_turn(
            data, thread, TURN, since, START + timedelta(seconds=8)
        )

    def resume(owner=OTHER, **changes):
        attribution = {
            "turn_id": owner,
            "root_turn_id": owner,
            "turn_trigger": "resume_interrupted_task",
            "parent_turn_id": None,
            "initiating_agent_path": None,
        }
        return event(
            "task_started",
            owner,
            root_turn_id=owner,
            turn_attribution=attribution | changes,
        )

    start = event("task_started") + event("user_message")
    interrupted = start + event("turn_aborted", reason="interrupted")
    live = interrupted + resume() + entry("turn_context", turn_id=OTHER)
    assert selected(live) == OTHER
    assert selected(live + entry("response_item", type="user_message")) == OTHER
    assert (
        selected(
            live + event("turn_aborted", OTHER, reason="interrupted") + resume(third)
        )
        == third
    )
    assert selected(live, START + timedelta(seconds=1)) == TURN
    for unrelated in (
        start + resume(),
        start + event("turn_aborted", reason="replaced") + resume(),
        start + event("turn_failed") + resume(),
        start + event("task_complete") + resume(),
        interrupted + event("task_started", OTHER),
        interrupted + resume(turn_trigger="composer"),
        interrupted + resume(turn_id=third),
        interrupted + resume(parent_turn_id=TURN),
        interrupted + resume(root_turn_id=TURN),
        interrupted + resume(initiating_agent_path="/root/other"),
        interrupted + event("user_message") + resume(),
        interrupted + entry("session_meta", id=third) + resume(),
        interrupted + resume() + entry("turn_context", turn_id=OTHER, thread_id=third),
        interrupted + entry("response_item", type="task_started", turn_id=OTHER),
        live + event("user_message", OTHER),
        live + event("task_complete", OTHER),
        live + event("task_started", third),
        live + event("task_started", third)[:-1],
        live + event("turn_aborted", OTHER, reason="interrupted"),
    ):
        assert selected(unrelated) == TURN


def test_visible_metrics_are_one_link_and_server_evidence_stays_first():
    result = read(event("task_started") + event("model_reroute", to_model="served"))
    result["detail_url"] = "http://127.0.0.1:18765/#reply/" + "a" * 32
    result["prediction"] = {"status": "known", "label": "other"}
    assert format_snapshot(result) == f"[served（服务端）]({result['detail_url']})"


def test_gray_only_with_model_specific_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    catalog = {
        "models": [
            {"slug": "a", "display_name": "A（灰测）"},
            {"slug": "b", "release_stage": "canary"},
            {"slug": "c", "is_gray_test": True},
            {
                "slug": "d",
                "visibility": "hide",
                "experimental_supported_tools": ["daybreak"],
            },
            {"slug": "e", "display_name": "E", "availability_nux": "rolling out"},
        ]
    }
    (tmp_path / "models_cache.json").write_text(json.dumps(catalog), encoding="utf8")
    data = {"reported_models": ["a", "b", "c", "d", "e", "f-gray-test"]}
    assert [m["gray"] for m in model_summary(data)["models"]] == [
        True,
        True,
        True,
        False,
        False,
        True,
    ]
    data["model_summary"] = model_summary(data, rollouts_enabled=False)
    assert "灰测" not in format_snapshot(data)


def test_nearest_historical_configuration_shows_similarity_and_remains_clickable():
    result = read(
        event("task_started") + entry("turn_context", turn_id=TURN, model="requested")
    )
    result["detail_url"] = "http://127.0.0.1:18765/#reply/" + "a" * 32
    result["historical_match"] = {
        "label": "sample-model",
        "score": 0.81,
        "config_count": 1,
    }
    line = format_snapshot(result)
    assert line == f"[sample-model（参考）]({result['detail_url']})"
    result["historical_match"].update(labels=["one", "two"], config_count=2)
    assert "one（81%） · two（81%）" in format_snapshot(result)
    result["reported_model"] = "from-server"
    assert "from-server" in format_snapshot(result)
    assert "历史配置" not in format_snapshot(result)


def test_controlled_panel_displays_the_winner_and_keeps_the_reply_link():
    result = read(event("task_started"))
    result["detail_url"] = "http://127.0.0.1:18765/#reply/" + "a" * 32
    result["historical_match"] = {
        "labels": ["model-a"],
        "score": 0.816,
        "config_count": 4,
        "pool": "controlled_reference",
        "match_scope": "same_task",
    }
    assert format_snapshot(result) == (f"[model-a（81.6%）]({result['detail_url']})")
    result["historical_match"].update(
        labels=["model-a", "model-b"], match_scope="same_language"
    )
    assert "model-a（81.6%） · model-b（81.6%）" in format_snapshot(result)
    result["reported_model"] = "server-model"
    assert "server-model（服务端）" in format_snapshot(result)


def test_style_scores_stay_in_details_and_the_short_link_is_excluded_from_capture():
    from amo.engine import without_monitor_footer

    result = read(event("task_started"))
    result["detail_url"] = "http://127.0.0.1:18765/#reply/" + "a" * 32
    match = {
        "labels": ["model-b"],
        "score": 0.816,
        "config_count": 4,
        "pool": "controlled_reference",
        "method": "linear_svm",
        "decision_kind": "svm_margin",
        "decision_value": -0.2732,
        "decision_gap": 0.00127,
    }
    result["historical_match"] = match
    line = format_snapshot(result)
    assert line == f"[model-b（推测）]({result['detail_url']})"
    text = "body\n\n" + line
    assert without_monitor_footer(text, "a" * 32) == "body"
    assert without_monitor_footer(text, "b" * 32) == text
    match.update(
        method="canberra_10",
        decision_kind="canberra_similarity",
        labels=["model-a", "model-b"],
        decision_value=0.816,
        decision_gap=0,
    )
    line = format_snapshot(result)
    assert line == f"[model-a（81.6%） · model-b（81.6%）]({result['detail_url']})"
    assert without_monitor_footer("body\n" + line, "a" * 32) == "body"
    result["reported_model"] = "from-server"
    assert "from-server（服务端）" in format_snapshot(result)
    assert "风格" not in format_snapshot(result)


def test_all_nearby_models_use_calibrated_shares_in_one_clickable_link():
    from amo.engine import without_monitor_footer

    url = "http://127.0.0.1:18765/#reply/" + "a" * 32
    match = {
        "method": "logistic_l2",
        "labels": ["best"],
        "config_count": 5,
        "score": 0.91,
        "candidate_shares": {
            "out": 0.199,
            "last": 0.041,
            "third": 0.2,
            "best": 0.3,
            "next-canary": 0.26,
        },
    }
    line = format_snapshot({"historical_match": match, "detail_url": url})
    assert line == f"[best（30%） · next-canary（26%）【灰测】 · third（20%）]({url})"
    text = "body\n\n" + line
    assert without_monitor_footer(text, "a" * 32) == "body"
    assert without_monitor_footer(text, "b" * 32) == text


def test_request_with_response_id_is_still_not_a_server_report():
    data = event("task_started") + entry("turn_context", turn_id=TURN, model="selected")
    data += entry(
        "token_usage_record",
        turn_id=TURN,
        thread_id=OTHER,
        model="requested",
        response_id="resp_1",
    )
    data += entry(
        "token_usage_record",
        turn_id=TURN,
        thread_id=TURN,
        model="another-thread",
        response_id="resp_2",
    )
    result = read_turn(data, TURN, START, START + timedelta(seconds=8), thread=OTHER)
    assert format_snapshot(result) == "requested（请求）"


def test_reroute_owner_and_frame_checks_match_the_background_reader():
    data = event("task_started")
    for kind in ("model_reroute", "model_rerouted", "model/rerouted"):
        data += event(kind, thread_id=OTHER, to_model="served")
        data += event(kind, thread_id=TURN, to_model="wrong-thread")
        data += event(kind, turnId=OTHER, to_model="wrong-turn")
        data += event(kind, "", to_model="empty-turn")
        data += entry("response_item", type=kind, turn_id=TURN, to_model="wrong-type")
        data += event(kind, to_model="https://example.org")
    result = read_turn(data, TURN, START, START + timedelta(seconds=8), thread=OTHER)
    assert format_snapshot(result) == "served（服务端）"
    legacy = entry("event_msg", type="model_reroute", to_model="legacy")
    assert format_snapshot(read(event("task_started") + legacy)) == "legacy（服务端）"


def test_only_explicit_server_evidence_is_displayed_as_reported():
    data = event("task_started") + event("model_reroute", to_model="served-a")
    assert format_snapshot(read(data)) == "served-a（服务端）"

    def reports(started, ended):
        assert (started, ended) == (START, START + timedelta(seconds=8))
        return ["served-a", "served-b"]

    result = read_turn(
        data, TURN, START, START + timedelta(seconds=8), read_logged_models=reports
    )
    assert result["reported_model"] is None
    assert format_snapshot(result) == "served-a（服务端） · served-b（服务端）"
