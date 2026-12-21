"""Local operator commands. Management credentials stay in the current user profile."""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import webbrowser
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID

import httpx
import psutil

from .storage import Store, dump, home

ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("AMO_PORT", "18765"))
URL = f"http://127.0.0.1:{PORT}"


def running():
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            return client.get(URL + "/api/health").json().get("service") == "amo"
    except (httpx.HTTPError, ValueError):
        return False


def managed():
    try:
        info = json.loads((home() / "process.json").read_text())
        proc = psutil.Process(info["pid"])
        if abs(proc.create_time() - info["created"]) < 0.01 and info["port"] == PORT:
            return proc
    except (OSError, ValueError, KeyError, psutil.Error):
        pass
    return None


def serve(store):
    import asyncio

    import uvicorn

    from .api import create_app

    if managed() or running():
        raise SystemExit("服务已运行或端口已占用")
    pidfile = store.root / "process.json"
    stopfile = store.root / "stop"
    stopfile.unlink(missing_ok=True)
    pidfile.write_text(
        dump(
            {
                "pid": os.getpid(),
                "created": psutil.Process().create_time(),
                "port": PORT,
            }
        )
    )
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(store, PORT),
            host="127.0.0.1",
            port=PORT,
            access_log=False,
            proxy_headers=False,
            timeout_graceful_shutdown=5,
        )
    )

    async def run():
        task = asyncio.create_task(server.serve())
        while not task.done():
            if stopfile.exists():
                server.should_exit = True
            await asyncio.sleep(0.25)
        await task

    try:
        asyncio.run(run())
    finally:
        pidfile.unlink(missing_ok=True)
        stopfile.unlink(missing_ok=True)


def _spawn(root, *command):
    with (root / "service.log").open("ab") as log:
        return subprocess.Popen(
            [sys.executable, "-m", *command],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )


def _launch(root):
    process = _spawn(root, "amo", "serve")
    deadline = time.monotonic() + 25
    while True:
        worker = managed()
        if worker and running():
            return worker
        if process.poll() is not None:
            raise SystemExit("启动失败，请检查 " + str(root / "service.log"))
        if time.monotonic() >= deadline:
            raise SystemExit("启动超时，请运行 amo doctor")
        time.sleep(0.2)


def _lifecycle(root):
    if os.name == "nt":
        from .recovery import lifecycle

        return lifecycle(root)
    return nullcontext()


def start(store):
    with _lifecycle(store.root):
        worker = managed()
        if running():
            if not worker:
                raise SystemExit("该端口由其他实例使用")
        elif worker:
            raise SystemExit("服务进程存在但尚未就绪，请运行 amo doctor")
        else:
            worker = _launch(store.root)
        if os.name == "nt":
            from .recovery import attach

            attach(store.root, worker)
    print(URL)


def open_panel(store, *, review_hooks=False):
    """Hand off a single-use invite without passing it to a browser command line."""
    # The file lives in the same private user directory as the local database.
    # Its name contains no credentials. Fragments never enter HTTP request URLs.
    opened = False
    try:
        with (
            tempfile.TemporaryDirectory(dir=store.root, prefix="panel-") as tmp,
            store.panel_launch(URL) as (code, pending),
        ):
            page = Path(tmp) / "Startrace.html"
            if page.drive.startswith("\\\\"):
                raise OSError("Requires a local data directory")
            review = "&review=hooks" if review_hooks else ""
            page.write_text(
                '<!doctype html><meta charset="utf-8">'
                '<meta name="referrer" content="no-referrer">'
                "<title>星鉴 · Startrace</title>正在连接星鉴…"
                f'<script>location.replace("{URL}/#connect={code}{review}")</script>',
                encoding="utf-8",
            )
            opened = webbrowser.open(page.as_uri())
            if opened:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if not pending():
                        return True
                    time.sleep(0.2)
    except (OSError, webbrowser.Error, sqlite3.Error):
        pass
    print("星鉴已启动，但未能确认浏览器连接。若面板已打开并连接，可以关闭此窗口。")
    print(f"可双击 Start.cmd 重试，或在浏览器打开 {URL} 后双击 Pair.cmd 手动配对。")
    if not opened:
        try:
            webbrowser.open(URL)
        except (OSError, webbrowser.Error):
            pass
    return False


