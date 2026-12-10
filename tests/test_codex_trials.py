import html
import json

import pytest

from amo.codex import Reader
from amo.codex_study import study
from amo.codex_test import collect, score, trial
from amo.storage import Store, now


def line(kind, **payload):
    return json.dumps({"type": kind, "timestamp": now(), "payload": payload}) + "\n"


def base():
    return (
        line(
            "session_meta",
            id="test",
            source="vscode",
            thread_source="agent_created_thread",
            cli_version="1",
        )
        + line("event_msg", type="task_started", turn_id="one")
        + line("turn_context", turn_id="one", model="configured", effort="high")
    )


def completed(kind, **fields):
    return line("event_msg", type="item_completed", item={"type": kind, **fields})


def test_repair_is_interpreted_only():
    item = trial("coding", 42)
    good = "max(min(a,b),min(c,d)) < min(max(a,b),max(c,d))"
    assert score(item, good)["details"] == {"passed": 825, "total": 825}
    assert score(item, "a <= d and c <= b")["score"] == 0
    for answer in ["open('never')", "a.__class__", "lambda:True", "[x for x in a]"]:
        assert score(item, answer)["status"] == "invalid_output"


def test_delegation_grade_is_private_and_idempotent(tmp_path):
    store = Store(tmp_path)
    path = tmp_path / "rollout-test.jsonl"
    item = trial("coding", 42)
    wrapper = (
        "<codex_delegation>\n<source_thread_id>ab-10</source_thread_id><input>"
        + html.escape(item["prompt"])
        + "</input></codex_delegation>"
    )
    log = base() + line(
        "response_item",
        type="function_call_output",
        name="create_thread",
        output=wrapper,
    )
    end = line(
        "event_msg",
        type="task_complete",
        last_agent_message="max(min(a,b),min(c,d)) < min(max(a,b),max(c,d))",
        duration_ms=500,
    )
    path.write_text(log + end, encoding="utf8")
    with pytest.raises(ValueError):
        collect(store, path, trial("logic", 42))
    assert collect(store, path, item)["score"] == 1
    assert not study(store)["trials"]
    for _ in range(2):
        assert collect(store, path, item, True)["reported"] is None
    report = study(store)
    assert len(report["trials"]) == 1 and report["trials"][0]["passed"] == 825
    assert report["groups"] == []
    with store.db() as db:
        saved = db.execute("select result from diagnostics").fetchone()[0]
        assert "max(min" not in saved and "standalone diagnostic" not in saved
        assert not store.settings(db)["active_enabled"]
    path.write_text(
        log
        + completed("CommandExecution", id="x", status="completed", exit_code=0)
        + end,
        encoding="utf8",
    )
    assert collect(store, path, item)["score"] is None


def test_desktop_structured_events(tmp_path):
    store = Store(tmp_path)
    path = tmp_path / "rollout-test.jsonl"
    command = completed(
        "CommandExecution",
        id="a",
        status="failed",
        exit_code=1,
        command=["pwsh", "-Command", "python -m pytest -q"],
        duration={"secs": 1, "nanos": 3000000},
        aggregated_output="1 failed, 8 passed in 1.02s",
    )
    usage = line(
        "token_usage_record",
        response_id="r",
        turn_token_usage={"output_tokens": 30, "reasoning_output_tokens": 0},
    )
    path.write_text(
        base()
        + completed(
            "UserMessage", content=[{"type": "text", "text": "private question"}]
        )
        + completed("SubAgentActivity", model="different")
        + completed("FileChange", id="b", status="completed")
        + command
        + command
        + usage
        + usage
        + completed(
            "AgentMessage",
            phase="final_answer",
            content=[{"type": "Text", "text": "private answer"}],
        )
        + line("event_msg", type="task_complete"),
        encoding="utf8",
    )
    assert Reader(store, path).scan() == 1
    with store.db() as db:
        row = db.execute("select record,raw from replies").fetchone()
        assert row["raw"] is None and "private question" not in row["record"]
        r = json.loads(row["record"])
        assert r["features"]["input_chars"] == 16
        assert r["tools"][-1]["duration_ms"] == 1003
        assert (
            r["metadata"]["configured_model"] == "configured"
            and r["reported_model"] is None
        )
        assert r["metadata"]["assisted"] is True
    group = study(store)["groups"][0]
    assert (
        group["command_count"]
        == group["failed_commands"]
        == group["usage_records"]
        == 1
    )
    assert (
        group["tests_after_change_passed"] == 8
        and group["tests_after_change_failed"] == 1
    )
