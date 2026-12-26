"""Bounded local references for fixed and numeric probes by monitor epoch, CLI and model."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import monitor_alerts, same_name
from . import probe_queue as q
from .storage import now

PREFIX = "bg:probe-fixed:"


def protocol(cli):
    # The prompt and rank library are pinned by traceone._asset. Keep a CLI
    # update (which can change system instructions) out of a drift comparison.
    try:
        info = Path(cli).stat()
        return f"{same_name.REVISION}/low/{info.st_size}/{info.st_mtime_ns}"
    except (OSError, TypeError):
        return None


def _current(db, state, version):
    if not version or not state or state.get("protocol") != version:
        return False
    days = q.Store.settings(db)["retention_days"]
    return (
        not days
        or state["updated"] >= (datetime.now(UTC) - timedelta(days=days)).isoformat()
    )


def summaries(db, version):
    if not version:
        return {}
    rows = db.execute("SELECT state FROM cursors WHERE id GLOB ?", (PREFIX + "*",))
    return {
        state["model"]: state["summary"]
        for row in rows
        if _current(db, state := json.loads(row[0]), version)
    }


def _notify(store, db, job, epoch, state, stamp, risk):
    """Lease at most one notice per episode, including its five-answer follow-up."""
    kind = "same_name_change"
    if (
        state.get("active")
        or epoch == "manual"
        or kind not in monitor_alerts._allowed(store, db, epoch)
    ):
        return
    monitor_alerts._save(
        store,
        db,
        kind,
        job["id"],
        stamp,
        "fixed_probe",
        {"model": job["model"], "risk": risk},
        [],
        None,
        datetime.fromisoformat(epoch),
    )
    state["active"] = True


def _numeric_lead(job):
    """Only the unambiguous, current-version decision sealed by the station."""
    from .probe_context import VERSION
    from .station_verdict import _SEQUENCE_REVISION

    vote = job.get("daily_check") or {}
    digital = ((job.get("results") or {}).get("digital") or {}).get("data") or {}
    if (
        job.get("status") in ("complete", "partial")
        and (digital.get("revision") or job.get("revision")) == _SEQUENCE_REVISION
        and vote.get("kind") in ("digital", "both")
        and vote.get("version") == VERSION
        and vote.get("observed_at") == job.get("finished_at")
    ):
        return q.model_id(vote.get("model"))


def compare_numbers(store, db, job):
    """Compare adjacent completed three-question probes, never ordinary replies.

    Keep only a pointer to the last group. A missing, deleted or ambiguous
    result breaks the chain. Do not look past it to pick a better reference.
    """
    version = job.pop("_digital_cli")
    epoch = q.setting(db, "monitor_since") or "manual"
    if epoch != "manual" and job["started"] < epoch:
        return
    model, stamp = job["model"], job["finished_at"]
    key = "bg:numeric-check:" + store.key(epoch, model)
    state = q.get(db, key)
    if state.get("last") == job["id"]:
        return
    q.put(db, key, {"protocol": version, "last": job["id"], "updated": stamp})
    if not version or not (current := _numeric_lead(job)):
        return
    if not _current(db, state, version):
        return
    previous = q.get(db, q.PREFIX + state["last"])
    before = _numeric_lead(previous)
    if (
        not before
        or previous.get("model") != model
        or previous.get("finished_at") != state["updated"]
        or state["updated"] >= job["started"]
    ):
        return
    evidence = {"model": model, "prior_lead": before, "current_lead": current}
    job["number_comparison"] = evidence
    kind = "digital_preference_change"
    if (
        current != before
        and epoch != "manual"
        and kind in monitor_alerts._allowed(store, db, epoch)
    ):
        monitor_alerts._save(
            store,
            db,
            kind,
            job["id"],
            stamp,
            "numeric_probe",
            evidence,
            [],
            None,
            datetime.fromisoformat(epoch),
        )


def preview(store, db, job, version, rows):
    """Inspect only the running station batch. Never persist a partial batch."""
    epoch = q.setting(db, "monitor_since")
    if not epoch or job.get("reason") != q.STATION or "continuity" not in job["items"]:
        return
    key = PREFIX + store.key(epoch, job["model"])
    state = q.get(db, key)
    if (
        _current(db, state, version)
        and state.get("last") != job["id"]
        and not state.get("active")
        and same_name.early_shift(state.get("base", []), rows)
    ):
        _notify(store, db, job, epoch, state, now(), "early")
        if state.get("active"):
            q.put(db, key, state)


def observe(store, db, job, version, observations):
    """Commit together with the job. Never include answer features in the API."""
    n = same_name.WINDOW
    if not version or len(observations) not in (1, n):
        return {"status": "insufficient"}
    model = job["model"]
    epoch = q.setting(db, "monitor_since") or "manual"
    key = PREFIX + store.key(epoch, model)
    state = q.get(db, key)
    stamp = now()
    if not _current(db, state, version):
        state = {"model": model, "protocol": version, "updated": stamp}
    if state.get("last") == job["id"]:
        return state["summary"]
    state["last"] = job["id"]
    # Do not top up a partial window selectively. A dedicated five-shot check
    # always starts a fresh window, unrelated to prior standalone observations.
    rows = (
        observations
        if len(observations) == n
        else state.get("pending", []) + observations
    )
    base = state.get("base", [])
    result = same_name.compare(base, rows)
    if len(rows) < n:
        state["pending"] = rows
        result.update(status="collecting", collected=len(rows))
        if same_name.early_shift(base, rows):
            result["risk"] = "early"
            _notify(store, db, job, epoch, state, stamp, "early")
    else:
        state.pop("pending", None)
        if not base and result["recent"] >= 4:
            state.update(base=rows, baseline_at=stamp)
            result.update(status="baseline", baseline=result["recent"])
        # Alert once for each sustained episode. Keep isolated outliers in
        # the report only. Invalid observations never clear a previous alert.
        if result["status"] == "stable":
            state["active"] = False
        if result["risk"] in ("repeated", "distribution"):
            _notify(store, db, job, epoch, state, stamp, result["risk"])
    result["baseline_at"] = state.get("baseline_at")
    state["summary"] = result
    # updated deliberately stays at the start of the oldest stored block, so
    # the standard bg: purge never retains references beyond retention_days.
    q.put(db, key, state)
    return result
