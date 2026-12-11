"""Read-only summary of parser-audited, client-visible Codex assignment evidence."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .rollout_fields import valid_rollout_signal
from .rollout_markers import comparison_runs
from .schema import safe_name

MAX_SIGNALS = 200
ELIGIBLE = "client='codex' AND source IN ('live','import') AND phase='final'"
CANON = "coalesce(nullif(json_extract(record,'$.training_message'),''),replies.id)"
# Only project the fields used in this report. Never select raw or full records.
ROWS = f"""
SELECT {CANON},coalesce(nullif(json_extract(record,'$.training_thread'),''),conversation_id),
       coalesce(json_extract(record,'$.timing.started_at'),observed_at),updated_at,
       json_type(record,'$.metadata.rollout_audited')='true',
       json_extract(record,'$.metadata.client_version','$.metadata.configured_model',
                           '$.metadata.reasoning_effort','$.metadata.mixed_configuration',
                           '$.metadata.rollout_signals')
FROM replies WHERE {ELIGIBLE} ORDER BY 1
"""
BEHAVIOR = f"""
WITH distinct_turns AS (
 SELECT DISTINCT {CANON} AS turn,
 CASE WHEN changes.kind='reported_switch' THEN 'reported_switches' ELSE 'suspected' END AS class
 FROM changes JOIN replies ON replies.id=changes.reply_id
 WHERE {ELIGIBLE} AND (
    changes.kind='reported_switch' OR
    (changes.kind='drift' AND json_extract(changes.evidence,'$.kind')='suspected_routing_change')
 )
)
SELECT class,count(*) FROM distinct_turns GROUP BY class
"""


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(UTC) if dt.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _iso(value):
    return value.isoformat() if value else None


def _label(value):
    return safe_name(value) if isinstance(value, str) else None


@dataclass(frozen=True)
class Point:
    begin: datetime
    end: datetime
    value: str
    field: str


def _ordered(points):
    """Group overlapping intervals without imposing an order on equal times."""
    cluster = []
    end = None
    for point in sorted(points, key=lambda p: (p.begin, p.end, p.value, p.field)):
        if cluster and end < point.begin:
            yield cluster
            cluster = []
            end = None
        cluster.append(point)
        end = max(end, point.end) if end else point.end
    if cluster:
        yield cluster


def _timeline(points, scope, limits):
    _, version, configured, effort, comparable, kind, experiment = scope
    previous = None
    offered = set()
    for cluster in _ordered(points):
        values = {}
        for point in cluster:
            values.setdefault(point.value, point)
        ambiguous = len(values) > 1 and kind == "assignment"
        if ambiguous:
            limits.add("ambiguous_order")
            previous = None
        for value, point in values.items():
            prior = None
            if kind == "rollout":
                tag = "explicit_rollout"
            elif (
                comparable
                and not ambiguous
                and previous is not None
                and value != previous
            ):
                tag = "assignment_change"
                prior = previous
            else:
                tag = "assignment_observed"
            if tag == "assignment_change" or value not in offered:
                yield {
                    "kind": tag,
                    "experiment": experiment,
                    "previous": prior,
                    "value": value,
                    "time": _iso(point.begin),
                    "time_end": _iso(point.end),
                    "version": version,
                    "configured": configured,
                    "effort": effort,
                    "source_field": point.field,
                }
            offered.add(value)
            if not ambiguous and comparable:
                previous = value


def _assemble(db, validator):
    from itertools import groupby

    limits = {
        "client_visible_only",
        "absence_is_not_control",
        "behavior_is_not_assignment",
    }
    eligible = audited = explicit = 0
    coverage_start = first_seen = None
    scopes = defaultdict(set)
    undated = {}
    runs = comparison_runs(db)
    for canonical, copies in groupby(db.execute(ROWS), key=lambda r: r[0]):
        eligible += 1
        snapshots = []
        for _, thread, start, end, checked, fields in copies:
            if not checked:
                continue
            version, configured, effort, mixed, signals = json.loads(fields)
            ctx = (thread, _label(version), _label(configured), _label(effort))
            snapshots.append((ctx, _time(start), _time(end), mixed is True, signals))
        if not snapshots:
            continue
        audited += 1
        begins = [s[1] for s in snapshots if s[1]]
        ends = [s[2] for s in snapshots if s[2]]
        start = min(begins, default=None)
        end = max(ends, default=None)
        if start:
            coverage_start = min(coverage_start, start) if coverage_start else start
        # Never infer a transition by matching two unknown configurations.
        complete = (
            len({s[0] for s in snapshots}) == 1
            and all(snapshots[0][0])
            and not any(s[3] for s in snapshots)
        )
        valid = False
        times = defaultdict(set)
        for ctx, _, _, _, signals in snapshots:
            if not isinstance(signals, list):
                continue
            for signal in signals:
                if not isinstance(signal, dict) or not validator(signal):
                    continue
                identity = (
                    *ctx,
                    signal["kind"],
                    signal["experiment"],
                    signal["value"],
                    signal["source_field"],
                )
                times[identity].add(_time(signal.get("observed_at")))
        for (*ctx, kind, experiment, value, field), stamps in times.items():
            # An undated copy must not turn a dated event into a second, later
            # occurrence when a different collector imports the same turn.
            for when in stamps - {None} or {None}:
                left = when or start
                right = when or end
                if left is None or right is None or left > right:
                    valid = True
                    limits.add("ambiguous_order")
                    _, version, configured, effort = ctx
                    undated[(*ctx, kind, experiment, value, field)] = {
                        "kind": "explicit_rollout"
                        if kind == "rollout"
                        else "assignment_observed",
                        "experiment": experiment,
                        "previous": None,
                        "value": value,
                        "time": None,
                        "time_end": None,
                        "version": version,
                        "configured": configured,
                        "effort": effort,
                        "source_field": field,
                    }
                    continue
                valid = True
                continuity = runs.get(canonical) if complete else None
                if continuity and continuity[1] <= left <= right <= continuity[2]:
                    run = continuity[0]
                else:
                    run = None
                    limits.add("incomplete_context")
                first_seen = min(first_seen, left) if first_seen else left
                key = (*ctx, run, kind, experiment)
                scopes[key].add(Point(left, right, value, field))
        explicit += int(valid)
    if audited < eligible:
        limits.add("incomplete_parser_coverage")
    # When an old snapshot is copied outside its original turn, retain the
    # evidence attached to the supported interval once.
    reliable = defaultdict(set)
    for (*ctx, run, kind, experiment), points in scopes.items():
        if run is not None:
            reliable[(*ctx, kind, experiment)].update(points)
    for (*ctx, run, kind, experiment), points in scopes.items():
        if run is None:
            points.difference_update(reliable[(*ctx, kind, experiment)])
    events = [
        event
        for key, points in scopes.items()
        for event in _timeline(points, key, limits)
    ]
    events.extend(undated.values())
    events.sort(
        key=lambda e: (
            e["time"] or "",
            e["kind"],
            e["experiment"],
            e["value"],
            e["source_field"],
            e["version"] or "",
            e["configured"] or "",
            e["effort"] or "",
        ),
        reverse=True,
    )
    if len(events) > MAX_SIGNALS:
        limits.add("signal_list_truncated")
    behavior = {"suspected": 0, "reported_switches": 0}
    behavior.update(db.execute(BEHAVIOR))
    return {
        "summary": {
            "observed_turns": eligible,
            "explicit_turns": explicit,
            "changes": sum(e["kind"] == "assignment_change" for e in events),
            "first_seen": _iso(first_seen),
            "coverage_start": _iso(coverage_start),
        },
        "signals": events[:MAX_SIGNALS],
        "coverage": {"eligible_turns": eligible, "audited_turns": audited},
        "behavior": behavior,
        "limits": sorted(limits),
    }


def report(store):
    """Return one consistent SQLite snapshot. The store must already exist."""
    with closing(
        sqlite3.connect(
            Path(store.path).resolve().as_uri() + "?mode=ro", uri=True, timeout=15
        )
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return _assemble(db, valid_rollout_signal)
