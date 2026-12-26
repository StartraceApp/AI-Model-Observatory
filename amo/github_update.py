"""Opt-in stable GitHub releases. A separate local process handles service restarts."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psutil

from . import __version__
from .storage import home, now
from .update_package import (
    MAX_ZIP,
    VERSION,
    ManualUpdate,
    baseline,
    digest,
    plan,
    replace_release,
    unpack,
)
from .update_package import REPO as PACKAGE_REPO

# Only the release feed moved. Existing manifests and saved settings share
# the original package identity, which older clients also check on upgrade.
REPO = "StartraceApp/Startrace"
ROOT = Path(__file__).resolve().parents[1]
INTERVAL = timedelta(hours=12)
ACCESS = "暂时无法读取 GitHub 发行版。请检查网络，稍后再试。无需安装 GitHub CLI。"
MANUAL = "检测到本机改动、环境依赖或数据库结构变化。已保留原安装，请单独安装新版本。"
FAILED = "更新包未通过校验或安装失败。请核对正式版本和本地服务状态。"
LOCK = threading.RLock()


def _request(path, binary=False):
    """Use the user's existing gh session or public GitHub. Never read auth files."""
    accept = "application/octet-stream" if binary else "application/vnd.github+json"
    limit = MAX_ZIP if binary else 4_000_000
    endpoint = f"repos/{REPO}/{path}"
    cli = shutil.which("gh.exe" if os.name == "nt" else "gh")
    if cli:
        env = dict(
            os.environ,
            GH_PROMPT_DISABLED="1",
            GH_NO_UPDATE_NOTIFIER="1",
            GH_PAGER="cat",
        )
        env.pop("GH_DEBUG", None)
        try:
            proc = subprocess.run(
                [
                    cli,
                    "api",
                    "--hostname",
                    "github.com",
                    endpoint,
                    "-H",
                    "Accept: " + accept,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                timeout=90 if binary else 15,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            pass  # A broken or timed out CLI must not block the public feed.
        else:
            if not proc.returncode and len(proc.stdout) <= limit:
                return proc.stdout
    # Public installations need neither a CLI nor a token. Never send user headers.
    url = httpx.URL("https://api.github.com/" + endpoint)
    with httpx.Client(trust_env=False, timeout=15, follow_redirects=False) as client:
        for _ in range(3):
            with client.stream("GET", url, headers={"Accept": accept}) as response:
                if binary and response.is_redirect:
                    url = url.join(response.headers["location"])
                    if (
                        url.scheme == "https"
                        and url.host
                        in (
                            "release-assets.githubusercontent.com",
                            "objects.githubusercontent.com",
                            "github-releases.githubusercontent.com",
                        )
                        and not url.userinfo
                        and url.port in (443, None)
                    ):
                        continue
                    raise ValueError("bad download host")
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > limit:
                        raise ValueError("too large")
                    data.extend(chunk)
                return bytes(data)
    raise ValueError("too many redirects")


def _version(value):
    if isinstance(value, str) and re.fullmatch(VERSION, value):
        return tuple(map(int, value.split(".")))
    return ()


def latest():
    # Do not silently use source archives or prereleases if a publisher forgot the ZIP.
    rows = json.loads(_request("releases?per_page=50"))
    if not isinstance(rows, list):
        raise TypeError("bad feed")
    candidates = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("draft") is not False
            or row.get("prerelease") is not False
        ):
            continue
        tag = row.get("tag_name")
        if isinstance(tag, str) and tag.startswith("v") and _version(tag[1:]):
            candidates.append(row)
    if not candidates:
        return None
    row = max(candidates, key=lambda r: _version(r["tag_name"][1:]))
    version = row["tag_name"][1:]
    name = f"Startrace-Windows-v{version}.zip"
    assets = [
        a
        for a in row.get("assets", [])
        if isinstance(a, dict) and a.get("name") == name
    ]
    entry = {
        "latest": version,
        "release_url": f"https://github.com/{REPO}/releases/tag/v{version}",
    }
    if len(assets) == 1:
        a = assets[0]
        match = re.fullmatch(r"sha256:([0-9a-f]{64})", str(a.get("digest")))
        if (
            match
            and a.get("state") == "uploaded"
            and type(a.get("size")) is int
            and 0 < a["size"] <= MAX_ZIP
            and type(a.get("id")) is int
            and a["id"] > 0
        ):
            entry.update(asset=a["id"], sha=match[1], size=a["size"])
    return entry


def _updater_alive(data):
    # A slow download may still be active. A recycled PID is not the updater.
    try:
        pid, created = data["updater"]
        proc = psutil.Process(pid)
        return proc.create_time() == created and proc.is_running()
    except (KeyError, TypeError, ValueError, OverflowError, OSError, psutil.Error):
        return False


class Updates:
    def __init__(self, profile, location=None):
        self.location = Path(location or ROOT).resolve()
        identity = digest(str(self.location).encode())[:16]
        self.file = Path(profile) / f"updates-{identity}.json"

    def _read(self):
        try:
            data = json.loads(self.file.read_bytes())
            if isinstance(data, dict) and data.get("repo") == PACKAGE_REPO:
                return data
        except (ValueError, OSError):
            pass
        return {}

    def _write(self, state):
        state["repo"] = PACKAGE_REPO
        with tempfile.NamedTemporaryFile(dir=self.file.parent, delete=False) as fp:
            fp.write(json.dumps(state).encode())
        os.replace(fp.name, self.file)
        return self.status()

    def status(self):
        data = self._read()
        managed = False
        try:
            managed = bool(baseline(self.location, __version__))
        except (OSError, ValueError, TypeError):
            pass
        state = data.get("state", "idle")
        version = data.get("latest")
        error = data.get("error")
        if state == "installing":
            try:
                stale = datetime.now(UTC) - datetime.fromisoformat(
                    data["began"]
                ) > timedelta(minutes=6)
            except (KeyError, ValueError, TypeError):
                stale = True
            if stale and not _updater_alive(data):
                state, error = "error", FAILED
        if (
            version
            and _version(version) <= _version(__version__)
            and state in ("manual", "available")
        ):
            state, error = "current", None
        return {
            "repo": REPO,
            "current": __version__,
            "latest": version,
            "automatic": data.get("automatic") is True,
            "state": state,
            "checked_at": data.get("checked_at"),
            "managed": managed,
            "error": error,
            "release_url": f"https://github.com/{REPO}/releases/tag/v{version}"
            if _version(version)
            else None,
        }

    def configure(self, automatic):
        with LOCK:
            if self.status()["state"] == "installing":
                return self.status()
            return self._write(self._read() | {"automatic": automatic})

    def check(self):
        with LOCK:
            old = self.status()
            if old["state"] == "installing":
                return old
            update = {
                "checked_at": now(),
                "automatic": old["automatic"],
                "state": "empty",
            }
            try:
                release = latest()
                if release:
                    update.update(release)
                    if _version(release["latest"]) <= _version(__version__):
                        update["state"] = "current"
                    elif "asset" not in release:
                        update.update(
                            state="manual",
                            error="缺少符合版本号的 Windows 包或 GitHub SHA-256 摘要。",
                        )
                    elif not old["managed"]:
                        update.update(
                            state="manual", error="源码目录只检查更新，不覆盖本地文件。"
                        )
                    else:
                        update["state"] = "available"
            except (
                ValueError,
                OSError,
                TypeError,
                KeyError,
                httpx.HTTPError,
                subprocess.SubprocessError,
            ):
                update.update(state="error", error=ACCESS)
            return self._write(update)

    def tick(self):
        status = self.status()
        if not status["automatic"] or status["state"] == "installing":
            return
        try:
            if (
                datetime.now(UTC) - datetime.fromisoformat(status["checked_at"])
                < INTERVAL
            ):
                return
        except (TypeError, ValueError):
            pass
        state = self.check()
        if state["state"] == "available" and state["automatic"]:
            self.install(state["latest"], automatic=True)

    def install(self, version, *, automatic=False):
        from .cli import managed

        with LOCK:
            status = self.status()
            if (
                status["state"] != "available"
                or not status["managed"]
                or status["latest"] != version
                or not _version(version)
                or (automatic and not status["automatic"])
            ):
                return status
            proc = managed()
            data = self._read()
            if (
                self.location != ROOT
                or self.file.parent.resolve() != home()
                or not proc
                or proc.pid != os.getpid()
            ):
                return self._write(
                    data
                    | {
                        "state": "manual",
                        "error": "请从本安装的 Start.cmd 启动星鉴后重试。",
                    }
                )
            result = self._write(
                data | {"state": "installing", "began": now(), "error": None}
            )
            try:
                subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        "-m",
                        "amo.github_update",
                        version,
                        str(proc.pid),
                    ],
                    cwd=ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    start_new_session=os.name != "nt",
                )
            except OSError:
                return self._write(data | {"state": "error", "error": FAILED})
            return result


