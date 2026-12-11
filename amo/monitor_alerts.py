"""Persist monitor evidence and a leased local notification outbox."""

import json
import math
import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from .schema import safe_name
from .storage import dump, now

TITLES = {
    "difference_observed": "同配置跨周行为出现差异",
    "suspected_routing_change": "持续文本特征提示路由变化",
    "reported_reroute": "客户端报告重路由",
    "reported_switch": "客户端报告模型标识切换",
}
TRUSTED = """r.client='codex' AND r.source='live' AND r.phase='final'
 AND json_type(r.record,'$.metadata.background_main')='true'
 AND json_type(r.record,'$.metadata.rollout_audited')='true'"""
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
                "rollouts_enabled",
            )
        )
        or flags["save_raw"]
        or flags["store_vectors"]
    ):
        return ()
    row = db.execute("SELECT value FROM settings WHERE name='monitor_since'").fetchone()
    if not row or _instant(json.loads(row[0])) != _utc(since):
        return ()
    kinds = ["reported_reroute", "reported_switch"]
    if flags["drift_enabled"]:
        kinds.append("difference_observed")
        if flags["inference_enabled"]:
            kinds.append("suspected_routing_change")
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
    uid = store.key("monitor-alert-v1", kind, key)
    inserted = db.execute(
        "INSERT OR IGNORE INTO monitor_alert_receipts VALUES (?,?)", (uid, anchor)
    ).rowcount
    if not inserted:
        return None
    db.execute(
        "INSERT INTO monitor_alerts(id,kind,time,source,title,evidence,profile,epoch) VALUES (?,?,?,?,?,?,?,?)",
        (
            uid,
            kind,
            time,
            source,
            TITLES[kind],
            dump(evidence),
            profile,
            epoch.isoformat(),
        ),
    )
    db.executemany(
        "INSERT INTO monitor_alert_dependencies VALUES (?,?)",
        [(uid, rid) for rid in set(refs)],
    )
    return _view(
        db.execute(f"SELECT {INFO} FROM monitor_alerts WHERE id=?", (uid,)).fetchone()
    )


def _prior(db, row, begin, model):
    # Reconstruct the immediate earlier reported turn on the same live stream.
    # Ambiguous ties, missing completion and overlapping intervals break the comparison.
    rows = db.execute(
        f"""SELECT id,observed_at,updated_at,reported,({TRUSTED}) AS trusted
                FROM replies r WHERE conversation_id=? AND source='live' AND client='codex'
                AND reported IS NOT NULL AND observed_at<? ORDER BY observed_at DESC LIMIT 2""",
        (row["conversation_id"], row["observed_at"]),
    ).fetchall()
    if not rows or (len(rows) > 1 and rows[0]["observed_at"] == rows[1]["observed_at"]):
        return None
    r = rows[0]
    finished = _instant(r["updated_at"])
    if r["trusted"] and r["reported"] == model and finished and finished < begin:
        return r["id"]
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
    rows = db.execute(
        f"""SELECT r.id,r.profile,r.conversation_id,r.observed_at,r.updated_at,r.reported,
               {START} AS started,{CANON} AS turn,
               json_extract(r.record,'$.metadata.configured_model','$.metadata.reasoning_effort',
                  '$.metadata.client_version','$.metadata.reroute_count',
                  '$.metadata.requested_model_slug','$.metadata.resolved_model_slug') AS fields
        FROM replies r WHERE {TRUSTED} AND r.updated_at>=? AND r.updated_at<=? AND (
             coalesce(json_extract(r.record,'$.metadata.reroute_count'),0)>0 OR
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
        for kind, data in db.execute(
            "SELECT kind,evidence FROM changes WHERE reply_id=? AND kind IN ('reported_switch','drift') ORDER BY (kind='reported_switch') DESC,id",
            (row["id"],),
        ):
            evidence = json.loads(data)
            if kind == "reported_switch" and not any(
                c[0] == "reported_reroute" for c in cases
            ):
                before, after = map(_label, (evidence.get("from"), evidence.get("to")))
                if before and after and before != after and after == reported:
                    prior = _prior(db, row, begin, before)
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
    with store.db(True) as db:
        allowed = _allowed(store, db, since)
        if not allowed:
            return []
        created = _events(store, db, since, current, allowed)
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
        allowed = _allowed(store, db, since)
        if not allowed:
            return []
        rows = db.execute(
            f"""SELECT {INFO} FROM monitor_alerts WHERE epoch=? AND kind IN ({",".join("?" for _ in allowed)})
                AND delivery_status!='delivered' AND next_delivery<=?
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
