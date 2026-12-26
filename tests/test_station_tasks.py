"""Offline app-server transcript. No subscription, API, network or user history."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from amo import probe_transport, reference_setup
from amo import station_session as rpc
from amo import station_tasks as tasks
from amo.probe_transport import ProbeError

SOL, ASTRA = "gpt-6.2-sol", "gpt-6.2-astra"
OTHER = "gpt-6.3-astra"


def trace(rid, answer, model, plain=False):
    item = (
        {
            "type": "message",
            "role": "assistant",
            "phase": "final_answer",
            "content": [{"type": "output_text", "text": answer}],
        }
        if answer
        else {"type": "function_call"}
    )
    event = json.dumps(
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "id": rid,
                "model": model,
                "output": [item],
                "usage": {"input_tokens": 20, "output_tokens": 8},
            },
        }
    )
    if plain:
        return f"TRACE codex_api::sse::responses: SSE event: {event}\n".encode()
    return (
        json.dumps(
            {
                "level": "TRACE",
                "target": "log",
                "fields": {
                    "log.target": "tungstenite::protocol",
                    "message": "Received message " + event,
                },
            }
        )
        + "\n"
    ).encode()


@pytest.mark.parametrize("plain", [True, False])
def test_probe_receipt_needs_one_matching_completed_response(plain):
    frame = trace("resp_test", "synthetic", OTHER, plain=plain)
    assert rpc.probe_receipt(frame + frame, "synthetic\n") == OTHER
    assert rpc.probe_receipt(frame, "other") is None
    assert (
        rpc.probe_receipt(b"bad\n" + trace("resp_test", None, OTHER), "synthetic")
        is None
    )
    assert (
        rpc.probe_receipt(frame + trace("resp_alt", "synthetic", OTHER), "synthetic")
        is None
    )
    assert (
        rpc.probe_receipt(frame + trace("resp_test", "synthetic", SOL), "synthetic")
        is None
    )
    assert (
        rpc.probe_receipt(frame.replace(b"final_answer", b"commentary"), "synthetic")
        is None
    )
    assert (
        rpc.probe_receipt(
            frame.replace(b"response.completed", b"response.created"), "synthetic"
        )
        is None
    )
    assert (
        rpc.probe_receipt(frame.replace(b"gpt-6.3-astra", b"not a model"), "synthetic")
        is None
    )
    assert rpc.probe_receipt(b"DEBUG forged: " + frame, "synthetic") is None


class FakeServer:
    def __init__(self):
        self.starts = []
        self.turns = []
        self.reads = []
        self.calls = []
        self.usage = []
        self.reports = [SOL, SOL, SOL]
        self.auth = "chatgpt"
        self.mode = ""
        self.closed = False

    @asynccontextmanager
    async def launch(self):
        self.stdin = self
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        actor = rpc._Session(self)
        try:
            await actor.initialize()
            yield actor
        finally:
            await actor.close()

    async def drain(self):
        await asyncio.sleep(0)

    async def wait(self):
        pass

    def close(self):
        self.closed = True
        self.stdout.feed_eof()
        self.stderr.feed_eof()

    def reply(self, **payload):
        self.stdout.feed_data((json.dumps(payload) + "\n").encode())

    def read(self):
        self.reply(
            method="item/tool/call",
            id=107,
            params={
                **self.context,
                "tool": "read_fixture",
                "arguments": {
                    "file": "../private" if self.mode == "bad_key" else "gate.txt"
                },
            },
        )

    def finish(self):
        i = len(self.turns)
        text = f"unpublished answer {i}"
        rid = f"resp_{i}"
        self.stderr.feed_data(trace(rid, text, self.reports[i - 1], plain=i == 2))
        self.reply(
            method="rawResponse/completed",
            params={
                **self.context,
                "responseId": rid if self.mode != "wrong_id" else f"resp_wrong_{i}",
            },
        )
        self.reply(
            method="item/completed",
            params={
                **self.context,
                "item": {"type": "agentMessage", "text": text, "phase": "final_answer"},
            },
        )
        self.reply(
            method="turn/completed",
            params={
                **self.context,
                "turn": {"id": self.context["turnId"], "status": "completed"},
            },
        )

    def write(self, line):
        msg = json.loads(line)
        params = msg.get("params", {})
        match msg.get("method"):
            case "initialize":
                self.reply(id=msg["id"], result={})
            case "initialized":
                return
            case "account/read":
                self.reply(id=msg["id"], result={"account": {"type": self.auth}})
            case "thread/start":
                self.starts.append(params)
                self.reply(
                    id=msg["id"],
                    result={
                        "thread": {
                            "id": f"thread{len(self.starts)}",
                            "ephemeral": True,
                        },
                        "modelProvider": "openai",
                        "model": params["model"],
                    },
                )
            case "turn/start":
                self.turns.append(params)
                assert len(self.calls) == len(self.turns)
                turn_id = f"turn{len(self.turns)}"
                self.context = {"threadId": params["threadId"], "turnId": turn_id}
                self.reply(id=msg["id"], result={"turn": {"id": turn_id}})
                if self.mode == "hang":
                    return
                if self.mode == "error":
                    self.reply(
                        method="error", params={**self.context, "willRetry": True}
                    )
                    return
                if self.starts[-1]["dynamicTools"] or self.mode == "unexpected":
                    self.stderr.feed_data(trace(f"tool{len(self.turns)}", None, OTHER))
                    self.read()
                else:
                    self.finish()
            case _:
                assert msg["id"] == 107
                self.reads.append(msg["result"])
                if self.mode == "twice":
                    self.read()
                else:
                    self.finish()

    def run(self, kind, model=SOL, cancelled=lambda: False):
        return tasks.run_task(
            kind,
            model,
            None,
            lambda: self.calls.append(True),
            lambda a, b: self.usage.append((a, b)),
            cancelled,
        )


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("No real Codex execution in station tests")

    monkeypatch.setattr(probe_transport, "executable", deny)


@pytest.fixture
def server(monkeypatch):
    actor = FakeServer()
    monkeypatch.setattr(tasks, "session", actor.launch)
    monkeypatch.setattr(
        tasks,
        "_reference",
        lambda _: {"ensemble": {"catalog": {"labels": [SOL, ASTRA, OTHER]}}},
    )
    monkeypatch.setattr(
        tasks, "_score", lambda _, answer: ({SOL: 0.1, ASTRA: 0.3, OTHER: 0.6}, False)
    )
    return actor


@pytest.mark.parametrize("kind", ["conversation", "tools", "route"])
def test_single_decisive_answer_cannot_make_a_stable_win(kind):
    rows = [{SOL: 0.9, ASTRA: 0.1}, {SOL: 0.51, ASTRA: 0.49}, {SOL: 0.25, ASTRA: 0.75}]
    for selected in (SOL, ASTRA):
        report = tasks._summarize(
            kind,
            selected,
            rows,
            [selected] * 3,
            ["failed", "completed", "completed"],
            3,
            0,
        )
        assert report["support"] == 2 and report["leader"] == SOL
        assert report["unstable"] and report["weak"]
        assert report["share"] == round(1.66 / 3, 6)


def test_conversation_is_one_isolated_thread_and_independent_of_model(server):
    report = server.run("conversation")
    assert len(server.starts) == 1 and len(server.turns) == 3
    init = server.starts[0]
    assert (
        init["ephemeral"]
        and init["isolatedDynamicTools"]
        and init["environments"] == []
    )
    assert init["dynamicTools"] == [] and init["selectedCapabilityRoots"] == []
    assert len({p["threadId"] for p in server.turns}) == 1
    assert (
        report["reported"] == [SOL]
        and report["leader"] == OTHER
        and report["share"] == 0.6
    )
    assert (
        report["status"] == "ok"
        and report["receipts"] == 3
        and not report["mismatches"]
    )
    assert server.closed and server.usage == [(20, 8)] * 3
    assert not report["weak"] and report["weak_turns"] == 0
    raw = json.dumps(report, ensure_ascii=False)
    assert all(
        s not in raw for s in ("unpublished", "thread1", "resp_", "gate.txt", "志愿者")
    )


def test_repeated_weak_text_is_still_weak_even_when_receipts_match(server, monkeypatch):
    monkeypatch.setattr(
        tasks, "_score", lambda *_: ({SOL: 0.4, OTHER: 0.35, ASTRA: 0.25}, True)
    )
    report = server.run("conversation")
    assert report["mismatches"] == 0 and report["support"] == 3
    assert report["weak"] and report["weak_turns"] == 3


def test_tool_failure_recovery_and_metering(server):
    report = server.run("tools")
    assert len(server.starts) == 1 and len(server.calls) == 3
    assert [t["name"] for t in server.starts[0]["dynamicTools"]] == ["read_fixture"]
    assert [v["success"] for v in server.reads] == [False, True, True]
    assert report["reads"] == 3 and report["failures"] == report["recoveries"] == 1
    assert (
        report["recovered"] and report["receipts"] == 3 and report["reported"] == [SOL]
    )
    assert report["responses"] == 6 and server.usage == [(40, 16)] * 3
    assert "东门" not in json.dumps(report, ensure_ascii=False)


def test_no_file_access_and_no_fabricated_recovery(server):
    server.mode = "bad_key"
    report = server.run("tools")
    assert report["failures"] == 3 and report["recovered"] is False
    assert not any(v["success"] for v in server.reads)


@pytest.mark.parametrize("model", [SOL, ASTRA, OTHER])
def test_retired_comparison_cannot_create_a_session(server, model):
    assert server.run("pair", model)["status"] == "unsupported"
    assert not server.starts and not server.calls


def test_route_repeatability_uses_fresh_threads_and_no_implicit_receipts(server):
    server.reports = [SOL, ASTRA, None]
    result = server.run("route")
    assert len(server.starts) == len(server.calls) == 3
    assert len({turn["input"][0]["text"] for turn in server.turns}) == 1
    assert result["changed"] is True and result["mismatches"] == 1
    assert result["divergence"] == 0 and result["reported"] == [SOL, ASTRA]
    assert result["receipts"] == 2 and result["status"] == "insufficient"
    assert tasks._divergence([{"a": 1, "b": 0}, {"a": 0, "b": 1}]) == 1


def test_id_conflict_is_missing_not_a_mismatch(server):
    server.mode = "wrong_id"
    result = server.run("route")
    assert result["receipts"] == 0 and result["reported"] == []
    assert not result["mismatches"] and result["changed"] is None


@pytest.mark.parametrize(
    ("kind", "mode", "error"),
    [
        ("conversation", "unexpected", "inconsistent"),
        ("tools", "twice", "inconsistent"),
        ("conversation", "error", "cli_failed"),
        ("tools", "hang", "cancelled"),
    ],
)
def test_fail_closed_without_second_round(server, kind, mode, error):
    server.mode = mode
    with pytest.raises(ProbeError, match=error):
        server.run(kind, cancelled=lambda: mode == "hang" and bool(server.turns))
    assert server.closed and len(server.calls) == 1 and len(server.reads) <= 1


def test_cannot_fall_back_to_api_without_reference(server, monkeypatch):
    monkeypatch.setattr(tasks, "_reference", lambda _: None)
    server.auth = "apikey"
    with pytest.raises(ProbeError, match="unavailable"):
        server.run("route")
    assert not server.starts and not server.calls and server.closed


def test_command_is_locked_to_subscription_and_read_only(tmp_path):
    args = rpc._command("codex.exe", tmp_path)
    assert 'model_provider="openai"' in args and 'forced_login_method="chatgpt"' in args
    assert 'sandbox_mode="read-only"' in args and 'web_search="disabled"' in args
    assert "shell_tool" in args and "memories" in args and "mcp_servers={}" in args


@pytest.mark.skipif(
    not reference_setup.SOURCE.is_file(), reason="Windows bundled reference absent"
)
def test_real_reference_scores_only_synthetic_text(tmp_path):
    reference_setup.install(tmp_path)
    artifact = tasks._reference(tmp_path)
    scores, weak = tasks._score(artifact, tasks._TASKS["route"][0])
    assert type(weak) is bool
    assert len(scores) == 34 and sum(scores.values()) == pytest.approx(1)
    from amo.model_inventory import _shares

    text = tasks.reply_body(tasks._TASKS["route"][0])
    features = tasks.extract(text)
    tasks.attach_term_scores(features, text, artifact)
    ev = features["catalog_evidence"]
    assert ev["ranking"] == "uniform-v1" and "pair" not in ev
    assert scores == _shares(artifact["ensemble"]["catalog"], ev)
    assert tasks._score(artifact, "好。") == (None, True)
