"""Read-only field coverage. Never serialize database identifiers, values or raw text."""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .storage import DEFAULTS, home

CLIENTS = ("chatgpt", "codex", "local")
SOURCES = ("live", "import")
PATHS = ("dom", "history_json", "sse", "sse_fallback")
PHASES = ("partial", "final", "cancelled", "error")
METADATA = (
    "selected_model",
    "model_slug",
    "dom_model_slug",
    "default_model_slug",
    "requested_model_slug",
    "resolved_model_slug",
    "configured_model",
    "history_report",
    "reasoning_effort",
    "client_version",
    "model_version",
    "error_code",
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "context_window",
    "compact_count",
    "quota_used_pct",
    "tests_passed",
    "tests_failed",
)
TIMING = (
    "started_at",
    "headers_ms",
    "ttft_ms",
    "total_ms",
    "reasoning_ms",
    "network_ms",
    "page_hidden",
    "long_task_ms",
)
DIFFERENCES = (
    "dom_report_difference",
    "report_fields_differ",
    "history_stream_difference",
    "different_identifiers",
)


def utc(value):
    if value is None:
        return None
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp.astimezone(UTC).isoformat()


def projection():
    # Only constant column names here. SQLite returns presence bits even for the
    # two local pseudonyms. No raw payloads, settings secrets or model labels.
    fields = {
        "conversation_id": "length(conversation_id)>0",
        "message_id": "length(message_id)>0",
        "tools": "json_array_length(record,'$.tools')>0",
        "intervals_ms": "json_array_length(record,'$.timing.intervals_ms')>0",
        "partial_checkpoint": "EXISTS(SELECT 1 FROM json_each(record,'$.milestones'))",
        "reported_model": "json_extract(record,'$.reported_model') IS NOT NULL",
    }
    for group, names in (("metadata", METADATA), ("timing", TIMING)):
        for key in names:
            fields[key] = f"json_extract(record,'$.{group}.{key}') IS NOT NULL"
    columns = [f"({expr}) AS {key}" for key, expr in fields.items()]
    columns += [
        "phase",
        "raw IS NOT NULL AS raw_present",
        "json_extract(record,'$.metadata.web_capture') AS path",
        "json_extract(record,'$.metadata.historical_dom') AS historical",
        "json_type(record,'$.metadata.sse_reported') AS stream_label",
        "json_extract(record,'$.timing.headers_ms') AS headers",
        "json_extract(record,'$.timing.ttft_ms') AS first_content",
        "json_extract(record,'$.timing.total_ms') AS elapsed",
        "json_extract(record,'$.comparison')='different_identifiers' AS different_identifiers",
    ]
    for name in DIFFERENCES[:-1]:
        columns.append(
            f"EXISTS(SELECT 1 FROM json_each(record,'$.conflicts') WHERE value='{name}') AS {name}"
        )
    return fields, ", ".join(columns)


def inspect_row(row, fields, web, number):
    present = [key for key in fields if row[key]]
    phase = row["phase"] if row["phase"] in PHASES else "unverified"
    path = row["path"] if web and row["path"] in PATHS else "unverified"
    stream = path in ("sse", "sse_fallback")
    if row["historical"] != int(not stream):
        path, stream = "unverified", False
    stream_label = (
        {"true": True, "false": False}.get(row["stream_label"]) if stream else None
    )
    differences = [name for name in DIFFERENCES if row[name]]
    times = [
        row[k] for k in ("headers", "first_content", "elapsed") if row[k] is not None
    ]
    invalid = any(
        not isinstance(x, (int, float)) or x < 0 for x in times
    ) or times != sorted(times)
    timing = (
        "inconsistent"
        if invalid
        else (
            "ordered"
            if row["first_content"] is not None and row["elapsed"] is not None
            else "incomplete"
        )
    )
    gaps = []
    if phase != "final":
        gaps.append("no_final")
    if web:
        if not stream:
            gaps.append("no_explicit_sse_join")
        elif path == "sse_fallback":
            gaps.append("stream_degraded")
        if stream_label is not True:
            gaps.append("no_explicit_stream_label")
        if not row["dom_model_slug"]:
            gaps.append("no_dom_label")
        if not row["selected_model"]:
            gaps.append("no_selection")
    if not row["reported_model"]:
        gaps.append("no_reported_label")
    if not row["started_at"]:
        gaps.append("no_request_start")
    if timing != "ordered":
        gaps.append("timing_" + timing)
    return {
        "number": number,
        "phase": phase,
        "path": path if web else "not_applicable",
        "sse_reported": stream_label,
        "timing": timing,
        "present": present,
        "differences": differences,
        "gaps": gaps,
        "raw_present": bool(row["raw_present"]),
    }


