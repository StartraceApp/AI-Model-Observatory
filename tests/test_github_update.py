"""Isolated release feed, fully simulated restart and local lab API checks."""

import io
import json
import os
import zipfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from amo import __version__, cli
from amo import github_update as gh
from amo import update_package as up
from amo.api import create_app
from amo.storage import Store

NEXT = "0.4.0"


def release(version=NEXT):
    files = dict.fromkeys(up.REQUIRED, b"unchanged")
    files["amo/__init__.py"] = f'__version__ = "{version}"\n'.encode()
    files["pyproject.toml"] = f'[project]\nname="test"\nversion="{version}"'.encode()
    files["uv.lock"] = f'[[package]]\nname="test"\nversion="{version}"'.encode()
    files["web/dist/index.html"] = version.encode()
    files[f"amo/gray_packs/new-{version}.json"] = b"{}"
    return seal(files, version)


def seal(files, version):
    files[up.MANIFEST] = json.dumps(
        {
            "format": 1,
            "repository": up.REPO,
            "version": version,
            "files": {k: up.digest(v) for k, v in files.items() if k != up.MANIFEST},
        }
    ).encode()
    return files


def archive(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return buf.getvalue()


def metadata(data, version=NEXT):
    return {
        "tag_name": "v" + version,
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": f"Startrace-Windows-v{version}.zip",
                "id": 42,
                "digest": "sha256:" + up.digest(data),
                "size": len(data),
                "state": "uploaded",
            }
        ],
    }


@pytest.fixture
def local(tmp_path, monkeypatch):
    root = tmp_path / "星鉴 安装"
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("AMO_HOME", str(profile))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(gh, "ROOT", root)
    for name, content in release(__version__).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return gh.Updates(profile)


def test_repository_rename_preserves_installed_identity(local, monkeypatch):
    original = "a13718434469/AI-Model-Observatory"
    repository = "StartraceApp/Startrace"
    local.file.write_text(json.dumps({"repo": original, "automatic": True}))
    files = release()
    data = archive(files)
    calls = []

    def github(args, **kwargs):
        calls.append(args[4])
        content = (
            data if args[4].endswith("/42") else json.dumps([metadata(data)]).encode()
        )
        return SimpleNamespace(returncode=0, stdout=content)

    monkeypatch.setattr(gh.shutil, "which", lambda _: "gh")
    monkeypatch.setattr(gh.subprocess, "run", github)
    status = local.check()
    assert status["automatic"] and status["managed"] and status["state"] == "available"
    assert status["repo"] == repository
    assert (
        status["release_url"] == f"https://github.com/{repository}/releases/tag/v{NEXT}"
    )
    assert json.loads(local.file.read_bytes())["repo"] == original
    payload = gh._request("releases/assets/42", binary=True)
    assert calls == [
        f"repos/{repository}/releases?per_page=50",
        f"repos/{repository}/releases/assets/42",
    ]
    assert json.loads(files[up.MANIFEST])["repository"] == original
    assert up.unpack(payload, NEXT, up.digest(data)) == files


@pytest.mark.parametrize("failure", [OSError(), gh.subprocess.TimeoutExpired("gh", 15)])
def test_public_release_feed_when_cli_unusable(local, monkeypatch, failure):
    def failed(*args, **kwargs):
        raise failure

    def public(request):
        assert request.url.host == "api.github.com"
        assert request.url.path == "/repos/StartraceApp/Startrace/releases"
        assert "Authorization" not in request.headers
        return gh.httpx.Response(200, json=[metadata(b"zip")])

    client = gh.httpx.Client
    monkeypatch.setattr(gh.shutil, "which", lambda _: "gh")
    monkeypatch.setattr(gh.subprocess, "run", failed)
    monkeypatch.setattr(
        gh.httpx,
        "Client",
        lambda **kwargs: client(transport=gh.httpx.MockTransport(public), **kwargs),
    )
    assert local.check()["state"] == "available"


