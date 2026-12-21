"""Synthetic model receipts and independently scored captions. No online calls."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from amo.engine import without_monitor_footer
from amo.reply_compare import behavior_summary, fingerprint_signal
from amo.reply_display import model_summary
from amo.reply_snapshot import format_snapshot, read_turn
from amo.reply_transport import _frame, receipts, system_fingerprint, transport_metadata

THREAD, TURN = str(uuid4()), str(uuid4())
NOW = datetime.now(UTC).replace(microsecond=0)
END = NOW + timedelta(seconds=3)
RID = "resp_sample1"


def event(model="B", rid=RID, phase="final_answer", header=None):
    return {
        "type": "response.completed",
        "response": {
            "id": rid,
            "model": model,
            "status": "completed",
            "headers": {"OpenAI-Model": header} if header else {},
            "output": [
                {
                    "role": "assistant",
                    "phase": phase,
                    "type": "message",
                    "content": ["MUST NOT BE SAVED"],
                }
            ],
        },
    }


def wire(
    path,
    raw,
    *,
    source="tungstenite::protocol",
    thread=THREAD,
    prefix="Received message ",
):
    with sqlite3.connect(path / "logs_2.sqlite") as db:
        db.execute(
            "create table if not exists logs(ts,ts_nanos,level,target,thread_id,feedback_log_body)"
        )
        db.execute(
            "insert into logs values(?,?,?,?,?,?)",
            (
                int(NOW.timestamp() + 1),
                0,
                "TRACE",
                source,
                thread,
                prefix + json.dumps(raw),
            ),
        )


def lookup(path):
    return receipts(path, THREAD, {RID}, NOW, END)


def test_exact_response_and_header_with_other_noise(tmp_path):
    wire(tmp_path, event("Other", rid="resp_title"))
    wire(tmp_path, event("Ignored", rid="resp_tool", phase="commentary"))
    wire(tmp_path, event(header="B"))
    result = lookup(tmp_path)
    assert result == {"response_model": "B", "response_header_model": "B"}
    assert "MUST NOT" not in str(result) and RID not in str(result)
    wire(tmp_path, event("C"))
    assert lookup(tmp_path) == {"response_header_model": "B", "routing_conflict": True}


@pytest.mark.parametrize("valid", ["fp_a01fd893", "a" * 32, "ABCDEF12" * 8])
def test_backend_fingerprint_requires_terminal_explicit_response(tmp_path, valid):
    raw = event()
    raw["system_fingerprint"] = "fp_fake"
    raw["response"]["output"][0]["system_fingerprint"] = "fp_fake"
    assert "system_fingerprint" not in transport_metadata(raw)
    created = {
        "type": "response.created",
        "response": {"id": RID, "system_fingerprint": valid},
    }
    wire(tmp_path, created)
    assert lookup(tmp_path) == {}
    wire(tmp_path, raw)
    assert lookup(tmp_path) == {"response_model": "B", "system_fingerprint": valid}
    raw["response"]["system_fingerprint"] = "fp_other"
    wire(tmp_path, raw)
    assert lookup(tmp_path) == {"response_model": "B", "fingerprint_conflict": True}


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        " ",
        None,
        False,
        1,
        {},
        "fp_",
        "fp_secret",
        "fp_sk-test",
        "fp_github_pat_test",
        "https://example.org",
        "fp_a/b",
        "fp_a\n",
        "fp_a b",
        "api-key",
        "fp_" + "x" * 97,
        "arbitrary.data",
    ],
)
def test_backend_fingerprint_rejects_private_or_invalid_fields(invalid):
    assert system_fingerprint(invalid) is None
    raw = event()
    raw["response"]["system_fingerprint"] = invalid
    assert "system_fingerprint" not in transport_metadata(raw)


@pytest.mark.parametrize(
    "args",
    [
        {"thread": str(uuid4())},
        {"source": "codex_core::tools"},
        {"prefix": "Sending frame: "},
        {"prefix": "quoted response: Received message "},
    ],
)
def test_ignore_foreign_or_outbound_events(tmp_path, args):
    wire(tmp_path, event(), **args)
    assert lookup(tmp_path) == {}


def test_sse_with_conflict_and_unrelated_phase(tmp_path):
    wire(tmp_path, event(phase="commentary"))
    assert lookup(tmp_path) == {}
    wire(
        tmp_path,
        event(model="A", header="B"),
        source="codex_api::sse::responses",
        prefix="SSE event: ",
    )
    assert lookup(tmp_path) == {
        "response_model": "A",
        "response_header_model": "B",
        "routing_conflict": True,
    }
    assert receipts(tmp_path, THREAD, {"resp_no"}, NOW, END) == {}
    assert receipts(tmp_path, THREAD, {RID}, NOW, NOW) == {}


def test_incomplete_ambiguous_and_invalid(tmp_path):
    wire(tmp_path, {"type": "response.created", "response": {"id": RID, "model": "a"}})
    wire(tmp_path, event(phase=None))
    assert lookup(tmp_path) == {}
    wire(tmp_path, event())
    wire(tmp_path, event(rid="resp_sample2"))
    assert receipts(tmp_path, THREAD, {RID, "resp_sample2"}, NOW, END) == {
        "routing_conflict": True
    }


def test_ordered_receipts_never_substitute_an_earlier_response(tmp_path):
    later = "turn-2.response:7"
    wire(tmp_path, event())
    assert receipts(tmp_path, THREAD, [RID, later], NOW, END) == {}
    assert receipts(tmp_path, THREAD, [RID, ""], NOW, END) == {}
    assert receipts(tmp_path, THREAD, {RID, later}, NOW, END) == {"response_model": "B"}
    wire(
        tmp_path, {"type": "response.created", "response": {"id": later, "model": "B"}}
    )
    wire(tmp_path, event(rid=later, phase="commentary"))
    assert receipts(tmp_path, THREAD, [RID, later], NOW, END) == {}
    wire(tmp_path, event(rid=later))
    assert receipts(tmp_path, THREAD, [RID, later], NOW, END) == {
        "routing_conflict": True
    }
    assert receipts(tmp_path, THREAD, [later], NOW, END) == {"response_model": "B"}


def test_header_priority_and_frame_compatibility(tmp_path):
    raw = event(rid="abc-123", header=[None, "sk-secret", "not model", "B", "C"])
    raw["headers"] = {"x-openai-model": "A", "Authorization": "MUST NOT BE SAVED"}
    meta = transport_metadata(raw)
    assert meta == {
        "type": "response.completed",
        "id": "abc-123",
        "model": "B",
        "header": "B",
        "final": True,
        "phase": "final_answer",
        "end_turn": None,
        "item_id": None,
    }
    assert _frame("tungstenite::protocol", "Received message " + json.dumps(raw)) == (
        "abc-123",
        True,
        "B",
        {"B"},
    )
    wire(tmp_path, raw)
    assert receipts(tmp_path, THREAD, ["abc-123"], NOW, END) == {
        "response_model": "B",
        "response_header_model": "B",
    }
    raw["response"]["headers"] = {"OPENAI-model": ["", "sk-test", 2]}
    assert transport_metadata(raw)["header"] == "A"
    assert transport_metadata(raw)["routing_conflict"]
    raw["response"]["headers"] = {"openai-model": ["B"], "X-OpenAI-Model": ["C"]}
    assert transport_metadata(raw)["header"] is None
    assert transport_metadata(raw)["routing_conflict"]
    wire(tmp_path, raw)
    assert receipts(tmp_path, THREAD, ["abc-123"], NOW, END) == {
        "response_model": "B",
        "routing_conflict": True,
    }


@pytest.mark.parametrize(
    "bad", ["", " ", "a b", "id/evil", "x\n", "sk-secret", "x" * 256, [], 1]
)
def test_untrusted_response_and_item_identifiers(bad):
    assert transport_metadata(event(rid=bad)) is None
    msg = event()
    msg["response"]["output"][0]["id"] = bad
    assert transport_metadata(msg) is None
    assert transport_metadata(event() | {"response_id": "different"}) is None


@pytest.mark.parametrize(
    "bad", ["sk-test", "SK-test", "https://example.org", "A B", "A\n", "a, b", {}, 22]
)
def test_metadata_does_not_return_untrusted_names(bad):
    raw = event(model=bad, header=bad)
    raw["response"]["headers"]["Set-Cookie"] = "MUST NOT BE SAVED"
    meta = transport_metadata(raw)
    assert meta["model"] is None and meta["header"] is None
    assert "MUST NOT BE SAVED" not in str(meta)


def test_done_item_and_sparse_completion_require_independent_corroboration(tmp_path):
    item = {
        "type": "message",
        "role": "assistant",
        "phase": "final_answer",
        "id": "msg-012",
        "content": ["MUST NOT BE SAVED"],
    }
    done = {"type": "response.output_item.done", "response_id": RID, "item": item}
    meta = transport_metadata(done)
    assert meta["final"] and meta["item_id"] == "msg-012" and meta["id"] == RID
    assert "MUST NOT BE SAVED" not in str(meta)
    assert transport_metadata(done | {"item_id": "wrong"}) is None
    assert transport_metadata(done | {"response_id": ""}) is None
    assert transport_metadata(done | {"type": "response.output_text.delta"}) is None
    assert transport_metadata(done | {"item": {"type": "function_call"}}) is None
    assert not transport_metadata(event() | {"type": "response.created"})["final"]
    wire(tmp_path, done)
    for output in (None, []):
        raw = event(header="B")
        raw["response"].update(output=output, end_turn=True, usage={"total_tokens": 42})
        meta = transport_metadata(raw)
        assert meta["header"] == meta["model"] == "B"
        assert not meta["final"] and meta["phase"] is None and meta["end_turn"] is True
        assert "usage" not in meta
        assert transport_metadata(raw | {"item_id": "msg-012"})["item_id"] == "msg-012"
        assert transport_metadata(raw | {"item_id": "sk-test"}) is None
        wire(tmp_path, raw)
    assert lookup(tmp_path) == {}


@pytest.mark.parametrize(
    "phase, end, expected",
    [
        (None, None, False),
        (None, True, True),
        ("commentary", True, False),
        ("final_answer", False, False),
        ("final_answer", None, True),
    ],
)
def test_phase_and_end_turn(tmp_path, phase, end, expected):
    raw = event(phase=phase)
    raw["response"]["output"][0]["end_turn"] = end
    meta = transport_metadata(raw)
    assert meta["final"] is expected and meta["end_turn"] is end
    wire(tmp_path, raw)
    assert lookup(tmp_path) == ({"response_model": "B"} if expected else {})
    raw["response"]["end_turn"] = False
    assert not transport_metadata(raw)["final"]
    raw["response"]["end_turn"] = "true"
    assert transport_metadata(raw) is None


def test_nonterminal_and_malformed_messages():
    for malformed in (
        None,
        [],
        {"type": []},
        {"type": "response.completed", "response": []},
    ):
        assert transport_metadata(malformed) is None
    raw = event()
    raw["response"]["output"].append({"type": "function_call"})
    assert transport_metadata(raw) is None
    raw = event()
    raw["response"]["status"] = "incomplete"
    assert transport_metadata(raw) is None
    raw = event()
    raw["response"]["output"][0]["role"] = "user"
    assert transport_metadata(raw) is None


def _record(kind, *, at=NOW, **kw):
    return (
        json.dumps(
            {
                "timestamp": at.isoformat(),
                "type": kind,
                "payload": dict(turn_id=TURN, **kw),
            }
        )
        + "\n"
    ).encode()


def test_reroute_camel_case_and_correlation():
    start = _record("event_msg", type="task_started")

    def reroute(tid):
        return (
            json.dumps(
                {
                    "method": "model/rerouted",
                    "params": {
                        "threadId": THREAD,
                        "turnId": tid,
                        "fromModel": "A",
                        "toModel": "B",
                    },
                }
            )
            + "\n"
        ).encode()

    assert (
        read_turn(start + reroute(THREAD), TURN, NOW, END, thread=THREAD)[
            "reported_model"
        ]
        is None
    )
    assert (
        read_turn(start + reroute(TURN), TURN, NOW, END, thread=THREAD)[
            "reported_model"
        ]
        == "B"
    )
    data = start + _record(
        "token_usage_record", thread_id=THREAD, model="A", response_id=RID
    )

    def get(ids, start, end):
        assert ids == [RID]
        return {
            "response_model": "C",
            "response_header_model": "B",
            "routing_conflict": True,
        }

    active = read_turn(data, TURN, NOW, END, thread=THREAD, read_receipts=get)
    assert active["reported_model"] is None and "response_model" not in active
    final = read_turn(
        data + _record("event_msg", type="task_complete"),
        TURN,
        NOW,
        END,
        thread=THREAD,
        read_receipts=get,
    )
    assert (
        final["reported_model"] == "B"
        and final["response_model"] == "C"
        and final["routing_conflict"]
    )


def test_read_turn_preserves_sampling_order(tmp_path):
    ids = ["step-z", "step-a"]
    data = _record("event_msg", type="task_started")
    for rid in ids:
        data += _record(
            "token_usage_record", thread_id=THREAD, model="A", response_id=rid
        )
    data += _record("event_msg", type="task_complete", at=END)
    wire(tmp_path, event(rid=ids[0]))
    assert receipts(tmp_path, THREAD, [ids[0]], NOW, END) == {"response_model": "B"}
    seen = []

    def get(actual, start, end):
        seen.append(actual)
        return receipts(tmp_path, THREAD, actual, start, end)

    result = read_turn(data, TURN, NOW, END, thread=THREAD, read_receipts=get)
    assert seen == [ids]
    assert "response_model" not in result


def test_missing_last_usage_does_not_reuse_old_fingerprint(tmp_path):
    data = _record("event_msg", type="task_started")
    data += _record("token_usage_record", thread_id=THREAD, model="A", response_id=RID)
    data += _record("token_usage_record", thread_id=THREAD, model="A")
    data += _record("event_msg", type="task_complete", at=END)
    raw = event()
    raw["response"]["system_fingerprint"] = "fp_123"
    wire(tmp_path, raw)
    result = read_turn(
        data,
        TURN,
        NOW,
        END,
        thread=THREAD,
        read_receipts=lambda ids, start, end: receipts(
            tmp_path, THREAD, ids, start, end
        ),
    )
    assert "response_model" not in result and "system_fingerprint" not in result


def match():
    return {
        "version": "v1",
        "pool": "controlled_reference",
        "method": "style_ensemble",
        "labels": ["B"],
        "candidate_shares": {"A": 0.1, "B": 0.82, "C": 0.08},
        "config_count": 3,
    }


def test_independent_comparison_keeps_link_and_removes_own_label():
    url = "http://127.0.0.1:18765/#reply/" + "c" * 32
    data = {
        "state": "final",
        "detail_url": url,
        "configured_model": "A",
        "reported_model": "C",
        "show_comparison": True,
        "gray_names": ["A"],
        "behavior_summary": behavior_summary(match()),
    }
    data["model_summary"] = model_summary(data)
    result = format_snapshot(data)
    assert result == f"[配置 A【灰测】 · 回报 C · 指纹 B（82%） · ⚠ 回报不符]({url})"
    muted = format_snapshot(
        data | {"reminders_enabled": False, "catalog_hints": ["新灰测 X"]}
    )
    assert muted == f"[配置 A【灰测】 · 回报 C · 指纹 B（82%）]({url})"
    assert format_snapshot(data | {"reply_reminders": False}) == muted
    assert format_snapshot(data | {"desktop_reminders": False}) == result
    assert without_monitor_footer("test\n\n" + result, "c" * 32) == "test"
    assert without_monitor_footer("test\n\n" + result, "d" * 32).endswith(result)
    data.update(reported_model=None, fingerprint_warning=True)
    result = format_snapshot(data)
    assert "⚠ 指纹连续偏离" in result and "回报未捕获" in result
    assert without_monitor_footer("x\n" + result, "c" * 32) == "x"
    assert fingerprint_signal(match(), "A")["name"] == "B"
    assert fingerprint_signal(match(), "B") is None
    assert fingerprint_signal(match(), "unknown") is None
    assert (
        fingerprint_signal(
            match() | {"candidate_shares": {"A": 0.2, "B": 0.55, "C": 0.25}}, "A"
        )
        is None
    )


def test_catalog_change_only_on_first_following_reply():
    from types import SimpleNamespace

    from amo.reply_compare import catalog_hint

    db = sqlite3.connect(":memory:")
    db.executescript("""
        create table settings(name,value);
        create table replies(client,source,phase,updated_at,record);
        create table monitor_alerts(id integer primary key,kind,evidence,source,time,epoch,delivery_status);
    """)
    epoch = (NOW - timedelta(seconds=60)).isoformat()
    db.execute("insert into settings values ('monitor_since',?)", (json.dumps(epoch),))
    for name in ("gray_catalog_added", "gray_catalog_released"):
        db.execute(
            "insert into monitor_alerts values (NULL,?,?, 'model_catalog',?,?,'pending')",
            (name, json.dumps({"model": "example-" + name}), NOW.isoformat(), epoch),
        )
    index = SimpleNamespace(settings={"rollouts_enabled": True}, db=db)
    hints = catalog_hint(index, END.isoformat())
    assert sorted(hints) == sorted(
        ["新灰测 example-gray_catalog_added", "转正式 example-gray_catalog_released"]
    )
    url = "http://127.0.0.1:18765/#reply/" + "a" * 32
    row = {
        "show_comparison": True,
        "catalog_hints": hints,
        "detail_url": url,
        "configured_model": "A",
        "model_summary": model_summary({}),
    }
    line = format_snapshot(row)
    assert "新灰测" in line
    assert without_monitor_footer("sample\n" + line, "a" * 32) == "sample"
    db.execute(
        "update monitor_alerts set delivery_status='muted' where kind='gray_catalog_added'"
    )
    assert catalog_hint(index, END.isoformat()) == [
        "转正式 example-gray_catalog_released"
    ]
    db.execute(
        "insert into replies values ('codex','live','final',?,?)",
        (
            (NOW + timedelta(seconds=1)).isoformat(),
            json.dumps({"metadata": {"background_main": True}}),
        ),
    )
    assert not catalog_hint(index, END.isoformat())
    db.close()
