"""Tie an opt-in, disposable text screen to one automatic numeric check."""

import json
from datetime import datetime, timedelta

from . import monitor_alerts as alerts
from . import monitor_signals as signals
from . import probe_queue as q
from . import probe_screen as screen
from .model_inventory import _catalog
from .storage import now

WINDOW = timedelta(minutes=30)
MISMATCH = "digital_retest_mismatch"
UNAVAILABLE = (
    ArithmeticError,
    AttributeError,
    ImportError,
    IndexError,
    KeyError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
)


def independent(model):
    from . import dubias, station_verdict

    bank = dubias.info()
    return (
        bank["revision"] == station_verdict._SEQUENCE_REVISION
        and model in screen.reference()[0]
        and model in bank["models"]
        and station_verdict._group(model) == set()
    )


def _boundary(db):
    mode = q.setting(db, q.MODE)
    flags = q.Store.settings(db)
    if not (
        all(mode.get(k) is True for k in ("enabled", "auto", "digital", "screening"))
        and flags["drift_enabled"]
        and flags["inference_enabled"]
    ):
        return None, 0
    starts = [
        alerts._instant(x)
        for x in (
            mode.get("screen_since"),
            mode.get("since"),
            q.setting(db, "monitor_since"),
        )
    ]
    if not all(starts):
        return None, 0
    since = max(starts)
    # Screening can be authorized later than automatic probes, even on
    # the same clock tick. Apply the stricter boundary to every reference.
    floor = max(
        mode.get("screen_floor", 0) if starts[0] == since else 0,
        mode.get("auto_floor", 0) if starts[1] == since else 0,
    )
    return since, floor


def _eligible(db, row, model, since, until, floor):
    # Require an actual requested identifier. Configuration alone cannot
    # authorize probing a different target. A matching receipt is allowed.
    return (
        signals._valid_turn(row, since, until)
        and q.after_grant(
            db, alerts._instant(row["updated_at"]), row["id"], since, floor
        )
        and signals._request(row["request"], row["requests"]) == model
        and (
            not row["assisted"]
            or (
                row["receipt_audited"] == 1
                and row["requests"] == [model]
                and row["request"] == model
                and row["response"] == model
            )
        )
        and all(
            not row[k] or row[k] == model
            for k in (
                "configured",
                "reported",
                "header",
                "response",
                "slug",
                "resolved",
            )
        )
        and not any(
            row[k]
            for k in (
                "mixed",
                "branched",
                "error",
                "reports",
                "conflicts",
                "routing_conflict",
                "fingerprint_conflict",
                "reroute",
            )
        )
    )


def _recent(stamp, current):
    end = alerts._instant(stamp)
    return bool(
        end
        and current - WINDOW <= end <= current
        and end.astimezone().date().isoformat() == q.today()
    )


def _frames(db, catalog, row, model, since, current, floor):
    # Select the immediate predecessors BEFORE filtering. No stepping over a
    # break, a branch, a repeated turn, a concurrent task or a context change.
    rows = signals._rows(
        db,
        """r.conversation_id=? AND (r.observed_at,r.rowid)<=
        (SELECT observed_at,rowid FROM replies WHERE id=?)
        ORDER BY r.observed_at DESC,r.rowid DESC LIMIT 3""",
        (row["conversation_id"], row["id"]),
    )
    seen, refs, frames = set(), {}, []
    boundary = cutoff = first = None
    for r in rows:
        if not _eligible(db, r, model, since, current, floor):
            break
        end = alerts._instant(r["updated_at"])
        if cutoff and not first - WINDOW <= end < cutoff:
            break
        group = r["family"]
        if r["turn"] in seen:
            return {}, []
        if group and group != row["conversation_id"] and group in seen:
            break
        ev, tools, context, mixed = json.loads(
            db.execute(
                """SELECT json_extract(record,'$.features.catalog_evidence',
              '$.metadata.tool_environment','$.metadata.rollout_tool_context',
              '$.metadata.rollout_tool_context_mixed') FROM replies WHERE id=?""",
                (r["id"],),
            ).fetchone()[0]
        )
        settings = r["configured"], r["request"], tools, context, bool(r["assisted"])
        if mixed or (boundary and settings != boundary):
            break
        values = screen.logits(catalog, ev, r["tokens"])
        if not values or values in frames:
            break
        seen.update((r["turn"], group))
        boundary = settings
        cutoff = alerts._instant(r["started"])
        first = first or cutoff
        frames.append(values)
        refs[r["id"]] = r["updated_at"]
    return refs, frames[::-1]


def _duplicate_turn(db, refs, since):
    """A second live final for any supporting turn invalidates this screen.

    A copy can be outside the three chronological frames, share a timestamp,
    or arrive after queuing. Check only candidate jobs, within their own
    conversation and screening period. Imported records cannot veto a probe.
    """
    slots = ",".join("?" for _ in refs)
    hit = db.execute(
        f"""SELECT 1 FROM replies source
        JOIN replies r ON r.conversation_id=source.conversation_id
        WHERE source.id IN ({slots}) AND r.id<>source.id
        AND r.observed_at>=? AND {alerts.TRUSTED}
        AND {alerts.CANON}=json_extract(source.record,'$.training_message')
        LIMIT 1""",
        (*refs, since.isoformat()),
    ).fetchone()
    return hit is not None


