"""Persist monitor evidence and a leased local notification outbox."""

import json
import math
import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from .monitor_policy import desktop_reminders_on
from .schema import safe_name
from .storage import dump, now

TITLES = {
    "difference_observed": "同配置跨周行为出现差异",
    "same_name_change": "同一型号的固定题表现有变化",
    "digital_preference_change": "两次数字测试最像的模型不同",
    "digital_retest_mismatch": "数字复测与请求型号不符",
    "suspected_routing_change": "持续文本特征提示路由变化",
    "reported_reroute": "客户端报告重路由",
    "reported_switch": "客户端报告模型标识切换",
    "backend_fingerprint_change": "同一型号的后端指纹发生变化",
    "reported_mismatch": "服务端报告与请求或配置不符",
    "response_mismatch": "响应体标识与请求或配置不符",
    "suspected_fingerprint_mismatch": "连续回复的指纹偏向其他型号（推测）",
    "fingerprint_trend": "多轮指纹偏离，建议核对",
    "reported_fingerprint_trend": "回报与多轮指纹有差异",
    "gray_model_observed": "首次观察到灰测型号",
    "gray_catalog_added": "本机模型目录新增灰测标记",
    "gray_catalog_released": "本机模型目录显示灰测转正式",
}
TEXT_WARNINGS = (
    "suspected_routing_change",
    "suspected_fingerprint_mismatch",
    "fingerprint_trend",
    "reported_fingerprint_trend",
)
TRUSTED = """r.client='codex' AND r.source='live' AND r.phase='final'
 AND json_type(r.record,'$.metadata.background_main')='true'
 AND (json_type(r.record,'$.metadata.rollout_audited')='true'
      OR json_type(r.record,'$.metadata.receipt_audited')='true')"""
CANON = "json_extract(r.record,'$.training_message')"
START = "json_extract(r.record,'$.timing.started_at')"
INFO = "id,kind,time,title,source,evidence,delivery_status"


