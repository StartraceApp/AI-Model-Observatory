"""Read-only, time-bounded cross-checks. No caller can send a prompt here.

A dedicated challenge measures a separate session. Never pass a request,
receipt or challenge result into the text scorer. The conditional ordering
may only break an existing text tie, never change the original distribution.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import timedelta

from . import probe_queue as queue
from .monitor_alerts import _instant
from .reply_display import model_summary

VERSION = "recent-check-v1"
WINDOW = timedelta(hours=24)
INVALID = (
    ArithmeticError,
    AttributeError,
    ImportError,
    KeyError,
    IndexError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
    sqlite3.Error,
)


def order(shares, weak, evidence):
    """Return the full, conditional order. Scores are still text-only."""
    ranked = sorted(shares, key=lambda key: (-shares[key], key))
    name = evidence.get("model")
    if weak is not True or evidence.get("kind") != "both" or name not in shares:
        return ranked
    # Reuse the existing near-tie set; no model-specific or fitted cutoffs.
    visible = model_summary(
        {"historical_match": {"catalog_shares": shares}}, rollouts_enabled=False
    )["models"]
    if any(item["name"] == name for item in visible):
        ranked.remove(name)
        ranked.insert(0, name)
    return ranked


def _tests(job):
    """Manual station and existing bounded retests share the station's checks."""
    from . import station_verdict, traceone

    if job.get("reason") == queue.STATION:
        results = job["results"]
    else:
        results = {}
        for key in ("digital", "traceone", "tokenizer"):
            if data := job.get(key):
                if key == "digital":
                    data = {**data, "revision": job.get("revision")}
                results[key] = {"status": data.get("status"), "data": data}
    trace = (results.get("traceone") or {}).get("data") or {}
    digital = (results.get("digital") or {}).get("data") or {}
    if not (trace or digital):
        return None
    if trace and (
        trace.get("revision") != traceone.REVISION
        or trace.get("partial") is not False
        or trace.get("used") != 48
        or trace.get("evidence") != "typical"
        or trace.get("label") not in traceone.info()["models"]
    ):
        return None
    if digital and (
        digital.get("valid") != 3
        or digital.get("revision") != station_verdict._SEQUENCE_REVISION
    ):
        return None
    decision = station_verdict.verdict(results)
    reason = decision.get("reason")
    if decision.get("status") == "conflict":
        return {"kind": "conflict"}
    kind = {"agree": "both", "trace_only": "traceone", "digital_only": "digital"}.get(
        reason
    )
    if not kind or not decision.get("model"):
        return None
    if kind == "both" and decision.get("status") != "supported":
        return None
    return {"kind": kind, "model": decision["model"]}


def seal(job, stamp, *, legacy=False):
    """Freeze a small decision at completion, never on a chat's critical path."""
    if job.get("status") not in ("complete", "partial"):
        return
    if not legacy:
        job["finished_at"] = stamp
    if (
        job.get("error") not in (None, "insufficient")
        or job.get("reason") == queue.GRAY
    ):
        return
    try:
        result = _tests(job)
        if not result:
            return
        drift = (
            job.get("continuity")
            or (((job.get("results") or {}).get("continuity") or {}).get("data"))
            or {}
        )
        if drift.get("risk") in ("early", "repeated", "distribution") or (
            job.get("stability") or {}
        ).get("tokenizer_changed"):
            result = {"kind": "conflict"}
        if legacy and result["kind"] == "both":
            # No reliable completion timestamp for old paired jobs.
            return
        job["daily_check"] = {**result, "version": VERSION, "observed_at": stamp}
    except INVALID:
        # A missing or incompatible optional detector must not fail the job.
        return


def _latest(db, target, start, epoch):
    begin, active = _instant(start), _instant(epoch)
    if not begin or not active or begin <= active:
        return None
    cutoff = max(active, begin - WINDOW)
    # Only the latest relevant job may contribute. Never search backwards
    # past a contradictory, ambiguous or unsupported test for a better one.
    query = """SELECT json_extract(state,'$.started','$.finished_at','$.daily_check',
                   '$.automatic','$.reason','$.fingerprint')
        FROM cursors WHERE id GLOB 'probe:job:*'
        AND json_extract(state,'$.reason') IS NOT ?
        AND json_extract(state,'$.status') IN ('complete','partial')
        AND json_extract(state,'$.model')=?
        AND json_extract(state,'$.started')>=? AND json_extract(state,'$.started')<?
        AND (json_extract(state,'$.finished_at') IS NULL OR json_extract(state,'$.finished_at')<?)
        AND (json_type(state,'$.results.digital')='object' OR json_type(state,'$.results.traceone')='object'
             OR json_type(state,'$.digital')='object' OR json_type(state,'$.traceone')='object')
        ORDER BY json_extract(state,'$.started') DESC, rowid DESC LIMIT 1"""
    row = db.execute(
        query,
        (
            queue.SCREEN,
            target,
            cutoff.isoformat(),
            begin.isoformat(),
            begin.isoformat(),
        ),
    ).fetchone()
    if not row:
        return None
    started, finished, ref, automatic, reason, fp = json.loads(row[0])
    if (
        reason not in (queue.STATION, "manual", *queue.TRIGGERS)
        or type(automatic) is not bool
    ):
        return None
    if not ref or ref.get("version") != VERSION:
        return None
    at = _instant(ref.get("observed_at"))
    if not at or not cutoff <= _instant(started) <= at < begin:
        return None
    if finished and _instant(finished) != at:
        return None
    if not finished and ref.get("kind") == "both":
        return None
    return ref, started, automatic, fp


def preview(db, settings, start, epoch, meta, requests, shares, weak):
    """Use the target to scope a lookup, never as the probe's predicted label."""
    try:
        if not settings.get("probe_context_enabled", True) or not all(
            settings.get(key)
            for key in ("monitor_enabled", "features_enabled", "inference_enabled")
        ):
            return None
        if (
            not isinstance(shares, dict)
            or len(shares) != 34
            or any(
                type(x) not in (float, int) or not math.isfinite(x) or not 0 <= x <= 1
                for x in shares.values()
            )
            or not math.isclose(math.fsum(shares.values()), 1, abs_tol=1e-6)
        ):
            return None
        if any(
            meta.get(k)
            for k in (
                "mixed_configuration",
                "reroute_count",
                "routing_conflict",
                "fingerprint_conflict",
                "error_code",
                "conflicts",
            )
        ):
            return None
        if len(meta.get("reported_models") or ()) > 1:
            return None
        claims = {
            v
            for v in (
                meta.get("configured_model"),
                meta.get("selected_model"),
                meta.get("requested_model_slug"),
                *(requests or ()),
            )
            if v
        }
        if len(claims) != 1 or not (target := queue.model_id(claims.pop())):
            return None
        found = _latest(db, target, start, epoch)
        if not found:
            return None
        ref, started, automatic, fp = found
        if fp and fp != meta.get("system_fingerprint"):
            return None
        kind = ref["kind"]
        if kind not in ("both", "traceone", "digital", "conflict"):
            return None
        check = {
            "version": VERSION,
            "kind": kind,
            "at": started,
            "automatic": automatic,
        }
        if kind == "conflict":
            return check
        name = ref["model"]
        if not queue.model_id(name) or name not in shares:
            return None
        ranked = sorted(shares, key=lambda k: (-shares[k], k))
        joint = order(shares, weak, ref)
        return {
            **check,
            "model": name,
            "rank": ranked.index(name) + 1,
            "top": joint[0],
            "changed": joint[0] != ranked[0],
        }
    except INVALID:
        return None