def stop():
    root = home()
    with _lifecycle(root):
        if os.name == "nt":
            from .recovery import disarm

            disarm(root)
        proc = managed()
        if not proc:
            print("当前实例已停止")
            return
        (root / "stop").touch()
        try:
            proc.wait(15)
        except psutil.TimeoutExpired:
            raise SystemExit("仍在等待当前操作结束，请稍后检查状态")


def backup(store, target):
    target = Path(target)
    with target.open("xb"):
        pass
    dst = sqlite3.connect(target)
    try:
        with store.db() as db:
            db.backup(dst)
    finally:
        dst.close()
    if os.name != "nt":
        target.chmod(0o600)


def restore(store, path):
    if managed() or running() or _watching(store.root):
        raise SystemExit("恢复前请停止服务和采集器")
    src = sqlite3.connect(
        Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True
    )
    try:
        if (
            src.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or not src.execute("SELECT 1 FROM settings WHERE name='salt'").fetchone()
        ):
            raise SystemExit("备份校验失败")
        if src.execute("PRAGMA user_version").fetchone()[0] > len(
            list((ROOT / "amo/migrations").glob("*.sql"))
        ):
            raise SystemExit("请先升级 AMO")
        backup(store, store.root / f"before-restore-{time.time_ns()}.sqlite3")
        with store.db() as db:
            src.backup(db)
            db.execute("DELETE FROM sessions")
            db.execute("DELETE FROM pairing")
    finally:
        src.close()


def _watching(root):
    if os.name != "nt":
        return False
    from .recovery import registered

    return bool(registered(root))


