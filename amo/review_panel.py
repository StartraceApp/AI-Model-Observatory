"""Render the already locked three-turn review rule without notifying or sending probes."""

import json
import sqlite3
from datetime import UTC, datetime

from .fingerprint_trend import TRIO, _samples
from .model_inventory import UNIFORM_RANKING, catalog_mix
from .monitor_alerts import _instant
from .monitor_signals import _observation, _prior, _rows
from .multiturn import (
    VERSION,
    N,
    _history,
    diagnostics,
    distribution,
    review,
    signal,
    winner,
)
from .reply_similarity import _load_snapshot, _reference_path


def _corroborates(catalog, evidence, controls, target, leader):
    """Check the existing suggestion. Neither panel can choose a new display label."""
    labels = catalog["labels"]
    if len(labels) != 34 or target not in labels or leader not in labels:
        return None
    a, b = labels.index(leader), labels.index(target)
    wide = []
    supported = True
    for ev in evidence:
        mixed = catalog_mix(catalog, ev)
        if (
            not mixed
            or not 0 < mixed[1] < 1
            or ev.get("ranking") != UNIFORM_RANKING
            or "reader" in ev
        ):
            return None
        wide.append(distribution(dict(zip(labels, mixed[0], strict=True))))
        if not all(ev[k][a] > ev[k][b] for k in ("values", "auxiliary")):
            supported = False
    for scores in (wide, controls):
        # Newest first. Do not count an identical reply twice, or allow
        # a strong earlier lead to overrule a change on the latest reply.
        if len(scores) != N or len({tuple(sorted(s.items())) for s in scores}) != N:
            return None
        frames = [{"version": VERSION, "scores": s} for s in scores]
        if winner(scores[0]) != leader or review(frames, target) != leader:
            supported = False
    return supported


def _crosscheck(index, history, since, artifact, target, leader):
    # Reuse alert eligibility, but never create an alert or enqueue a probe.
    if target not in TRIO or len(history) != N:
        return None
    ids = [row.get("id") for _, row in history]
    if not all(ids):
        return None
    row = next(_rows(index.db, "r.id=?", (ids[0],)), None)
    current = row and _observation(index, row, since, datetime.now(UTC))
    if not current or current["name"] != target:
        return None
    previous = _prior(
        index, row["conversation_id"], row["id"], _instant(row["started"]), since, N - 1
    )
    sample = _samples([current, *previous], N)
    if (
        not sample
        or sample[1] != ids[::-1]
        or current["score"]["version"] != artifact["source_version"]
        or current["style"]["id"] != artifact["ensemble"]["terms"]["id"]
    ):
        return None
    return _corroborates(
        artifact["ensemble"]["catalog"],
        [ev for ev, _ in history],
        sample[0],
        target,
        leader,
    )


def panel(index, rid, record):
    result = diagnostics(index, rid)
    if not result or result.get("turns") != N or not result.get("consensus"):
        return result
    # This is a comparison only. The classifier never receives any of the
    # request labels. Mixed claims and explicit routing conflicts take priority.
    meta = record.get("metadata") or {}
    requested = record.get("requested_models") or []
    if not isinstance(requested, list) or len(requested) > 1:
        return result
    claims = [
        meta.get("configured_model"),
        meta.get("requested_model_slug"),
        *requested,
    ]
    target = next((k for k in claims if isinstance(k, str) and k), None)
    if (
        not target
        or any(x and x != target for x in claims)
        or record.get("routing_conflict")
        or record.get("conflicts")
        or record.get("reported_models")
        or any(
            record.get(k) and record[k] != target
            for k in ("reported_model", "response_model", "response_header_model")
        )
    ):
        return result
    try:
        since = index.db.execute(
            "SELECT value FROM settings WHERE name='monitor_since'"
        ).fetchone()
        epoch = _instant(json.loads(since[0])) if since else None
        if not epoch:
            return result
        _, artifact = _load_snapshot(_reference_path(index))
        history = list(_history(index.db, rid, epoch))
        frames = [signal(artifact, ev) for ev, _ in history]
        alternative = review(frames, target)
        if alternative and alternative == result["consensus"]:
            result = {**result, "review_suggested": True}
            backed = _crosscheck(index, history, epoch, artifact, target, alternative)
            if backed is not None:
                result["review_backed"] = backed
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ArithmeticError,
        sqlite3.Error,
    ):
        pass
    return result
