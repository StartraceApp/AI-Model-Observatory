"""Keep routing evidence and the content-only prediction independent."""

import json
import math
import re
import sqlite3
from datetime import UTC, datetime

from .monitor_policy import reply_reminders_on
from .reply_display import model_caption, model_summary
from .reply_ensemble import METHOD
from .reply_evidence import MODEL_IDENTIFIER

_NAME = re.compile(MODEL_IDENTIFIER)


def fingerprint_score(match, model):
    """Accept only a complete, versioned distribution from the controlled pool."""
    if not isinstance(match, dict) or not model:
        return None
    shares = match.get("candidate_shares")
    version = match.get("version")
    if (
        match.get("method") != METHOD
        or match.get("pool") != "controlled_reference"
        or not isinstance(version, str)
        or not version
        or not isinstance(shares, dict)
        or model not in shares
        or len(shares) < 3
        or not all(
            isinstance(k, str)
            and _NAME.fullmatch(k)
            and type(x) in (int, float)
            and 0 <= x <= 1
            for k, x in shares.items()
        )
        or not math.isclose(math.fsum(shares.values()), 1, abs_tol=1e-6)
    ):
        return None
    return {"version": version, "shares": shares}


def strong_signal(score, model):
    """Preserve the independent, stricter three-turn disagreement rule."""
    if not score:
        return None
    shares = score["shares"]
    (name, share), (_, next_share) = sorted(shares.items(), key=lambda p: -p[1])[:2]
    margin = share - next_share
    if name == model or share < 0.70 or margin < 0.30 or shares[model] > 0.15:
        return None
    return {"name": name, "share": share, "margin": margin, "version": score["version"]}


def fingerprint_signal(match, model):
    return strong_signal(fingerprint_score(match, model), model)


def prefer_prediction(match, prediction):
    """A personal classifier remains the fallback when no catalog is available."""
    return bool(
        prediction
        and (prediction.get("top_labels") or prediction.get("label"))
        and not (match or {}).get("catalog_shares")
    )


def behavior_summary(match, prediction=None, *, rollouts_enabled=True):
    # Deliberately leave out request, configuration and server labels.
    return model_summary(
        {"historical_match": match, "prediction": prediction},
        rollouts_enabled=rollouts_enabled,
    )


def preview(index, thread, record_id, result, draft, *, measured=None):
    """Use only completed, earlier turns and a locally measured draft."""
    requests = result.get("requested_models") or []
    if (
        not draft
        or not index.settings["drift_enabled"]
        or not index.settings["receipts_enabled"]
        or result.get("reported_model")
        or result.get("reported_models")
        or result.get("response_model")
        or result.get("response_header_model")
        or result.get("routing_conflict")
        or result.get("fingerprint_conflict")
        or result.get("mixed_configuration")
        or result.get("assisted")
        or result.get("branched_history")
        or result.get("state") != "active"
        or len(requests) > 1
    ):
        return False
    requested = requests[0] if requests else result.get("configured_model")
    if requests and result.get("configured_model") not in (None, requested):
        return False
    score = fingerprint_score(result.get("historical_match"), requested)
    if not score:
        return False
    try:
        from .ml.features import extract
        from .monitor_signals import preview_warning
        from .probe_queue import confirm_mode
        from .reply_similarity import add_text_evidence
        from .schema import reply_body

        if index.db is None or confirm_mode(index.db):
            return False
        features = measured
        if not features:
            # Standalone callers may not have scored this draft yet.
            from pathlib import Path

            path = index.db.execute("PRAGMA database_list").fetchone()[2]
            if not path:
                return False
            clean = reply_body(draft)
            features = extract(clean)
            add_text_evidence(Path(path).parent, features, clean)
        warning = preview_warning(
            index,
            thread,
            record_id,
            requested,
            strong_signal(score, requested),
            features,
            score=score,
            basis="requested" if requests else "configured",
            started_at=result.get("started_at"),
        )
        if warning:
            return (
                "fingerprint_trend"
                if warning["kind"] == "fingerprint_trend"
                else "fingerprint_warning"
            )
        return False
    except (sqlite3.Error, KeyError, OSError, TypeError, ValueError, ImportError):
        return False


def stale_monitor(root):
    try:
        status = json.loads((root / "monitor-status.json").read_bytes())
        seen = datetime.fromisoformat(status["last_scan_at"])
        return (datetime.now(UTC) - seen).total_seconds() > 60
    except (ValueError, KeyError, OSError, TypeError):
        return False