def _boot(version):
    from .cli import URL, managed, stop

    try:
        subprocess.run(
            [sys.executable, "-I", "-B", "-m", "amo", "start"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=35,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with httpx.Client(trust_env=False, timeout=4) as client:
            check = client.get(URL + "/api/health").json()
            if (
                not managed()
                or not check.get("dashboard")
                or check.get("version") != version
                or client.get(URL + "/").status_code != 200
            ):
                raise ValueError("new service failed")
    except (OSError, ValueError, subprocess.SubprocessError, httpx.HTTPError):
        if managed():
            stop()
        raise


def apply(version, pid):
    from .cli import managed, stop

    updates = Updates(home())
    data = updates._read()
    if (
        data.get("state") != "installing"
        or data.get("latest") != version
        or not _version(version)
    ):
        return
    stopped = False
    try:
        proc = psutil.Process()
        updates._write(data | {"updater": [proc.pid, proc.create_time()]})
        release = latest()
        if not release or any(
            k not in release or data.get(k) != release[k]
            for k in ("latest", "asset", "sha", "size")
        ):
            raise ValueError("release changed")
        payload = _request(f"releases/assets/{release['asset']}", binary=True)
        if len(payload) != release["size"]:
            raise ValueError("invalid size")
        files = unpack(payload, version, release["sha"])
        plan(ROOT, __version__, version, files)
        proc = managed()
        if not proc or proc.pid != pid:
            raise ManualUpdate("different service")
        stop()
        stopped = True
        replace_release(ROOT, __version__, version, files, _boot)
        stopped = False
        data.update(state="installed", error=None)
    except ManualUpdate:
        data.update(state="manual", error=MANUAL)
    except (Exception, SystemExit):  # noqa: BLE001 -- never log a redirect, private feed or gh error
        data.update(state="error", error=FAILED)
    finally:
        try:
            updates._write(data)
        finally:
            if stopped and not managed():
                _boot(__version__)


if __name__ == "__main__" and len(sys.argv) == 3:
    apply(sys.argv[1], int(sys.argv[2]))
