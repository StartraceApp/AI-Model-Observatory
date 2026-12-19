"""Local operator commands. Management credentials stay in the current user profile."""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import webbrowser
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


def start(store):
    if running() and not managed():
        raise SystemExit("该端口由其他实例使用")
    if not running():
        with (store.root / "service.log").open("ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "amo", "serve"],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        for _ in range(100):
            if running() and managed():
                break
            if process.poll() is not None:
                raise SystemExit("启动失败，请检查 " + str(store.root / "service.log"))
            time.sleep(0.2)
        else:
            raise SystemExit("启动超时，请运行 amo doctor")
        if os.name == "nt":
            # Release the launcher handle while the Windows runtime is intact.
            # A retained startup frame can otherwise outlive handle finalization.
            del process
    print(URL)


def stop():
    proc = managed()
    if not proc:
        print("当前实例已停止")
        return
    (home() / "stop").touch()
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
    if managed() or running():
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
            print("五分钟内有效的一次性配对码", store.pairing(), flush=True)
            webbrowser.open(URL)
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
    elif a.cmd == "install":
        executable = shutil.which("pnpm.cmd" if os.name == "nt" else "pnpm")
        if not executable:
            raise SystemExit("需要 pnpm")
        for part in ("web", "extension"):
            for command in (["install", "--frozen-lockfile"], ["run", "build"]):
                subprocess.run([executable, *command], cwd=ROOT / part, check=True)