_PREVIOUS = {
    "reported_mismatch": "上条回报不符",
    "reported_reroute": "上条发生改道",
    "response_mismatch": "上条响应标识不符",
    "reported_switch": "上条回报切换",
    "digital_retest_mismatch": "上条数字复测不符",
    "backend_fingerprint_change": "上条后端指纹变化",
    "suspected_routing_change": "上条疑似改道",
    "suspected_fingerprint_mismatch": "上条指纹连续偏离",
    "fingerprint_trend": "上轮检测到多轮指纹偏离，建议核对",
    "reported_fingerprint_trend": "上轮回报与多轮指纹有差异，建议核对",
    "gray_model_observed": "上条首次出现灰测",
}


def previous_warning(index, thread, current_id, started_at):
    """A final receipt can post after an immutable footer. Scope it to the next turn only."""
    from uuid import UUID

    if not reply_reminders_on(index.settings):
        return None
    try:
        if not (
            index.settings["rollouts_enabled"] or index.settings.get("receipts_enabled")
        ):
            return None
        conversation = index.key("codex", "live", index.key(str(UUID(thread))))
        at = datetime.fromisoformat(started_at).astimezone(UTC).isoformat()
        rows = index.db.execute(
            """
          WITH prior AS (
              SELECT id,phase,updated_at,record FROM replies
              WHERE conversation_id=? AND id!=? AND client='codex' AND source='live'
              AND observed_at<? ORDER BY observed_at DESC,id DESC LIMIT 1
          )
          SELECT a.kind FROM prior p
          JOIN monitor_alert_receipts c ON c.anchor=p.id
          JOIN monitor_alert_dependencies d ON d.reply_id=p.id AND d.alert_id=c.id
          JOIN monitor_alerts a ON a.id=c.id
          WHERE p.phase='final' AND p.updated_at<? AND a.time<=? AND a.delivery_status!='muted'
            AND a.time>=coalesce((SELECT max(json_extract(value,'$')) FROM settings
                                   WHERE name IN ('reminders_since','reply_reminders_since')),'')
            AND json_type(p.record,'$.metadata.background_main')='true'
            AND (json_type(p.record,'$.metadata.rollout_audited')='true'
                 OR json_type(p.record,'$.metadata.receipt_audited')='true')
            AND a.epoch=(SELECT json_extract(value,'$') FROM settings WHERE name='monitor_since')
            AND julianday(json_extract(p.record,'$.timing.started_at'))>=julianday(a.epoch)
        """,
            (conversation, current_id, at, at, at),
        )
        kinds = {row[0] for row in rows}
        if not kinds:
            return None
        from .monitor_alerts import TEXT_WARNINGS
        from .probe_queue import confirm_mode

        if confirm_mode(index.db):
            kinds.difference_update(TEXT_WARNINGS)
        for kind in _PREVIOUS:
            if kind not in kinds:
                continue
            if kind == "gray_model_observed":
                if not index.settings["rollouts_enabled"]:
                    continue
            elif not index.settings.get("receipts_enabled", True):
                continue
            if (kind in TEXT_WARNINGS or kind == "digital_retest_mismatch") and not (
                index.settings["inference_enabled"] and index.settings["drift_enabled"]
            ):
                continue
            return kind
    except (ValueError, TypeError, sqlite3.Error, KeyError):
        return None
    return None


def catalog_hint(index, started_at):
    """Show new account-wide releases on the next ordinary reply, independently of its model."""
    if not index.settings.get("rollouts_enabled") or not reply_reminders_on(
        index.settings
    ):
        return []
    try:
        from .monitor_signals import _model

        at = datetime.fromisoformat(started_at).astimezone(UTC).isoformat()
        rows = index.db.execute(
            """
            SELECT kind,json_extract(evidence,'$.model') FROM monitor_alerts
            WHERE kind IN ('gray_catalog_added','gray_catalog_released')
            AND source='model_catalog' AND time<=? AND delivery_status!='muted'
            AND time>=coalesce((SELECT max(json_extract(value,'$')) FROM settings
                                 WHERE name IN ('reminders_since','reply_reminders_since')),'')
            AND epoch=(SELECT json_extract(value,'$') FROM settings WHERE name='monitor_since')
            AND time > coalesce((
              SELECT max(updated_at) FROM replies
              WHERE client='codex' AND source='live' AND phase='final' AND updated_at<?
              AND json_type(record,'$.metadata.background_main')='true'
            ),epoch) ORDER BY time DESC,id DESC LIMIT 3
        """,
            (at, at),
        )
        labels = {"gray_catalog_added": "新灰测", "gray_catalog_released": "转正式"}
        return [labels[kind] + " " + model for kind, model in rows if _model(model)]
    except (ValueError, TypeError, KeyError, sqlite3.Error):
        return []