def main():
    args = sys.argv[1:]
    # Only the explicit diagnostic launcher supplies this variable to amo.exe.
    bridge = os.environ.get("AMO_RECEIPT_CLI")
    if bridge and Path(sys.argv[0]).name.lower() in ("amo", "amo.exe"):
        from .receipt_bridge import run

        raise SystemExit(run(bridge, args))
    if args and args[0] in (
        "train",
        "evaluate",
        "test",
        "diagnostics",
        "drift",
        "audit",
        "catalog",
        "codex-study",
        "codex-rollouts",
        "codex-history",
        "codex-test",
    ):
        cmd = args[0]
        module = {
            "train": "amo.ml",
            "evaluate": "amo.ml",
            "test": "pytest",
            "diagnostics": "amo.diagnostics",
            "drift": "amo.drift",
            "audit": "amo.field_audit",
            "catalog": "amo.catalog",
            "codex-study": "amo.codex_study",
            "codex-rollouts": "amo.rollout_monitor",
            "codex-history": "amo.codex_history",
            "codex-test": "amo.codex_test",
        }[cmd]
        tail = args if cmd in ("train", "evaluate") else args[1:]
        raise SystemExit(
            subprocess.call(
                [sys.executable, "-m", module, *tail],
                cwd=ROOT if cmd == "test" else None,
            )
        )
    parser = argparse.ArgumentParser(
        prog="amo",
        epilog="另有 codex-study / codex-rollouts / codex-history / codex-test / train / evaluate / test / diagnostics / drift / audit / catalog 子命令",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in (
        "serve",
        "start",
        "restart",
        "stop",
        "status",
        "doctor",
        "pair",
        "open",
        "revoke",
        "install",
        "check-web",
        "import-chatgpt",
    ):
        sub.add_parser(name)
    for name in ("backup", "restore", "import", "codex-import"):
        p = sub.add_parser(name)
        p.add_argument("path", type=Path)
        if name == "restore":
            p.add_argument("--confirm", action="store_true", required=True)
    p = sub.add_parser("codex-watch")
    p.add_argument("--root", type=Path)
    p = sub.add_parser(
        "codex-hook", help="检查、安装或撤销当前用户的 Codex 回复指标钩子"
    )
    p.add_argument(
        "action",
        choices=("status", "install", "uninstall", "menu"),
        default="status",
        nargs="?",
    )
    p = sub.add_parser("codex-reply-link", help="生成单条 Codex 实时回复的本机详情链接")
    p.add_argument("thread_id", type=UUID)
    p.add_argument("turn_id", type=UUID)
    p = sub.add_parser("monitor", help="持续观察本地 Codex 主会话")
    p.add_argument(
        "action", choices=("enable", "disable", "status"), default="status", nargs="?"
    )
    for name in ("export", "training-data"):
        p = sub.add_parser(name)
        p.add_argument("path", type=Path)
        if name == "export":
            p.add_argument("--include-raw", action="store_true")
        if name == "training-data":
            p.add_argument("--client", required=True)
    a = parser.parse_args()
    if a.cmd == "codex-hook":
        from .codex_hook import run

        raise SystemExit(run(a.action))
    if a.cmd == "install":
        # Build first. Opening the database here would mark a fresh install as an upgrade.
        executable = shutil.which("pnpm.cmd" if os.name == "nt" else "pnpm")
        if not executable:
            raise SystemExit("需要 pnpm")
        for part in ("web", "extension"):
            for command in (["install", "--frozen-lockfile"], ["run", "build"]):
                subprocess.run([executable, *command], cwd=ROOT / part, check=True)
        if os.name == "nt":
            from . import reference_setup, setup_options

            print(reference_setup.install())
            if sys.stdin and sys.stdin.isatty() and setup_options._supported():
                raise SystemExit(setup_options.first_run())
        return
    store = Store()
    if a.cmd == "serve":
        serve(store)
    elif a.cmd == "codex-reply-link":
        from .reply_link import reply_url

        print(reply_url(store, str(a.thread_id), str(a.turn_id)))
    elif a.cmd == "monitor":
        from .background import configure, status

        if a.action != "status":
            with store.db(True) as db:
                configure(db, {"monitor_enabled": a.action == "enable"})
            if a.action == "enable":
                start(store)
        result = status(store)
        if result["enabled"] and not running():
            result.update(state="degraded", running=False, reason="service_stopped")
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif a.cmd == "check-web":
        from .web_check import run

        run(store)
    elif a.cmd == "import-chatgpt":
        from .imports import wizard

        wizard(store)
    elif a.cmd in ("start", "restart", "open"):
        if a.cmd == "restart":
            stop()
        start(store)
        if a.cmd == "open":
            print("正在连接默认浏览器…", flush=True)
            if open_panel(store) is False:
                # The service is healthy. Keep the manual connection instructions visible.
                raise SystemExit(2)
    elif a.cmd == "stop":
        stop()
    elif a.cmd == "pair":
        print(store.pairing())
    elif a.cmd == "revoke":
        with store.db(True) as db:
            db.execute("DELETE FROM sessions")
            db.execute("DELETE FROM pairing")
    elif a.cmd in ("status", "doctor"):
        with store.db() as db:
            report = {
                "running": running(),
                "managed": bool(managed()),
                "watching": _watching(store.root),
                "url": URL,
                "records": db.execute("SELECT count(*) FROM replies").fetchone()[0],
            }
            if a.cmd == "doctor":
                report.update(
                    python=sys.version.split()[0],
                    data=str(store.root),
                    database=db.execute("PRAGMA quick_check").fetchone()[0],
                    dashboard=(ROOT / "web/dist/index.html").exists(),
                    extension=(ROOT / "extension/dist/manifest.json").exists(),
                    node=bool(shutil.which("node")),
                    pnpm=bool(shutil.which("pnpm")),
                    settings=store.settings(db),
                )
            print(json.dumps(report, indent=2))
    elif a.cmd == "backup":
        backup(store, a.path)
    elif a.cmd == "restore":
        restore(store, a.path)
    elif a.cmd == "import":
        from .imports import load

        print("已导入", load(store, a.path))
    elif a.cmd.startswith("codex-"):
        from .codex import Reader, watch

        if a.cmd == "codex-watch":
            watch(store, a.root)
        else:
            reader = Reader(store, a.path)
            print(dump({"accepted": reader.scan(), "skipped": reader.ignored}))
    elif a.cmd == "export":
        from .api import export_data
        from .engine import summary

        kind = a.path.suffix[1:].lower()
        if kind not in ("json", "csv", "parquet"):
            parser.error("输出扩展名应为 json、csv 或 parquet")
        with store.db() as db:
            data, _ = export_data(
                [
                    summary(r)
                    | (
                        {"raw": json.loads(r["raw"]) if r["raw"] else None}
                        if a.include_raw
                        else {}
                    )
                    for r in db.execute(
                        "SELECT record,review,raw FROM replies ORDER BY observed_at"
                    )
                ],
                kind,
            )
        with a.path.open("xb") as f:
            f.write(data)
    elif a.cmd == "training-data":
        from .engine import training_rows

        with store.db() as db, a.path.open("x", encoding="utf-8") as f:
            for r in training_rows(db, a.client):
                f.write(dump(r) + "\n")