def test_background_schedule_and_rollback(local, monkeypatch):
    data = archive(release())
    calls = []

    def fetch(path, binary=False):
        calls.append((path, binary))
        if binary:
            assert path == "releases/assets/42"
            return data
        return json.dumps(
            [
                metadata(data),
                metadata(data, "0.10.0") | {"draft": True},
                metadata(data, "2.0.0") | {"prerelease": True},
            ]
        ).encode()

    def installed(version):
        assert up.baseline(local.location, version)
        assert (local.location / "web/dist/index.html").read_text() == version

    monkeypatch.setattr(gh, "_request", fetch)
    monkeypatch.setattr(cli, "managed", lambda: SimpleNamespace(pid=os.getpid()))
    monkeypatch.setattr(cli, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(gh, "_boot", installed)
    launched = []
    monkeypatch.setattr(
        gh.subprocess, "Popen", lambda args, **kw: launched.append(args)
    )
    local.tick()
    assert not calls
    local.configure(True)
    local.tick()
    assert local.status()["state"] == "installing" and len(launched) == 1
    local.tick()
    assert len(calls) == 1
    custom = local.location / "user-notes.txt"
    custom.write_text("keep")
    gh.apply(NEXT, os.getpid())
    assert local.status()["state"] == "installed"
    assert calls.count("stop") == 1 and custom.read_text() == "keep"
    assert list((local.location / ".startrace-backups").glob("*/web/dist/index.html"))


def test_restart_failure_restores_every_changed_file(local):
    def fail(version):
        assert up.baseline(local.location, version)
        raise RuntimeError()

    with pytest.raises(RuntimeError):
        up.replace_release(local.location, __version__, NEXT, release(), fail)
    for key, value in release(__version__).items():
        assert (local.location / key).read_bytes() == value
    assert not (local.location / f"amo/gray_packs/new-{NEXT}.json").exists()


@pytest.mark.parametrize(
    "reason", ["git", "changes", "runtime", "migrations", "collision"]
)
def test_review_required_before_touching_local_files(reason, local):
    target = release()
    if reason == "git":
        (local.location / ".git").mkdir()
    if reason == "changes":
        (local.location / "amo/api.py").write_bytes(b"user edit")
    if reason == "runtime":
        target["pyproject.toml"] += b'\ndependencies=["added"]'
    if reason == "migrations":
        target["amo/migrations/006_x.sql"] = b"change"
    if reason == "collision":
        (local.location / f"amo/gray_packs/new-{NEXT}.json").write_bytes(b"custom")
    with pytest.raises(up.ManualUpdate):
        up.plan(local.location, __version__, NEXT, seal(target, NEXT))


@pytest.mark.parametrize(
    "name",
    [
        "../history",
        "amo/../file",
        "amo/C:/other",
        r"amo\bad",
        "amo/COM1.txt",
        "amo/.env",
        "amo/CON",
        "amo/replies.sqlite",
        "web/node_modules/x",
        "amo/entry.ps1:other",
    ],
)
def test_invalid_names_not_extracted(name):
    data = archive(seal(release() | {name: b"bad"}, NEXT))
    with pytest.raises(ValueError):
        up.unpack(data, NEXT, up.digest(data))


def test_digest_identity_and_file_tampering():
    valid = archive(release())
    assert up.unpack(valid, NEXT, up.digest(valid)) == release()
    with pytest.raises(ValueError):
        up.unpack(valid, NEXT, "0" * 64)
    for files in [
        release() | {"amo/api.py": b"changed"},
        release() | {up.MANIFEST: b"{}"},
    ]:
        bad = archive(files)
        with pytest.raises(ValueError):
            up.unpack(bad, NEXT, up.digest(bad))


def test_check_throttle_and_manual_mode(local, monkeypatch):
    calls = []
    (local.location / ".git").mkdir()

    def feed(path, binary=False):
        calls.append(path)
        return json.dumps([metadata(b"zip")]).encode()

    monkeypatch.setattr(gh, "_request", feed)
    local.configure(True)
    local.tick()
    local.tick()
    assert len(calls) == 1
    assert not local.status()["managed"]
    assert local.install(NEXT)["state"] == "manual"
    assert len(calls) == 1


def test_untrusted_metadata_and_changed_asset(local, monkeypatch):
    row = metadata(b"payload")
    row["assets"][0]["digest"] = None
    monkeypatch.setattr(gh, "_request", lambda *_: json.dumps([row]))
    assert local.check()["state"] == "manual"
    row.update(metadata(b"v1"))
    assert local.check()["state"] == "available"
    local._write(local._read() | {"state": "installing"})
    row.update(metadata(b"v2"))
    monkeypatch.setattr(cli, "stop", lambda: pytest.fail("unexpected service restart"))
    gh.apply(NEXT, os.getpid())
    assert local.status()["state"] == "error"


def test_authenticated_lab_and_release_api(local, monkeypatch):
    monkeypatch.setattr(gh, "_request", lambda *_: b"[]")
    store = Store()
    with TestClient(create_app(store, 18765), base_url="http://127.0.0.1:18765") as c:
        for path in ("updates", "gray-lab"):
            assert c.get("/api/" + path).status_code == 401
        token = c.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        c.headers["authorization"] = "Bearer " + token
        assert c.get("/api/updates").json()["current"] == __version__
        assert c.post("/api/updates/check", json={}).json()["state"] == "empty"
        assert (
            c.post("/api/updates/config", json={"automatic": "false"}).status_code
            == 422
        )
        assert c.post("/api/updates/config", json={"automatic": True}).json()[
            "automatic"
        ]
        assert (
            c.post("/api/updates/install", json={"version": NEXT}).json()["state"]
            == "empty"
        )
        pack = c.get("/api/gray-lab").json()["packs"][0]
        body = {"pack_id": pack["id"], "offline": True, "answers": "Q1 test"}
        path = "/api/gray-lab/score"
        assert c.post(path, json=body).json()["verdict"] == "incomplete"
        assert c.post(path, json=body | {"offline": "true"}).status_code == 422
        assert c.post(path, json=body | {"answers": "q" * 33000}).status_code == 413
        assert c.post(path, json=body | {"pack_id": "../etc"}).status_code == 400
        assert (
            c.post(
                path, json=body | {"answers": '{"Q1":"unknown","Q2":"example"}'}
            ).status_code
            == 200
        )
        assert not c.get("/api/state").json()["diagnostics"]


def test_slow_download_still_owns_install(local, monkeypatch):
    from datetime import UTC, datetime, timedelta

    payload = archive(release())
    began = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    calls = []

    def fetch(path, binary=False):
        if not binary:
            return json.dumps([metadata(payload)]).encode()
        calls.append(path)
        assert local.status()["state"] == "installing"
        assert "updater" not in local.status()
        assert local.check()["state"] == "installing"
        return payload

    monkeypatch.setattr(gh, "_request", fetch)
    monkeypatch.setattr(cli, "managed", lambda: SimpleNamespace(pid=os.getpid()))
    monkeypatch.setattr(cli, "stop", lambda: None)
    monkeypatch.setattr(gh, "_boot", lambda version: None)
    assert local.check()["state"] == "available"
    local._write(local._read() | {"state": "installing", "began": began})
    gh.apply(NEXT, os.getpid())
    assert local.status()["state"] == "installed"
    assert "updater" not in local._read()
    assert calls == ["releases/assets/42"]


@pytest.mark.parametrize("identity", [None, [], [-1, 0], [os.getpid(), 0]])
def test_stale_updater_pid_can_be_retried(local, identity):
    from datetime import UTC, datetime, timedelta

    began = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    local._write({"state": "installing", "began": began, "updater": identity})
    assert local.status()["state"] == "error"
