"""Only verified Codex monitor events can enqueue an automatic subscription probe."""

import json
import re
from datetime import datetime

from .monitor_alerts import CANON, START, TRUSTED
from .monitor_policy import pause_reason
from .monitor_signals import _model, _request
from .storage import Store, dump, now

PREFIX = "probe:job:"
WATCH = "bg:probe-watch-v1"
MODE = "probe-consent-v1"
USAGE = "probe-usage-v1"
READY = ("queued", "scheduled")
BUSY = ("running", "scheduled")
CAP = 15
GRAY = "gray_lab"
STATION = "health_station"
SCREEN = "text_screen"
TRIGGERS = ("new_fingerprint", "fingerprint_mismatch", "repeated_mismatch", SCREEN)


def setting(db, name):
    row = db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else {}


def set_value(db, name, value):
    db.execute(
        "INSERT OR REPLACE INTO settings(name,value) VALUES(?,?)", (name, dump(value))
    )


def get(db, key):
    row = db.execute("SELECT state FROM cursors WHERE id=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def put(db, key, value):
    db.execute(
        "INSERT OR REPLACE INTO cursors(id,state) VALUES (?,?)", (key, dump(value))
    )


def model_id(value):
    return (
        value
        if _model(value) and re.fullmatch(r"gpt-[0-9][a-zA-Z0-9_.-]{0,49}", value)
        else None
    )


def today():
    return datetime.now().date().isoformat()


def policy(db):
    p = Store.settings(db)
    return bool(p["monitor_enabled"] and p["receipts_enabled"] and not pause_reason(p))


def job_allowed(db, job, *, automatic):
    if job["reason"] == SCREEN:
        from .screen_jobs import still_valid

        return automatic and policy(db) and still_valid(db, job)
    # Station and closed-book runs use only synthetic prompts. They require
    # their own explicit request, never an active chat collector.
    return (not automatic and job["reason"] in (STATION, GRAY)) or policy(db)


def confirm_mode(db):
    """Never fall back to a text warning when digital tests are paused."""
    return setting(db, MODE).get("screening") is True


def options(db):
    flags = setting(db, MODE)
    used = setting(db, USAGE)
    n = used.get("used", 0) if used.get("date") == today() else 0
    if n and not used.get("automatic_only"):
        # The old counter included manual reservations. Subtract only known
        # manual jobs. A deleted receipt must never restore automatic credit.
        manual = db.execute(
            """SELECT count(*) FROM cursors WHERE id GLOB 'probe:job:*'
            AND json_extract(state,'$.automatic')=0 AND json_extract(state,'$.day')=?""",
            (used["date"],),
        ).fetchone()[0]
        n = max(0, n - manual)
    limit = flags.get("limit", 1)
    enabled = flags.get("enabled") is True
    return {
        "enabled": enabled,
        "auto": enabled and flags.get("auto") is True,
        "digital": flags.get("digital", True) is True,
        "tokenizer": flags.get("tokenizer", True) is True,
        "screening": flags.get("screening") is True,
        "traceone": enabled and flags.get("traceone") is True,
        "channel": "codex_cli",
        "limit": limit,
        "used": n,
        "remaining": max(0, limit - n),
    }


def busy(db):
    return bool(
        db.execute("""SELECT 1 FROM cursors WHERE id GLOB 'probe:job:*'
        AND json_extract(state,'$.status') IN ('scheduled','running') LIMIT 1""").fetchone()
    )


def jobs(db, *, include_station=True):
    data = db.execute(
        """SELECT state FROM cursors WHERE id GLOB 'probe:job:*'
        AND (? OR json_extract(state,'$.reason') != ?)
        ORDER BY json_extract(state,'$.status') IN ('scheduled','running') DESC,
        json_extract(state,'$.created_at') DESC, rowid DESC LIMIT 100""",
        (include_station, STATION),
    )
    return [json.loads(row[0]) for row in data]


def backend_history(db):
    """Reconstruct transitions from retained receipts, independent of the paid queue."""
    from .reply_transport import system_fingerprint

    since = setting(db, "monitor_since")
    if not since or not policy(db):
        return None
    # A missing field is a gap, never a change to an empty fingerprint. Read
    # scalar metadata only, not draft text, the feature vector or the raw reply.
    rows = db.execute(
        f"""SELECT r.id, r.updated_at,
        json_extract(r.record,'$.metadata.requested_model_slug','$.requested_models',
            '$.response_model','$.response_header_model','$.system_fingerprint',
            '$.fingerprint_conflict','$.routing_conflict','$.metadata.mixed_configuration',
            '$.metadata.error_code','$.conflicts','$.reported_models') AS fields
        FROM replies r WHERE {TRUSTED} AND r.updated_at>=? AND r.review!='quarantined'
        AND (json_type(r.record,'$.response_model')='text'
          OR json_type(r.record,'$.response_header_model')='text'
          OR json_type(r.record,'$.system_fingerprint')='text'
          OR json_type(r.record,'$.fingerprint_conflict')='true')
        ORDER BY r.updated_at DESC, r.rowid DESC LIMIT 500""",
        (since,),
    ).fetchall()
    previous = {}
    known = set()
    events = []
    count = conflicts = unassigned = 0
    for row in reversed(rows):
        (
            req,
            requests,
            body,
            header,
            value,
            fp_conflict,
            routing,
            mixed,
            error,
            other,
            reports,
        ) = json.loads(row["fields"])
        if (
            fp_conflict
            or routing
            or other
            or reports
            or (body and header and body != header)
        ):
            conflicts += 1
            continue
        fp = system_fingerprint(value)
        if not fp:
            continue
        count += 1
        # Never assume the user's configured model or a text prediction was
        # the requested ID. Keep different actual targets separated as well.
        request = _request(req, requests)
        model = _model(body or header)
        if not request or not model or mixed or error:
            unassigned += 1
            continue
        stream = (request, model)
        before = previous.get(stream)
        if before == fp:
            continue
        kind = (
            "first" if not before else "return" if (stream, fp) in known else "change"
        )
        events.append(
            {
                "reply_id": row["id"],
                "at": row["updated_at"],
                "request": request,
                "model": model,
                "before": before,
                "after": fp,
                "kind": kind,
            }
        )
        previous[stream] = fp
        known.add((stream, fp))
    return {
        "receipts": len(rows),
        "with_id": count,
        "conflicts": conflicts,
        "unassigned": unassigned,
        "changes": len(events) - len(previous),
        "events": events[-20:][::-1],
    }


def gray_state(db, job_id=None):
    """Use the last audited main-turn configuration, never a behavioral guess."""
    row = db.execute(f"""SELECT json_extract(r.record,'$.metadata.configured_model')
        FROM replies r WHERE {TRUSTED} AND r.review!='quarantined'
        AND coalesce(json_extract(r.record,'$.metadata.mixed_configuration'),0)=0
        ORDER BY r.updated_at DESC, r.rowid DESC LIMIT 1""").fetchone()
    if job_id is not None:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("bad job")
        job = get(db, PREFIX + job_id)
        if job.get("reason") != GRAY:
            raise ValueError("unknown job")
    else:
        recent = db.execute(
            """SELECT state FROM cursors WHERE id GLOB 'probe:job:*'
                 AND json_extract(state,'$.reason')=? ORDER BY json_extract(state,'$.created_at') DESC LIMIT 1""",
            (GRAY,),
        ).fetchone()
        job = json.loads(recent[0]) if recent else None
    return model_id(row[0]) if row else None, job


def save(db, job):
    put(db, PREFIX + job["id"], job)


def create_job(db, uid, model, reason, reply=None, fingerprint=None, *, at=None):
    date = at or now()
    job = {
        "id": uid,
        "model": model,
        "reason": reason,
        "created_at": date,
        "status": "queued",
        "calls": 0,
        "digital": None,
        "tokenizer": None,
        "error": None,
        "fingerprint": fingerprint,
        "reply_id": reply,
        "input_tokens": 0,
        "output_tokens": 0,
    }
    if reason in TRIGGERS:
        # A queued anomaly can predate consent even on the same clock tick.
        # Use the policy in effect at insertion as well as the event time.
        mode = setting(db, MODE)
        job["_auto_epoch"] = mode.get("auto_epoch", 0)
        job["_trace_epoch"] = mode.get("trace_epoch", 0)
    db.execute(
        "INSERT OR IGNORE INTO cursors(id,state) VALUES (?,?)",
        (PREFIX + uid, dump(job)),
    )
    return get(db, PREFIX + uid)


def _last_reply(db):
    return db.execute("SELECT coalesce(max(rowid),0) FROM replies").fetchone()[0]


def _trim_grant_floors(db, floor):
    # SQLite can reuse the highest rowid immediately after deletion. Never
    # move a grant past surviving replies or authorize a pre-grant anomaly.
    mode = setting(db, MODE)
    keys = ("auto_floor", "trace_floor", "screen_floor")
    if any(mode.get(key, 0) > floor for key in keys):
        for key in keys:
            mode[key] = min(mode.get(key, 0), floor)
        set_value(db, MODE, mode)


def forget_reply(db, rid):
    # The caller deletes the reply in this same transaction.
    floor = db.execute(
        "SELECT coalesce(max(rowid),0) FROM replies WHERE id<>?", (rid,)
    ).fetchone()[0]
    _trim_grant_floors(db, floor)
    db.execute("DELETE FROM cursors WHERE id=?", ("bg:probe-turn:" + rid,))
    db.execute(
        """DELETE FROM cursors WHERE id GLOB 'probe:job:*'
        AND (json_extract(state,'$.reply_id')=? OR
        EXISTS (SELECT 1 FROM json_each(state,'$._screen_refs') WHERE key=?))""",
        (rid, rid),
    )


def cancel_pending(
    db, *, automatic_only=False, keep_station=False, keep_standalone=False
):
    db.execute(
        """UPDATE cursors SET state=json_set(state,'$.status','cancelled','$.error','policy')
        WHERE id GLOB 'probe:job:*'
        AND json_extract(state,'$.status') IN ('queued','scheduled','running')
        AND (?=0 OR json_extract(state,'$.reason')!=?)
        AND (?=0 OR json_extract(state,'$.reason') NOT IN (?,?))
        AND (?=0 OR json_extract(state,'$.automatic')=1 OR json_extract(state,'$.status')='queued')""",
        (
            int(keep_station),
            STATION,
            int(keep_standalone),
            STATION,
            GRAY,
            int(automatic_only),
        ),
    )


def cancel_screen(db, *, queued_only=False):
    db.execute(
        """UPDATE cursors SET state=json_set(state,'$.status','cancelled','$.error','policy')
        WHERE id GLOB 'probe:job:*' AND json_extract(state,'$.reason')=?
        AND (json_extract(state,'$.status')='queued' OR
             (?=0 AND json_extract(state,'$.status') IN ('scheduled','running')))""",
        (SCREEN, int(queued_only)),
    )


def reset_screen(db):
    mode = setting(db, MODE)
    if mode.get("screening"):
        cancel_screen(db)
        set_value(
            db, MODE, mode | {"screen_since": now(), "screen_floor": _last_reply(db)}
        )


def configure(
    db,
    *,
    enabled,
    auto,
    limit,
    traceone=False,
    digital=True,
    tokenizer=True,
    screening=None,
):
    if (
        type(enabled) is not bool
        or type(auto) is not bool
        or type(traceone) is not bool
        or type(digital) is not bool
        or type(tokenizer) is not bool
        or (screening is not None and type(screening) is not bool)
        or (auto and not any((digital, tokenizer, traceone)))
        or type(limit) is not int
        or not 1 <= limit <= 3
        or (auto or traceone)
        and not enabled
    ):
        raise ValueError("bad probe settings")
    previous = options(db)
    if screening is None:
        screening = previous["screening"]
    if not enabled and previous["enabled"]:
        cancel_pending(db, keep_station=True)
    elif not auto and previous["auto"]:
        cancel_pending(db, automatic_only=True)
    old = setting(db, MODE)
    expanded = (digital and not previous["digital"]) or (
        tokenizer and not previous["tokenizer"]
    )
    keep = previous["auto"] and auto and not expanded
    since = old.get("since") if keep else now()
    consent = old.get("trace_since") if previous["traceone"] and traceone else now()
    grant_trace = traceone and not previous["traceone"]
    grant_auto = auto and not keep
    # Use the same insertion order as prime() only for equal timestamps.
    grant_screen = screening and (
        not previous["screening"]
        or previous["auto"] != auto
        or previous["digital"] != digital
    )
    floor = _last_reply(db) if grant_auto or grant_trace or grant_screen else 0
    boundary = old.get("screen_since")
    if previous["screening"] != screening:
        from .monitor_alerts import TEXT_WARNINGS
        from .monitor_signals import prime_reported_trend, prime_trend

        boundary = now()
        prime_trend(db, boundary)
        prime_reported_trend(db, boundary)
        # Preserve history while retiring old undelivered text notifications.
        kinds = ",".join("?" for _ in TEXT_WARNINGS)
        db.execute(
            f"""UPDATE monitor_alerts SET delivery_status='muted',delivery_token=NULL
             WHERE kind IN ({kinds}) AND delivery_status IN ('pending','leased','retry')""",
            TEXT_WARNINGS,
        )
        cancel_screen(db)
        if screening:
            # A legacy text-only lead must not consume the full multi-probe
            # allowance after switching to confirmation. Keep manual work.
            db.execute("""UPDATE cursors SET state=json_set(state,
                '$.status','cancelled','$.error','policy')
                WHERE id GLOB 'probe:job:*'
                AND json_extract(state,'$.reason')='fingerprint_mismatch'
                AND json_extract(state,'$.status')='queued'""")
    elif grant_screen:
        boundary = now()
        cancel_screen(db)
    set_value(
        db,
        MODE,
        {
            "enabled": enabled,
            "auto": auto,
            "limit": limit,
            "since": since,
            "auto_floor": floor if grant_auto else old.get("auto_floor", 0),
            "trace_floor": floor if grant_trace else old.get("trace_floor", 0),
            "auto_epoch": old.get("auto_epoch", 0) + int(grant_auto),
            "trace_epoch": old.get("trace_epoch", 0) + int(grant_trace),
            "digital": digital,
            "tokenizer": tokenizer,
            "traceone": traceone,
            "trace_since": consent,
            "screening": screening,
            "screen_since": boundary,
            "screen_floor": floor if grant_screen else old.get("screen_floor", 0),
        },
    )


def after_grant(db, when, rid, since, floor):
    # Discovery can lag a grant. Job insertion alone cannot settle ties.
    if when != since or not floor or not rid:
        return when >= since
    return (
        db.execute(
            "SELECT 1 FROM replies WHERE id=? AND rowid>?", (rid, floor)
        ).fetchone()
        is not None
    )


def reserve(db, job, *, automatic, traceone=False, trace_models=()):
    conf = options(db)
    station = job["reason"] == STATION
    screen = job["reason"] == SCREEN
    if (
        not job_allowed(db, job, automatic=automatic)
        or (not conf["enabled"] and not station)
        or not model_id(job["model"])
    ):
        return False
    mode = setting(db, MODE)
    if automatic and (
        job["reason"] not in TRIGGERS
        or not conf["auto"]
        or not conf["remaining"]
        or not after_grant(
            db,
            job["created_at"],
            job.get("reply_id"),
            mode["since"],
            mode.get("auto_floor"),
        )
        or job.get("_auto_epoch", 0) != mode.get("auto_epoch", 0)
    ):
        return False
    if job["status"] != "queued" or get(db, PREFIX + job["id"]) != job or busy(db):
        return False
    # Never expand an already reserved job or retroactively send a new
    # challenge for an anomaly that predates consent.
    if (
        (automatic or traceone)
        and conf["traceone"]
        and job["reason"] not in (GRAY, STATION, SCREEN)
    ):
        since = mode.get("trace_since")
        if since and (
            not automatic
            or (
                after_grant(
                    db,
                    job["created_at"],
                    job.get("reply_id"),
                    since,
                    mode.get("trace_floor"),
                )
                and job.get("_trace_epoch", 0) == mode.get("trace_epoch", 0)
            )
        ):
            job["trace_consent"] = since
            # Manual requests may explicitly authorize a previously queued job.
            job["_trace_epoch"] = mode.get("trace_epoch", 0)
    if traceone and not job.get("trace_consent"):
        return False
    if automatic:
        if not (
            conf["digital"]
            or conf["tokenizer"]
            or (job.get("trace_consent") and job["model"] in trace_models)
        ):
            return False
        job.update(
            day=today(),
            run_digital=conf["digital"],
            run_tokenizer=conf["tokenizer"] and not screen,
        )
        set_value(
            db,
            USAGE,
            {"date": job["day"], "used": conf["used"] + 1, "automatic_only": True},
        )
        if not screen and conf["remaining"] == 1:
            cancel_screen(db, queued_only=True)
    if screen:
        job["maximum"] = 3
    elif not station:
        job["maximum"] = 1 if job["reason"] == GRAY else CAP
    job.update(status="scheduled", automatic=automatic)
    save(db, job)
    return True


def _streak(db, row, model, epoch):
    # Examine consecutive actual turns, including intervening non-matches.
    items = db.execute(
        f"""SELECT r.id,{CANON},r.review,
        (SELECT json_extract(a.evidence,'$.requested','$.from_model') FROM monitor_alerts a
        JOIN monitor_alert_dependencies d ON a.id=d.alert_id
        WHERE d.reply_id=r.id AND a.epoch=? AND a.kind IN
        ('reported_mismatch','reported_reroute','response_mismatch') LIMIT 1)
        FROM replies r WHERE r.conversation_id=? AND r.client='codex' AND r.source='live'
          AND (r.updated_at,r.rowid)<=(?,?) AND r.updated_at>=? ORDER BY r.updated_at DESC, r.rowid DESC LIMIT 3""",
        (epoch, row["conversation_id"], row["updated_at"], row["serial"], epoch),
    ).fetchall()
    return (
        len(items) == 3
        and len({r[1] for r in items if r[1]}) == 3
        and all(
            r[2] != "quarantined" and r[3] and model in json.loads(r[3]) for r in items
        )
    )


def _enqueue(db, store, row, epoch):
    from .reply_transport import system_fingerprint

    (
        configured,
        requested,
        requests,
        fp,
        conflict,
        mixed,
        assisted,
        error,
        conflicts,
        fp_conflict,
        reports,
    ) = json.loads(row["fields"])
    if (
        conflict
        or mixed
        or error
        or conflicts
        or fp_conflict
        or reports
        or row["review"] == "quarantined"
    ):
        return
    model = model_id(
        _request(requested, requests)
        or (configured if not requested and not requests else None)
    )
    if not model:
        return
    rid = row["id"]
    reason = None
    fingerprint = system_fingerprint(fp)
    if fingerprint:
        key = "bg:probe-fp:" + store.key(model, fingerprint)
        if not get(db, key):
            put(db, key, {"updated": now()})
            reason = "new_fingerprint"
    screen = confirm_mode(db)
    # Assisted text still cannot trigger a warning. The new screen accepts
    # only a separately receipted main final, isolated from solo history.
    if assisted and not reason and not screen:
        return
    if (
        not reason
        and not screen
        and db.execute(
            """SELECT 1 FROM monitor_alerts a
        JOIN monitor_alert_receipts d ON d.id=a.id WHERE d.anchor=? AND a.epoch=?
        AND a.kind='suspected_fingerprint_mismatch' AND json_extract(a.evidence,'$.requested')=?""",
            (rid, epoch, model),
        ).fetchone()
    ):
        reason = "fingerprint_mismatch"
    if not reason and not assisted and _streak(db, row, model, epoch):
        reason = "repeated_mismatch"
    if not reason:
        if screen:
            from .screen_jobs import consider

            return consider(store, db, row, model, epoch)
        return
    if reason != "new_fingerprint":
        key = "bg:probe-streak:" + store.key(row["conversation_id"], model, reason)
        if get(db, key).get("date") == today():
            return
        put(db, key, {"updated": now(), "date": today()})
    uid = store.key("probe-v1", epoch, model, rid, reason)
    job = create_job(db, uid, model, reason, rid, fingerprint, at=row["updated_at"])
    if reason == "new_fingerprint" and screen and job["status"] == "queued":
        # A backend change already owns this turn. Reuse its authorized
        # digital answers if the independent text screen also fires.
        from .screen_jobs import consider

        return consider(store, db, row, model, epoch, shared=job)


def prime(db):
    """A new install/epoch must never charge for replayed historical observations."""
    epoch = setting(db, "monitor_since")
    if epoch and policy(db) and get(db, WATCH).get("epoch") != epoch:
        stamp = now()
        # Clock ticks may be shared by the last disabled reply, resume and
        # the next new reply. Break ties using the committed insertion order.
        floor = _last_reply(db)
        _trim_grant_floors(db, floor)
        put(
            db,
            WATCH,
            {"epoch": epoch, "since": stamp, "floor": floor, "updated": stamp},
        )


def discover(store, since):
    """Process audited completions after the normal alert pass, even for updated rows."""
    with store.db(True) as db:
        if not policy(db) or setting(db, "monitor_since") != since:
            return
        prime(db)
        cursor = get(db, WATCH)
        stamp = now()
        rows = db.execute(
            f"""SELECT r.id,r.rowid AS serial,r.updated_at,r.conversation_id,r.review,
            json_extract(r.record,'$.metadata.configured_model','$.metadata.requested_model_slug',
            '$.requested_models','$.system_fingerprint','$.routing_conflict','$.metadata.mixed_configuration',
            '$.metadata.assisted','$.metadata.error_code','$.conflicts','$.fingerprint_conflict',
            '$.reported_models') AS fields
            FROM replies r WHERE {TRUSTED} AND {CANON} IS NOT NULL
            AND r.updated_at BETWEEN ? AND ? AND {START} BETWEEN ? AND r.updated_at
            AND (r.updated_at > ? OR r.rowid > ?)
            AND NOT EXISTS (SELECT 1 FROM cursors WHERE id='bg:probe-turn:' || r.id)
            ORDER BY r.updated_at, r.rowid LIMIT 128""",
            (cursor["since"], stamp, since, cursor["since"], cursor.get("floor", 0)),
        ).fetchall()
        for row in rows:
            marker = {"updated": stamp}
            if result := _enqueue(db, store, row, since):
                marker.update(screen=result, screen_day=today())
            put(db, "bg:probe-turn:" + row["id"], marker)
        if rows:
            put(db, WATCH, cursor | {"updated": stamp})