def consider(store, db, row, model, epoch, *, shared=None):
    """Only live, eligible, post-consent final replies can start a group."""
    since, floor = _boundary(db)
    current = alerts._instant(now())
    if not since or not _recent(row["updated_at"], current):
        return
    try:
        catalog = _catalog(store.root)
        refs, frames = _frames(db, catalog, row, model, since, current, floor)
        rid = row["id"]
        if rid not in refs or model not in catalog["labels"]:
            return
        reason = screen.signal(catalog["labels"], model, frames)
        if not reason:
            return "checked"
        if _duplicate_turn(db, refs, since):
            return
        if not independent(model):
            return "unsupported"
    except UNAVAILABLE:
        # Optional resources must never block normal monitoring.
        return
    # Free local screening may continue after the last slot. Never hold
    # today's signal for tomorrow, or retry after a different job finishes.
    if not q.options(db)["remaining"]:
        return "limit"
    if shared is not None:
        shared.update(
            screen_method=reason, screen_version=screen.VERSION, _screen_refs=refs
        )
        q.save(db, shared)
        return "queued"
    pending = db.execute(
        """SELECT json_extract(state,'$.status'),json_extract(state,'$.created_at')
            FROM cursors WHERE id GLOB 'probe:job:*'
            AND json_extract(state,'$.reason')=? AND
            json_extract(state,'$.status') IN ('queued','scheduled','running') LIMIT 1""",
        (q.SCREEN,),
    ).fetchone()
    if pending:
        if pending[0] != "queued" or _recent(pending[1], current):
            return "busy"
        q.cancel_screen(db, queued_only=True)
    uid = store.key("probe-v1", epoch, model, rid, q.SCREEN)
    job = q.create_job(db, uid, model, q.SCREEN, rid, at=row["updated_at"])
    if job["status"] == "queued":
        job.update(
            screen_method=reason,
            screen_version=screen.VERSION,
            _screen_refs=refs,
            maximum=3,
        )
        q.save(db, job)
        return "queued"


def activity(db):
    """Read only today's per-turn outcomes. No texts, scores or identifiers."""
    return dict(
        db.execute(
            """SELECT json_extract(state,'$.screen'), count(*) FROM cursors
        WHERE id GLOB 'bg:probe-turn:*' AND json_extract(state,'$.screen_day')=?
        AND json_extract(state,'$.screen') IN ('checked','unsupported','limit','busy','queued')
        GROUP BY 1""",
            (q.today(),),
        ).fetchall()
    )


def still_valid(db, job):
    """Recheck settings and evidence before reservation, each call and alert."""
    since, floor = _boundary(db)
    current = alerts._instant(now())
    refs = job.get("_screen_refs") or {}
    if (
        not since
        or not 1 <= len(refs) <= 3
        or job.get("screen_version") != screen.VERSION
        or not _recent(job.get("created_at"), current)
        or refs.get(job.get("reply_id")) != job.get("created_at")
    ):
        return False
    try:
        if not independent(job["model"]) or _duplicate_turn(db, refs, since):
            return False
        rows = list(
            signals._rows(
                db, "r.id IN (" + ",".join("?" for _ in refs) + ")", tuple(refs)
            )
        )
        return len(rows) == len(refs) and all(
            refs[r["id"]] == r["updated_at"]
            and _eligible(db, r, job["model"], since, current, floor)
            for r in rows
        )
    except UNAVAILABLE:
        return False


def verdict(job):
    """Independent packet only. The screen's favorite cannot break a tie."""
    from .same_history import _numeric_lead

    data = job.get("digital") or {}
    if (
        job.get("status") != "complete"
        or job.get("error")
        or job.get("_screen_digital_calls", job.get("calls")) != 3
        or data.get("valid") != 3
        or data.get("status") != "ok"
        or data.get("repeated_sequence")
        or data.get("stable_lead") is not True
    ):
        return None
    lead = _numeric_lead(job)
    if lead and independent(job["model"]) and independent(lead):
        return lead


def finish(store, db, job):
    """A shared backend test retains its ordinary history and conflict checks."""
    shared = job["reason"] == "new_fingerprint"
    if shared and not (
        job.get("automatic")
        and job.get("run_digital")
        and job.get("_screen_digital_calls") == 3
        and still_valid(db, job)
    ):
        return
    protocol = job.get("_digital_cli")
    job["screen_result"] = "inconclusive"
    try:
        lead = verdict(job)
    except UNAVAILABLE:
        lead = None
    # A screen never changes a future reply's order or its manual history.
    if not shared:
        job.pop("_digital_cli", None)
        job.pop("daily_check", None)
    if not (
        protocol
        and lead
        and job.get("automatic")
        and q.job_allowed(db, job, automatic=True)
    ):
        return
    if lead == job["model"]:
        job["screen_result"] = "matched"
        return
    epoch = q.setting(db, "monitor_since")
    if MISMATCH in alerts._allowed(store, db, epoch):
        job["screen_result"] = "mismatch"
        alerts._save(
            store,
            db,
            MISMATCH,
            job["id"],
            job["finished_at"],
            "numeric_probe",
            {"requested": job["model"], "current_lead": lead},
            list(job["_screen_refs"]),
            job["reply_id"],
            datetime.fromisoformat(epoch),
        )
