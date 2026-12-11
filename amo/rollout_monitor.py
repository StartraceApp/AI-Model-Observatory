"""Codex rollout evidence from local AMO records and operator-selected notifications."""

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .rollout_fields import (
    EXPERIMENT,
    SOURCE_FIELD,
    extract_rollout,
    valid_rollout_signal,
)
from .rollouts import _assemble
from .storage import Store, home, now


def report_path(path):
    uri = Path(path).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        for attempt in range(2):
            with db:
                db.execute("BEGIN")
                if not Store.settings(db)["rollouts_enabled"]:
                    return {"enabled": False}
                from .rollout_behavior import apply_week_lock, assemble_behavior

                result = evidence_snapshot(db)
                result["enabled"] = True
                weekly = assemble_behavior(db)
                try:
                    result["model_behavior"] = apply_week_lock(db, weekly)
                except sqlite3.OperationalError as exc:
                    # A collector committed during the analysis. Restart without
                    # blocking the collector or publishing a second weekly panel.
                    if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY:
                        raise
                    db.rollback()
                    if attempt == 0:
                        continue
                    weekly.pop("panel_digest", None)
                    result["model_behavior"] = weekly | {
                        "status": "insufficient",
                        "reason": "concurrent_updates",
                        "groups": [],
                        "flagged_groups": 0,
                        "tested_groups": 0,
                    }
                return result


def evidence_snapshot(db):
    from .rollout_markers import assemble_markers

    result = _assemble(db, valid_rollout_signal)
    result["markers"] = assemble_markers(db)
    total, yes, no, both = db.execute(
        """SELECT count(*),total(hi),total(1-lo),total(hi-lo)
               FROM (SELECT min(enrolled) lo,max(enrolled) hi FROM rollout_notifications
                     WHERE experiment=? GROUP BY live_thread)""",
        (EXPERIMENT,),
    ).fetchone()
    result["thread_notifications"] = {
        "threads": total,
        "enrolled_threads": int(yes),
        "not_enrolled_threads": int(no),
        "conflicting_threads": int(both),
        "source_field": SOURCE_FIELD,
        "experiment": EXPERIMENT,
    }
    return result


def inspect_notification(path):
    # The input can contain a whole thread. Read one bounded JSON document,
    # discard everything except the verified field and ID needed for local matching.
    if path.suffix.lower() != ".json" or not path.is_file() or path.is_symlink():
        raise ValueError("请选择单个本地 JSON 通知文件")
    with path.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("通知文件超过 1 MiB")
    obj = json.loads(data)
    if (
        not isinstance(obj, dict)
        or set(obj) - {"jsonrpc", "method", "params"}
        or obj.get("jsonrpc", "2.0") != "2.0"
    ):
        raise ValueError("需要原始 app-server 通知")
    signals = extract_rollout(obj.get("method"), obj.get("params"))
    if not signals:
        return None, None
    thread = obj["params"]["thread"].get("id")
    if not isinstance(thread, str) or not re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread
    ):
        raise ValueError("通知缺少有效的 Codex 线程标识")
    return thread, signals[0]


def save_notification(store, thread, signal):
    if not valid_rollout_signal(signal):
        raise ValueError("字段未注册")
    sid = store.key(thread)
    live, imported = (store.key("codex", source, sid) for source in ("live", "import"))
    with store.db(True) as db:
        settings = store.settings(db)
        if not all(
            settings[k]
            for k in ("capture_enabled", "codex_enabled", "rollouts_enabled")
        ):
            raise PermissionError("Codex 采集已暂停")
        matched = db.execute(
            """SELECT 1 FROM replies WHERE client='codex' AND source IN ('live','import')
               AND conversation_id IN (?,?) AND phase='final'
               AND json_type(record,'$.metadata.rollout_audited')='true' LIMIT 1""",
            (live, imported),
        ).fetchone()
        if not matched:
            raise ValueError("需要已采集并检查过的 Codex 主会话")
        return bool(
            db.execute(
                "INSERT OR IGNORE INTO rollout_notifications VALUES (?,?,?,?,?)",
                (
                    live,
                    imported,
                    signal["experiment"],
                    int(signal["value"] == "enrolled"),
                    now(),
                ),
            ).rowcount
        )


def remove_orphans(db):
    db.execute(
        """DELETE FROM rollout_notifications WHERE NOT EXISTS (
           SELECT 1 FROM replies WHERE client='codex' AND source IN ('live','import')
           AND phase='final' AND conversation_id IN (live_thread,import_thread)
           AND json_type(record,'$.metadata.rollout_audited')='true')"""
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--notification", type=Path, help="本地单条 thread/started JSON 通知"
    )
    parser.add_argument(
        "--apply", action="store_true", help="保存已匹配主会话的实验布尔值"
    )
    args = parser.parse_args()
    if args.apply and not args.notification:
        parser.error("--apply 需要 --notification")
    try:
        if args.notification:
            thread, signal = inspect_notification(args.notification)
            result = {
                "scope": "thread",
                "provenance": "operator_supplied",
                "signal": signal,
                "written": False,
            }
            if signal and args.apply:
                result["written"] = save_notification(Store(), thread, signal)
        else:
            result = report_path(home() / "amo.sqlite3")
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        # A parse error can include a private filename or fragment.
        parser.exit(2, f"无法读取或匹配本机灰测证据 ({type(exc).__name__})\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