def audit(path, *, client="chatgpt", source="live", since=None, until=None, limit=100):
    if client not in CLIENTS or source not in SOURCES or limit < 0:
        raise ValueError("invalid filter")
    since, until = utc(since), utc(until)
    if since and until and since >= until:
        raise ValueError("empty time interval")
    fields, columns = projection()
    where = ["client=?", "source=?"]
    params = [client, source]
    # ingest stores first observation in UTC via datetime.isoformat().
    for op, bound in ((">=", since), ("<", until)):
        if bound:
            where.append(f"observed_at {op} ?")
            params.append(bound)
    query = f"SELECT {columns} FROM replies WHERE {' AND '.join(where)} ORDER BY observed_at DESC,id DESC"
    counts = {
        k: Counter()
        for k in ("present", "phase", "path", "timing", "differences", "gaps")
    }
    counts["present"].update({k: 0 for k in fields})
    details = []
    n = raw = joined = labelled = complete = 0
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        setting = db.execute(
            "SELECT value FROM settings WHERE name='save_raw'"
        ).fetchone()
        enabled = json.loads(setting[0]) if setting else DEFAULTS["save_raw"]
        if type(enabled) is not bool:
            raise ValueError("invalid setting")
        for row in db.execute(query, params):
            n += 1
            item = inspect_row(row, fields, client == "chatgpt", n)
            raw += item["raw_present"]
            joined += item["path"] in ("sse", "sse_fallback")
            labelled += item["sse_reported"] is True
            complete += (
                source == "live"
                and item["path"] == "sse"
                and item["phase"] == "final"
                and item["sse_reported"] is True
                and "reported_model" in item["present"]
                and "started_at" in item["present"]
                and item["timing"] == "ordered"
            )
            for key, counter in counts.items():
                value = item[key]
                counter.update(value if isinstance(value, list) else [value])
            if len(details) < limit:
                details.append(item)
    return {
        "format": 1,
        "scope": {
            "client": client,
            "source": source,
            "since": since,
            "until_exclusive": until,
        },
        "status": "no_samples" if not n else "observations_only",
        "source_independently_verified": False,
        "messages": n,
        "dom_sse_join": joined,
        "sse_reported": labelled,
        "live_final_sse_with_report_and_ordered_timing": complete,
        "privacy": {
            "save_raw_now": enabled,
            "rows_with_raw": raw,
            "all_sample_raw_null": not raw if n else None,
        },
        "counts": counts,
        "details_newest_first": details,
        "omitted_details": n - len(details),
        "limits": [
            "来源由采集端声明。只统计 live 或单独指定的 import，排除 replay 和 controlled。需人工核对采集场景。",
            "按回复首次观测时间筛选合并快照。字段可能来自后续补注。编号仅在本报告内有效。",
            "关联表示采集端声明同消息匹配。缺失不证明接口已移除，标识差异不证明后端切换。",
            "当前原文设置不代表历史。空样本不能验证数据链路或隐私。报告不判定模型身份。",
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="只读检查 AMO 回复字段覆盖，输出脱敏 JSON。"
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=home() / "amo.sqlite3",
        help="现有 SQLite 文件，默认使用 AMO_HOME",
    )
    parser.add_argument("--client", choices=CLIENTS, default="chatgpt")
    parser.add_argument(
        "--source", choices=SOURCES, default="live", help="单独统计实时采集或导入"
    )
    parser.add_argument("--since", help="含起点，带时区的 ISO 8601 时间")
    parser.add_argument("--until", help="不含终点，带时区的 ISO 8601 时间")
    parser.add_argument(
        "--limit", type=int, default=100, help="最多展示最近多少条逐消息摘要，0 仅汇总"
    )
    args = parser.parse_args(argv)
    try:
        report = audit(
            args.db,
            client=args.client,
            source=args.source,
            since=args.since,
            until=args.until,
            limit=args.limit,
        )
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        parser.error(
            "无法审计。请检查数据库是否存在、可读且版本匹配，时间是否带时区且起点早于终点，条数是否非负。"
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["messages"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