def _utc(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.tzinfo is None:
        raise ValueError("Timezone-aware monitor timestamp required")
    return stamp.astimezone(UTC)


def _label(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.+-]{1,96}", value):
        return safe_name(value)
    return None


def _instant(value):
    try:
        return _utc(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _allowed(store, db, since):
    flags = store.settings(db)
    if (
        not all(
            flags[k]
            for k in (
                "monitor_enabled",
                "capture_enabled",
                "codex_enabled",
                "features_enabled",
            )
        )
        or flags["save_raw"]
        or flags["store_vectors"]
    ):
        return ()
    row = db.execute("SELECT value FROM settings WHERE name='monitor_since'").fetchone()
    if not row or _instant(json.loads(row[0])) != _utc(since):
        return ()
    kinds = []
    if flags["receipts_enabled"]:
        kinds.extend(
            (
                "reported_reroute",
                "reported_switch",
                "backend_fingerprint_change",
                "reported_mismatch",
                "response_mismatch",
            )
        )
    if flags["rollouts_enabled"]:
        kinds.extend(
            ("gray_model_observed", "gray_catalog_added", "gray_catalog_released")
        )
        if flags["drift_enabled"]:
            kinds.append("difference_observed")
    if flags["drift_enabled"]:
        kinds.append("same_name_change")
        kinds.append("digital_preference_change")
        if flags["inference_enabled"] and flags["receipts_enabled"]:
            from .probe_queue import confirm_mode

            if confirm_mode(db):
                kinds.append("digital_retest_mismatch")
            else:
                kinds.extend(TEXT_WARNINGS)
    return kinds


def _view(row):
    data = dict(row)
    data["evidence"] = json.loads(data["evidence"])
    return data


def list_alerts(store, limit=50):
    with store.db() as db:
        return [
            _view(r)
            for r in db.execute(
                f"SELECT {INFO} FROM monitor_alerts ORDER BY time DESC,id DESC LIMIT ?",
                (max(0, min(500, int(limit))),),
            )
        ]


def _save(
    store, db, kind, key, time, source, evidence, refs, anchor, epoch, profile=None
):
    if kind in TEXT_WARNINGS:
        from .probe_queue import MODE, setting

        # Re-enabling the legacy rule must not replay leads that were
        # deliberately silent while confirmation was required.
        mode = setting(db, MODE)
        if mode.get("screening") or (
            mode.get("screen_since") and _utc(time) <= _utc(mode["screen_since"])
        ):
            return None
    uid = store.key("monitor-alert-v1", kind, key)
    if anchor is not None:
        inserted = db.execute(
            "INSERT OR IGNORE INTO monitor_alert_receipts VALUES (?,?)", (uid, anchor)
        ).rowcount
        if not inserted:
            return None
    # Catalog events have no associated reply. Their transition ID and cursor
    # are committed together, independently of reply-level receipt anchors.
    resumed = dict(
        db.execute(
            """SELECT name,json_extract(value,'$') FROM settings
               WHERE name IN ('reminders_since','desktop_reminders_since')"""
        )
    )
    flags = store.settings(db)
    if not flags["reminders_enabled"] or (
        "reminders_since" in resumed and _utc(time) < _utc(resumed["reminders_since"])
    ):
        delivery = "muted"
    elif not flags["desktop_reminders"] or (
        "desktop_reminders_since" in resumed
        and _utc(time) < _utc(resumed["desktop_reminders_since"])
    ):
        delivery = "desktop_muted"
    else:
        delivery = "pending"
    inserted = db.execute(
        """INSERT OR IGNORE INTO monitor_alerts
        (id,kind,time,source,title,evidence,profile,epoch,delivery_status)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            uid,
            kind,
            time,
            source,
            TITLES[kind],
            dump(evidence),
            profile,
            epoch.isoformat(),
            delivery,
        ),
    ).rowcount
    if not inserted:
        return None
    db.executemany(
        "INSERT INTO monitor_alert_dependencies VALUES (?,?)",
        [(uid, rid) for rid in set(refs)],
    )
    return _view(
        db.execute(f"SELECT {INFO} FROM monitor_alerts WHERE id=?", (uid,)).fetchone()
    )


def _prior(db, row, begin, model, since):
    # A historical change can link two known reports across a gap. Alerts
    # require two adjacent, distinct and unambiguous completed turns.
    rows = db.execute(
        f"""SELECT id,observed_at,updated_at,reported,review,({TRUSTED}) AS trusted,
                {START} AS started, {CANON} AS turn,
                json_extract(record,'$.reported_models','$.conflicts','$.routing_conflict',
                  '$.metadata.mixed_configuration','$.metadata.error_code',
                  '$.metadata.branched_history','$.metadata.assisted',
                  '$.response_header_model','$.response_model') AS checks
                FROM replies r WHERE conversation_id=? AND source='live' AND client='codex'
                AND observed_at<=? ORDER BY observed_at DESC,id DESC LIMIT 3""",
        (row["conversation_id"], row["observed_at"]),
    ).fetchall()
    if (
        len(rows) < 2
        or rows[0]["id"] != row["id"]
        or len({r["observed_at"] for r in rows}) != len(rows)
        or rows[1]["turn"] == rows[0]["turn"]
        or rows[1]["reported"] != model
    ):
        return None
    for r in rows[:2]:
        *invalid, header, body = json.loads(r["checks"])
        if (
            not r["trusted"]
            or not r["turn"]
            or r["review"] == "quarantined"
            or any(invalid)
            or any(v and v != r["reported"] for v in (header, body))
        ):
            return None
    prior = rows[1]
    start, end = _instant(prior["started"]), _instant(prior["updated_at"])
    if start and end and since <= start <= end < begin:
        return prior["id"]
    return None


def _classifier(fields, reported):
    candidate = _label(fields.get("candidate"))
    e_value = fields.get("e_value")
    threshold = fields.get("threshold")
    support = fields.get("support_n")
    reference = fields.get("reference_n")
    version = _label(fields.get("classifier_version"))
    if not (
        reported
        and candidate
        and candidate != reported
        and version
        and fields.get("status") == "suspected"
        and fields.get("scheme") == "A"
        and type(support) is int
        and support >= 4
        and type(reference) is int
        and reference >= 24
        and all(
            type(v) in (int, float) and math.isfinite(v) for v in (e_value, threshold)
        )
        and e_value >= threshold > 1
    ):
        return None
    return {
        "reported": reported,
        "candidate": candidate,
        "support_n": support,
        "reference_n": reference,
        "e_value": e_value,
        "threshold": threshold,
        "classifier_version": version,
    }


def _events(store, db, since, current, allowed):
    from .monitor_signals import explicit_mismatch

    rows = db.execute(
        f"""SELECT r.id,r.profile,r.conversation_id,r.observed_at,r.updated_at,r.reported,
               {START} AS started,{CANON} AS turn,
               json_extract(r.record,'$.metadata.configured_model','$.metadata.reasoning_effort',
                  '$.metadata.client_version','$.metadata.reroute_count',
                  '$.metadata.requested_model_slug','$.metadata.resolved_model_slug') AS fields,
               json_extract(r.record,'$.requested_models','$.reported_models','$.conflicts',
                  '$.metadata.mixed_configuration','$.metadata.error_code','$.metadata.assisted',
                  '$.routing_conflict','$.response_model','$.metadata.model_slug','$.response_header_model') AS checks
        FROM replies r WHERE {TRUSTED} AND r.review!='quarantined'
            AND r.updated_at>=? AND r.updated_at<=? AND (
             coalesce(json_extract(r.record,'$.metadata.reroute_count'),0)>0 OR
             coalesce(r.reported,json_extract(r.record,'$.response_model')) !=
                 coalesce(json_extract(r.record,'$.requested_models[0]'),
                          json_extract(r.record,'$.metadata.requested_model_slug'),
                          json_extract(r.record,'$.metadata.configured_model')) OR
             json_extract(r.record,'$.metadata.requested_model_slug')!=json_extract(r.record,'$.metadata.resolved_model_slug') OR
             EXISTS (SELECT 1 FROM changes c WHERE c.reply_id=r.id AND c.kind IN ('reported_switch','drift')))
        ORDER BY r.updated_at,r.id""",
        (since.isoformat(), current.isoformat()),
    )
    created = []
    for row in rows:
        if not row["turn"]:
            continue
        try:
            begin = _utc(row["started"])
            finish = _utc(row["updated_at"])
        except (TypeError, ValueError, OverflowError):
            continue
        if not since <= begin <= finish <= current:
            continue
        model, effort, version, reroutes, requested, resolved = json.loads(
            row["fields"]
        )
        common = {
            "configured": _label(model),
            "effort": _label(effort),
            "client_version": _label(version),
        }
        raw_request = requested
        requested, resolved = _label(requested), _label(resolved)
        reported = _label(row["reported"])
        # A resolved target on the same explicit reroute is a single notification.
        cases = []
        if (type(reroutes) is int and reroutes > 0) or (
            requested and resolved and requested != resolved
        ):
            cases.append(
                (
                    "reported_reroute",
                    "codex_event",
                    {
                        "from_model": requested,
                        "to_model": resolved,
                        "reroute_count": reroutes if type(reroutes) is int else None,
                    },
                    [row["id"]],
                )
            )
        elif mismatch := explicit_mismatch(
            row["checks"], raw_request, row["reported"], model
        ):
            kind, details = mismatch
            cases.append((kind, "codex_event", details, [row["id"]]))
        changes = (
            ()
            if cases
            else db.execute(
                "SELECT kind,evidence FROM changes WHERE reply_id=? AND kind IN ('reported_switch','drift') ORDER BY (kind='reported_switch') DESC,id",
                (row["id"],),
            )
        )
        for kind, data in changes:
            evidence = json.loads(data)
            if kind == "reported_switch" and not cases:
                before, after = map(_label, (evidence.get("from"), evidence.get("to")))
                if (
                    before
                    and after
                    and before.casefold() != after.casefold()
                    and after == reported
                ):
                    prior = _prior(db, row, begin, before, since)
                    if prior:
                        cases.append(
                            (
                                "reported_switch",
                                "codex_event",
                                {"from_model": before, "to_model": after},
                                [prior, row["id"]],
                            )
                        )
            elif (
                kind == "drift"
                and evidence.get("kind") == "suspected_routing_change"
                and not cases
            ):
                details = _classifier(evidence, reported)
                if details:
                    cases.append(
                        (
                            "suspected_routing_change",
                            "behavior_classifier",
                            details,
                            [row["id"]],
                        )
                    )
        for kind, source, detail, refs in cases:
            if kind not in allowed:
                continue
            result = _save(
                store,
                db,
                kind,
                row["turn"],
                finish.isoformat(),
                source,
                common | detail,
                refs,
                row["id"],
                since,
                row["profile"] if kind == "suspected_routing_change" else None,
            )
            if result:
                created.append(result)
    return created


def _week(store, db, end, since):
    from .rollout_behavior import apply_week_lock, assemble_behavior

    stop = end.isoformat()
    start = (end - timedelta(weeks=2)).isoformat()
    marker = db.execute(
        "SELECT epoch,row_count,last_row,decided FROM monitor_week_checks WHERE week_end=?",
        (stop,),
    ).fetchone()
    if marker and marker["decided"]:
        return None
    count, last = db.execute(
        """SELECT count(*),coalesce(max(rowid),0) FROM replies WHERE client='codex'
                         AND source IN ('live','import') AND updated_at>=? AND updated_at<?""",
        (start, stop),
    ).fetchone()
    if marker and (marker["epoch"], marker["row_count"], marker["last_row"]) == (
        since.isoformat(),
        count,
        last,
    ):
        return None
    selected = []
    provisional = assemble_behavior(db, end, selected=selected)
    outcome = apply_week_lock(db, provisional)
    decided = provisional.get("panel_digest") is not None
    db.execute(
        "INSERT OR REPLACE INTO monitor_week_checks VALUES (?,?,?,?,?)",
        (stop, since.isoformat(), count, last, int(decided)),
    )
    if outcome["status"] != "difference_observed":
        return None
    # Each candidate group must have *all* of its selected recent answers
    # from natural background observation after activation. Old imports can
    # support the prior week. Link the complete tested panel for deletion.
    refs = set()
    recent = {}
    for r in db.execute(
        f"""SELECT r.id,{CANON} turn,{START} started,
               ({TRUSTED}) trusted,r.updated_at FROM replies r WHERE r.client='codex'
               AND r.source IN ('live','import') AND r.phase='final' AND r.updated_at>=? AND r.updated_at<?""",
        (start, stop),
    ):
        recent.setdefault(r["turn"], []).append(r)
    allowed = []
    anchors = []
    for group, (prior, after) in zip(outcome["groups"], selected, strict=True):
        for turn in [*prior, *after]:
            refs.update(r["id"] for r in recent.get(turn, ()))
        if not group["difference"]:
            continue
        chosen = []
        for turn in after:
            matching = [
                (r["updated_at"], r["id"])
                for r in recent.get(turn, ())
                if r["trusted"]
                and r["started"]
                and (began := _instant(r["started"])) is not None
                and (ended := _instant(r["updated_at"])) is not None
                and since <= began <= ended
            ]
            if matching:
                chosen.append(max(matching))
        if len(chosen) == len(after):
            allowed.append(group)
            anchors.extend(chosen)
    if not allowed:
        return None
    count = len(allowed)
    evidence = {
        k: outcome[k]
        for k in (
            "week_end",
            "prior_start",
            "recent_start",
            "weekly_alpha",
            "tested_groups",
        )
    }
    evidence.update(groups=allowed, flagged_groups=count)
    return _save(
        store,
        db,
        "difference_observed",
        stop,
        stop,
        "weekly_behavior",
        evidence,
        refs,
        max(anchors)[1],
        since,
    )


def update_alerts(store, since):
    """Return newly persisted alerts since the activation instant. Never sends notifications."""
    since = _instant(since)
    current = _utc(now())
    if since is None or since > current:
        return []
    from . import monitor_catalog
    from .monitor_signals import (
        BACKEND_CHANGE,
        BACKEND_CURSOR,
        prepare_alerts,
        prime_reported_trend,
        prime_trend,
        reported_trend_since,
        trend_since,
    )

    with store.db() as db:
        allowed = _allowed(store, db, since)
        if not allowed:
            return []
        # Keep optional reference matching and catalog I/O outside the writer
        # transaction. Never publish stale evidence after an edit or deletion.
        revision = db.execute("PRAGMA data_version").fetchone()[0]
        scan_catalog = "gray_model_observed" in allowed
        markers = monitor_catalog.snapshot() if scan_catalog else None
        catalog = (
            monitor_catalog.active_since(store, db, since, markers)
            if scan_catalog
            else {}
        )
        observations = prepare_alerts(store, db, since, current, allowed, catalog)
        db.execute("BEGIN IMMEDIATE")
        allowed = _allowed(store, db, since)
        if not allowed:
            return []
        # On upgrade, older observations may inform a new turn, but may never
        # generate a backlog of desktop notifications of their own.
        if "fingerprint_trend" in allowed and not trend_since(db):
            prime_trend(db, current.isoformat())
        if "reported_fingerprint_trend" in allowed and not reported_trend_since(db):
            prime_reported_trend(db, current.isoformat())
        if BACKEND_CHANGE in allowed and not trend_since(db, BACKEND_CURSOR):
            prime_trend(db, current.isoformat(), BACKEND_CURSOR)
        created = _events(store, db, since, current, allowed)
        if revision == db.execute("PRAGMA data_version").fetchone()[0]:
            if scan_catalog and "gray_model_observed" in allowed:
                observations.extend(
                    monitor_catalog.changes(store, db, since, current, markers)
                )
            for kind, key, at, source, detail, refs in observations:
                if kind in allowed:
                    # A stronger alert for the same final reply already conveys
                    # the concern, even when it was recorded on an earlier pass.
                    if (
                        kind == "reported_fingerprint_trend"
                        and db.execute(
                            """SELECT 1 FROM monitor_alert_receipts c
                           JOIN monitor_alerts a ON a.id=c.id
                           WHERE c.anchor=? AND a.epoch=? AND a.kind IN (
                               'reported_reroute','reported_switch','reported_mismatch',
                               'response_mismatch','suspected_routing_change',
                               'suspected_fingerprint_mismatch'
                           ) LIMIT 1""",
                            (refs[-1], since.isoformat()),
                        ).fetchone()
                    ):
                        continue
                    item = _save(
                        store,
                        db,
                        kind,
                        key,
                        at,
                        source,
                        detail,
                        refs,
                        refs[-1] if refs else None,
                        since,
                    )
                    if item:
                        created.append(item)
        if "difference_observed" not in allowed:
            return created
        # Derive missed closed weeks from actual natural observations, including
        # those preceding a restart. Do not iterate every calendar week since setup.
        dates = [
            r[0]
            for r in db.execute(
                f"""SELECT DISTINCT substr(r.updated_at,1,10)
                FROM replies r WHERE {TRUSTED} AND r.updated_at>=? AND r.updated_at<=?""",
                (since.isoformat(), current.isoformat()),
            )
        ]
    weeks = set()
    for day in dates:
        finish = datetime.fromisoformat(day).replace(tzinfo=UTC)
        end = finish + timedelta(days=7 - finish.weekday())
        if end <= current:
            weeks.add(end)
    for end in sorted(weeks):
        # Compute in a deferred read snapshot, upgrade only to publish. Retry
        # once if concurrent intake invalidates that snapshot before publication.
        for attempt in range(2):
            try:
                with store.db() as db:
                    db.execute("BEGIN")
                    if "difference_observed" not in _allowed(store, db, since):
                        break
                    item = _week(store, db, end, since)
                if item:
                    created.append(item)
                break
            except sqlite3.OperationalError as exc:
                if (
                    getattr(exc, "sqlite_errorcode", 0) & 255 != sqlite3.SQLITE_BUSY
                    or attempt
                ):
                    raise
    return sorted(created, key=lambda a: (a["time"], a["id"]), reverse=True)


def pending_notifications(store, since, limit=20):
    """Atomically lease due deliveries for two minutes; expired leases can be retried."""
    moment = _instant(since)
    if moment is None:
        return []
    since = moment.isoformat()
    current = _utc(now())
    expiry = (current + timedelta(minutes=2)).isoformat()
    with store.db(True) as db:
        if not desktop_reminders_on(store.settings(db)):
            return []
        allowed = _allowed(store, db, since)
        if not allowed:
            return []
        rows = db.execute(
            f"""SELECT {INFO} FROM monitor_alerts WHERE epoch=? AND kind IN ({",".join("?" for _ in allowed)})
                AND delivery_status IN ('pending','leased','retry') AND next_delivery<=?
                ORDER BY time,id LIMIT ?""",
            (since, *allowed, current.isoformat(), min(100, max(0, int(limit)))),
        ).fetchall()
        items = []
        for row in rows:
            token = secrets.token_hex(16)
            db.execute(
                """UPDATE monitor_alerts SET delivery_status='leased',delivery_token=?,
                       attempts=attempts+1,next_delivery=? WHERE id=?""",
                (token, expiry, row["id"]),
            )
            items.append(
                _view(row) | {"delivery_token": token, "delivery_status": "leased"}
            )
        return items


def mark_delivery(store, id, delivered, detail=None, *, token=None):
    """Acknowledge an active lease, or schedule bounded exponential retry."""
    if type(delivered) is not bool:
        raise ValueError("delivery outcome must be boolean")
    current = _utc(now())
    with store.db(True) as db:
        row = db.execute(
            "SELECT kind,epoch,attempts,delivery_token FROM monitor_alerts WHERE id=? AND delivery_status='leased' AND next_delivery>?",
            (id, current.isoformat()),
        ).fetchone()
        if (
            row is None
            or row["kind"] not in _allowed(store, db, row["epoch"])
            or (token is not None and row["delivery_token"] != token)
        ):
            return False
        wait = min(3600, 30 * 2 ** min(7, row["attempts"] - 1))
        status = "delivered" if delivered else "retry"
        category = (
            None
            if delivered
            else detail
            if detail in ("unavailable", "timeout", "disabled")
            else "delivery_failed"
        )
        db.execute(
            """UPDATE monitor_alerts SET delivery_status=?,delivery_token=NULL,
                   delivery_detail=?,next_delivery=? WHERE id=?""",
            (status, category, (current + timedelta(seconds=wait)).isoformat(), id),
        )
        return True
