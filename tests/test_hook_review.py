"""No real Codex profile, trust changes or CLI invocation in the test suite."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from amo import codex_hook as hooks
from amo import hook_review as review
from amo import setup_options as setup
from amo.api import create_app
from amo.storage import Store

ORIGIN = "http://127.0.0.1:18765"
ROUTE = "/api/setup/hook-review"
DIGEST = "sha256:" + "d" * 64


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / "Codex 测试"
    root.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(root))
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "amo"))
    monkeypatch.setattr(review.observed, "locate", lambda: (None, "bundled"))
    monkeypatch.setattr(review, "_list", lambda *_: pytest.fail("unexpected CLI call"))
    source = root / "hooks.json"
    _, event, group = hooks.current_definition()
    _, stop, terminal = hooks.current_definition(stop=True)
    other = {"hooks": [{"type": "command", "command": "echo unrelated"}]}
    doc = {"hooks": {event: [other, group], stop: [terminal]}}
    source.write_text(json.dumps(doc), encoding="utf8")
    return SimpleNamespace(
        root=root,
        source=source,
        config=root / "config.toml",
        doc=doc,
        submit=event,
        stop=stop,
        group=group,
        terminal=terminal,
    )


def _item(path, event, group):
    handler = group["hooks"][0]
    key = "stop" if event == "Stop" else "user_prompt_submit"
    return {
        "source": "user",
        "key": f"{path}:{key}:0:0",
        "sourcePath": str(path),
        "handlerType": "command",
        "eventName": event[0].lower() + event[1:],
        "timeoutSec": handler["timeout"],
        "statusMessage": handler["statusMessage"],
        "command": handler["command"],
        "trustStatus": "untrusted",
        "enabled": True,
        "isManaged": False,
        "currentHash": DIGEST,
    }


def _field(key, body):
    return "[hooks.state." + json.dumps(key, ensure_ascii=False) + "]\n" + body + "\n"


@pytest.mark.skipif(os.name != "nt", reason="Windows legacy launcher")
def test_legacy_hook_verifies_only_the_original_windows_command(profile, monkeypatch):
    p = profile
    python, event, _ = hooks.current_definition()
    suffix = " -I -X utf8 -m amo.reply_link"
    path = python.as_posix()
    handler = {
        "type": "command",
        "command": f'"{path}"' + suffix,
        "commandWindows": "& '" + path.replace("'", "''") + "'" + suffix,
        "timeout": 5,
        "statusMessage": "AMO · 回复指标",
    }
    p.doc["hooks"][event][1] = {"hooks": [handler]}
    p.source.write_text(json.dumps(p.doc), encoding="utf8")
    p.config.write_text(
        _field(f"{p.source}:user_prompt_submit:1:0", f'trusted_hash = "{DIGEST}"'),
        encoding="utf8",
    )

    def inventory(binary, work, env):
        source = work / "codex/hooks.json"
        groups = json.loads(source.read_bytes())["hooks"]
        items = []
        for ev, entries in groups.items():
            item = _item(source, ev, entries[0])
            if ev == event:
                item["command"] = handler["commandWindows"]
            items.append(item)
        return items

    monkeypatch.setattr(review, "_list", inventory)
    assert review.review()["hook"] == "trusted"
    handler["commandWindows"] += " extra"
    p.source.write_text(json.dumps(p.doc), encoding="utf8")
    assert review.review()["hook"] == "unknown"


def test_read_only_rebuilds_only_exact_definitions_in_isolation(profile, monkeypatch):
    p = profile
    monkeypatch.setenv("EXAMPLE_PRIVACY_SENTINEL", "test-only")
    p.config.write_text(
        'model = "unrelated"\n'
        + _field(f"{p.source}:user_prompt_submit:1:0", f'trusted_hash = "{DIGEST}"')
        + _field(f"{p.source}:stop:0:0", "enabled = false"),
        encoding="utf8",
    )
    before = {child: child.read_bytes() for child in p.root.iterdir()}
    temporary = []

    def inventory(binary, work, env):
        temporary.append(work)
        assert "EXAMPLE_PRIVACY_SENTINEL" not in env and binary == "bundled"
        assert Path(env["CODEX_HOME"]) == work / "codex"
        assert work != p.root and env["HTTP_PROXY"] == "http://127.0.0.1:1"
        assert env["OTEL_SDK_DISABLED"] == "true"
        path = work / "codex/hooks.json"
        assert list(path.parent.iterdir()) == [path]
        assert json.loads(path.read_bytes()) == {
            "hooks": {p.submit: [p.group], p.stop: [p.terminal]}
        }
        return [_item(path, p.submit, p.group), _item(path, p.stop, p.terminal)]

    monkeypatch.setattr(review, "_list", inventory)
    assert review.review() == {"hook": "trusted", "terminal": "disabled"}
    assert len(temporary) == 1 and not temporary[0].exists()
    assert before == {child: child.read_bytes() for child in p.root.iterdir()}


@pytest.mark.parametrize(
    "change",
    [
        {"eventName": "stop"},
        {"source": "project"},
        {"handlerType": "agent"},
        {"command": "echo other"},
        {"currentHash": "wrong"},
        {"sourcePath": "elsewhere"},
        {"trustStatus": "managed"},
        {"matcher": "different"},
        {"isManaged": True},
        {"key": "different"},
        {"async": True},
        {"pluginId": "plugin"},
    ],
)
def test_foreign_or_unsupported_cli_response_does_not_authorize(
    profile, monkeypatch, change
):
    p = profile
    p.config.write_text(
        _field(f"{p.source}:user_prompt_submit:1:0", f'trusted_hash = "{DIGEST}"'),
        encoding="utf8",
    )

    def inventory(binary, work, env):
        path = work / "codex/hooks.json"
        return [
            _item(path, p.submit, p.group) | change,
            _item(path, p.stop, p.terminal),
        ]

    monkeypatch.setattr(review, "_list", inventory)
    assert review.review() == {"hook": "unknown", "terminal": "untrusted"}


def test_modified_missing_duplicate_and_wrong_group_position(profile, monkeypatch):
    p = profile
    monkeypatch.setattr(review, "_hashes", lambda _: {p.submit: DIGEST, p.stop: DIGEST})
    p.config.write_text(
        _field(f"{p.source}:user_prompt_submit:0:0", f'trusted_hash = "{DIGEST}"')
        + _field(
            f"{p.source}:stop:0:0", f'trusted_hash = "{DIGEST.replace("d", "f")}"'
        ),
        encoding="utf8",
    )
    assert review.review() == {"hook": "untrusted", "terminal": "modified"}
    p.doc["hooks"][p.submit].append(p.group)
    p.doc["hooks"][p.stop] = []
    p.source.write_text(json.dumps(p.doc), encoding="utf8")
    assert review.review() == {"hook": "unknown", "terminal": "missing"}


def test_ambiguity_disabled_and_concurrent_changes(profile, monkeypatch):
    p = profile
    p.config.write_text("[features]\nhooks = false\n", encoding="utf8")
    assert review.review() == {"hook": "disabled", "terminal": "disabled"}
    p.config.write_text("[hooks.state]\n", encoding="utf8")

    def changing(groups):
        p.config.write_text("# modified", encoding="utf8")
        return dict.fromkeys(groups, DIGEST)

    monkeypatch.setattr(review, "_hashes", changing)
    assert review.review() == {"hook": "unknown", "terminal": "unknown"}
    p.source.write_text('{"hooks":{},"hooks":{}}', encoding="utf8")
    assert review.review() == {"hook": "unknown", "terminal": "unknown"}


def test_legacy_or_custom_handler_kept(profile, monkeypatch):
    p = profile
    p.group["hooks"][0]["commandWindows"] = "different local command"
    p.source.write_text(json.dumps(p.doc), encoding="utf8")
    original = p.source.read_bytes()

    def check(groups):
        assert groups == {"Stop": [p.terminal]}
        return {"Stop": DIGEST}

    monkeypatch.setattr(review, "_hashes", check)
    assert review.review() == {"hook": "unknown", "terminal": "untrusted"}
    assert original == p.source.read_bytes()


def test_inventory_sends_only_handshake_then_list(tmp_path):
    writes = []
    replies = iter(
        [
            (["initialize"], {"method": "notification"}),
            (["initialize"], {"id": 1, "result": {"userAgent": "test"}}),
            (
                ["initialize", "initialized", "hooks/list"],
                {
                    "id": 2,
                    "result": {
                        "data": [
                            {
                                "cwd": str(tmp_path),
                                "warnings": [],
                                "errors": [],
                                "hooks": [],
                            }
                        ]
                    },
                },
            ),
        ]
    )

    def read(limit):
        methods, value = next(replies)
        assert [w["method"] for w in writes] == methods and limit > 0
        return json.dumps(value).encode() + b"\n"

    process = SimpleNamespace(
        stdin=SimpleNamespace(
            write=lambda data: writes.append(json.loads(data)), flush=lambda: None
        ),
        stdout=SimpleNamespace(readline=read),
    )
    assert review._inventory(process, tmp_path) == []
    assert writes[-1]["params"] == {"cwds": [str(tmp_path)]}
    output = process.stdin = io.BytesIO()
    process.stdout = io.BytesIO(b'{"id":1,"error":"unsupported"}\n')
    with pytest.raises(ValueError):
        review._inventory(process, tmp_path)
    assert json.loads(output.getvalue())["method"] == "initialize"


def test_requires_manual_paired_local_post_and_never_exposes_details(
    profile, monkeypatch
):
    store = Store(profile.root.parent / "amo")
    calls = []

    def fail(*args):
        calls.append(True)
        raise OSError("private diagnostics " + DIGEST)

    monkeypatch.setattr(review, "_list", fail)
    monkeypatch.setattr(setup, "_supported", lambda: True)
    monkeypatch.setattr(setup, "_state", lambda _: {"supported": True})
    client = TestClient(
        create_app(store, 18765), base_url=ORIGIN, client=("127.0.0.1", 51234)
    )
    body = {"confirm": True}
    assert client.post(ROUTE, json=body).status_code == 401
    client.headers["authorization"] = "Bearer " + store.pair(store.pairing(), ORIGIN)
    assert client.post(ROUTE, json=body).status_code == 403
    client.headers["origin"] = ORIGIN
    assert client.post(ROUTE, json={"confirm": False}).status_code == 403
    assert client.post(ROUTE, json={"confirm": 1}).status_code == 422
    assert client.post(ROUTE, json=body | {"command": "ignored"}).status_code == 422
    assert client.get("/api/setup/options").status_code == 200
    assert not calls
    response = client.post(ROUTE, json=body)
    assert response.status_code == 200 and len(calls) == 1
    assert response.json() == {"hook": "unknown", "terminal": "unknown"}
    assert "private" not in response.text and DIGEST not in response.text
