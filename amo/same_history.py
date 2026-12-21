"""Bounded, local fixed-prompt reference per monitor epoch, CLI and model."""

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
    else:
        state.pop("pending", None)
        if not base and result["recent"] >= 4:
            state.update(base=rows, baseline_at=stamp)
            result.update(status="baseline", baseline=result["recent"])
        # Alert once for each sustained episode. Keep isolated outliers in
        # the report only. Invalid observations never clear a previous alert.
        if result["status"] == "stable":
            state["active"] = False
        if result["risk"] in ("repeated", "distribution") and not state.get("active"):
            kind = "same_name_change"
            if epoch != "manual" and kind in monitor_alerts._allowed(store, db, epoch):
                monitor_alerts._save(
                    store,
                    db,
                    kind,
                    job["id"],
                    stamp,
                    "fixed_probe",
                    {"model": model, "risk": result["risk"]},
                    [],
                    None,
                    datetime.fromisoformat(epoch),
                )
                state["active"] = True
    result["baseline_at"] = state.get("baseline_at")
    state["summary"] = result
    # updated deliberately stays at the start of the oldest stored block, so
    # the standard bg: purge never retains references beyond retention_days.
    q.put(db, key, state)
    return result
