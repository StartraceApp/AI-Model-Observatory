import io
import json
import sys

import httpx
import pytest

from amo import diagnostics as d
from amo.diagnostics import __main__ as cli
from amo.storage import Store


def _enable(store, active):
    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings(name,value) VALUES ('active_enabled',?)",
            (json.dumps(active),),
        )


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    return Store()


def test_cli_grade_save_requires_active_and_excludes_answer(store, monkeypatch):
    args = [
        "amo.diagnostics",
        "grade",
        "math",
        "--save",
        "--client",
        "chatgpt",
        "--target",
        "manual",
    ]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(sys, "stdin", io.StringIO("PRIVATE_ANSWER"))
    with pytest.raises(SystemExit):
        cli.main()
    _enable(store, True)
    cli.main()
    with store.db() as db:
        rows = db.execute("SELECT result FROM diagnostics").fetchall()
    assert len(rows) == 1 and "PRIVATE_ANSWER" not in rows[0][0]
    record = json.loads(rows[0][0])
    assert record["client"] == "chatgpt" and record["target"] == "manual"
    assert record["item_id"] == d.generate("math", 42)["id"]
    assert record["status"] == "invalid_output" and record["score"] == 0


def test_cli_run_local_confirmation_and_save(store, monkeypatch):
    item = d.generate("math", 42)
    requests = []

    def mock(request):
        requests.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": str(item["_key"])}}]}
        )

    def mocked_run(*args, **kwargs):
        return d.run_local(*args, transport=httpx.MockTransport(mock), **kwargs)

    monkeypatch.setattr(cli, "run_local", mocked_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amo.diagnostics",
            "run-local",
            "math",
            "--model",
            "offline",
            "--endpoint",
            "http://127.0.0.1:8000/v1/chat/completions",
            "--max-requests",
            "1",
            "--save",
        ],
    )
    stdin = io.StringIO("RUN 1\n")
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)
    with pytest.raises(SystemExit):
        cli.main()
    assert not requests
    _enable(store, True)
    cli.main()
    with store.db() as db:
        raw = db.execute("SELECT result FROM diagnostics").fetchone()[0]
    result = json.loads(raw)
    assert (
        len(requests) == 1
        and result["target"] == "offline"
        and result["client"] == "local"
    )
    assert result["score"] == 1 and result["item_id"] == item["id"]
    assert "prompt" not in raw and "_key" not in raw


def test_disable_between_requests(store):
    _enable(store, True)
    sent = []

    def respond(request):
        sent.append(request)
        _enable(store, False)
        return httpx.Response(200, json={"choices": [{"message": {"content": "42"}}]})

    with pytest.raises(PermissionError):
        d.run_local(
            [d.generate("math", 1)] * 2,
            "http://127.0.0.1:8000/v1/chat/completions",
            "local",
            confirmed=True,
            max_requests=2,
            transport=httpx.MockTransport(respond),
        )
    assert len(sent) == 1