_TREND_KINDS = ("fingerprint_trend", "reported_fingerprint_trend")


def comparison_caption(result):
    """One line. A report for an in-progress turn is not a final receipt."""
    summary = result["model_summary"]
    behavior = result.get("behavior_summary") or {}
    selected = result.get("selected_model")
    configured = result.get("configured_model")
    requests = result.get("requested_models") or []
    body = result.get("response_model")
    reports = result.get("reported_models") or (
        [result["reported_model"]] if result.get("reported_model") else []
    )
    baseline = selected or configured
    requested = requests[0] if len(requests) == 1 else None
    target = requested or (baseline if not requests else None)
    # Do not print configuration as a receipt. Keep gray labels even when
    # the marked model is a request and not a top behavioral candidate.
    gray = result.get("gray_names", ())

    def display(name):
        return name + ("【灰测】" if name in gray else "")

    parts = []
    if baseline:
        parts.append(("选择 " if selected else "配置 ") + display(baseline))
    if requests and (len(requests) > 1 or requested != baseline):
        parts.append("请求 " + "、".join(map(display, requests)))
    if reports:
        parts.append(
            (
                "本轮回报 "
                if result.get("state") == "active" or len(reports) > 1
                else "回报 "
            )
            + "、".join(map(display, reports))
        )
    if body and body not in reports:
        parts.append("响应体 " + display(body))
    if not reports and not body and result.get("step_model"):
        parts.append("步骤回报 " + display(result["step_model"]))
    elif not reports and not body:
        parts.append(
            {
                "disabled": "回执已关闭",
                "restart": "重启 Codex 接收回执",
                "unattached": "回执未接入",
                "repair": "回执入口异常",
                "listening": "待终稿回执",
            }.get(result.get("receipt_connection"), "回报未捕获")
        )
    from .catalog_scope import caption

    scope = caption(result)
    if scope:
        parts.append(scope)
    lead = behavior if behavior.get("source") in ("inferred", "reference") else summary
    if lead["source"] in ("inferred", "reference"):
        parts.append(("库内最像 " if scope else "指纹 ") + model_caption(lead))
    if recent := result.get("probe_check"):
        if recent.get("kind") == "conflict":
            parts.append("近期专测分歧")
        elif recent.get("model"):
            titles = {
                "both": "近期双测",
                "traceone": "近期TraceOne",
                "digital": "近期数字",
            }
            if title := titles.get(recent.get("kind")):
                if recent.get("changed"):
                    title = "综合参考"
                parts.append(title + " " + display(recent["model"]))
    if not reply_reminders_on(result):
        return " · ".join(parts)
    if result.get("routing_conflict") or (body and reports and body not in reports):
        parts.append("⚠ 回报冲突")
    elif len(reports) > 1:
        parts.append("⚠ 多个回报")
    elif reports and target and reports[0].casefold() != target.casefold():
        parts.append("⚠ 回报不符")
    elif body and target and body.casefold() != target.casefold():
        parts.append("⚠ 响应标识不符")
    elif selected and configured and selected != configured:
        parts.append("⚠ 配置不符")
    elif requested and baseline and requested != baseline:
        parts.append("⚠ 请求不符")
    elif result.get("fingerprint_warning"):
        parts.append("⚠ 指纹连续偏离")
    prior = result.get("previous_warning")
    if prior in _PREVIOUS:
        if prior == "gray_model_observed":
            if not gray:
                parts.append(_PREVIOUS[prior])
        elif prior == "backend_fingerprint_change":
            if not any(part.startswith("⚠ ") for part in parts):
                parts.append("提示 " + _PREVIOUS[prior])
        elif prior not in _TREND_KINDS and not any(
            part.startswith("⚠ ") for part in parts
        ):
            parts.append("⚠ " + _PREVIOUS[prior])
    if not any(part.startswith(("⚠ ", "提示 ")) for part in parts):
        if result.get("fingerprint_trend") and not (reports or body):
            parts.append("提示 多轮指纹偏离，建议核对")
        elif prior in _TREND_KINDS:
            parts.append("提示 " + _PREVIOUS[prior])
    parts.extend(result.get("catalog_hints", ()))
    if result.get("monitor_offline"):
        parts.append("后台离线")
    return " · ".join(parts)
