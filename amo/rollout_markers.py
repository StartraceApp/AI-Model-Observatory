"""Track adjacent, comparable main-session turns with explicit compact-config tags."""

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

from .schema import safe_name

TAG = re.compile("[0-9a-f]{32}")
# Include non-final and old turns so filtering cannot create a fictitious adjacency.
# Parser attestation is present only on positively identified primary sessions.
ROWS = """
SELECT coalesce(nullif(json_extract(record,'$.training_message'),''),r.id) AS canon,
       coalesce(nullif(json_extract(record,'$.training_thread'),''),conversation_id),
       phase,observed_at,updated_at,
       json_type(record,'$.metadata.rollout_audited')='true',
       json_extract(record,'$.timing.started_at','$.metadata.client_version',
            '$.metadata.configured_model','$.metadata.reasoning_effort','$.metadata.service_tier',
            '$.metadata.compaction_config_tag','$.metadata.compaction_config_mixed',
            '$.metadata.mixed_configuration','$.metadata.reroute_count',
            '$.metadata.requested_model_slug','$.metadata.resolved_model_slug',
            '$.metadata.error_code','$.reported_model','$.metadata.context_window',
            '$.metadata.rollout_tool_context','$.metadata.rollout_tool_context_mixed',
            '$.metadata.tool_environment'),
       EXISTS(SELECT 1 FROM changes c WHERE c.reply_id=r.id
              AND c.kind IN ('reported_switch','report_revision','configuration_change'))
FROM replies r WHERE client='codex' AND source IN ('live','import')
ORDER BY canon
"""


def _time(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(UTC) if dt.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _label(value):
    return safe_name(value) if isinstance(value, str) else None


@dataclass(frozen=True)
class Turn:
    canonical: str
    start: datetime
    end: datetime
    settings: tuple
    tag: str | None


def _turn(canonical, copies, summary, require_tag):
    threads = set()
    starts = []
    ends = []
    contexts = set()
    tags = set()
    reports = set()
    blocked = False
    audited = False
    invalid_interval = False
    for _, thread, phase, observed, updated, checked, fields, explicit in copies:
        threads.add(thread)
        (
            begin,
            version,
            configured,
            effort,
            tier,
            tag,
            tag_mixed,
            mixed,
            routes,
            requested,
            resolved,
            error,
            reported,
            window,
            policy,
            policy_mixed,
            environment,
        ) = json.loads(fields)
        start, end = _time(begin), _time(updated)
        if start and end and start <= end:
            starts.append(start)
            ends.append(end)
        elif end and start is None:
            starts.append(datetime.min.replace(tzinfo=UTC))
            ends.append(end)
            blocked = True
        elif start and end is None:
            starts.append(start)
            ends.append(datetime.max.replace(tzinfo=UTC))
            blocked = True
        else:
            # An unlocated interval could overlap any other turn in the thread.
            invalid_interval = True
        if (
            phase in {"cancelled", "error"}
            or explicit
            or mixed is True
            or tag_mixed is True
            or policy_mixed is True
            or error
        ):
            blocked = True
        if (type(routes) is int and routes > 0) or (
            requested and resolved and requested != resolved
        ):
            blocked = True
        if reported:
            reports.add(_label(reported))
        if not checked or phase != "final":
            continue
        audited = True
        key = (
            *map(_label, (version, configured, effort, tier)),
            window,
            policy,
            _label(environment),
        )
        if (window is not None and (type(window) is not int or window <= 0)) or (
            policy is not None
            and (not isinstance(policy, str) or not TAG.fullmatch(policy))
        ):
            blocked = True
            continue
        contexts.add(key)
        if not all(key[:3]):
            blocked = True
        if isinstance(tag, str) and TAG.fullmatch(tag):
            tags.add(tag)
        elif require_tag:
            blocked = True
    summary["audited_turns"] += int(audited)
    summary["present_turns"] += int(bool(tags))
    # If two aliases disagree about the owning thread, keep a barrier in both.
    blocked |= (
        len(threads) != 1
        or len(contexts) != 1
        or (require_tag and len(tags) != 1)
        or len(reports) > 1
    )
    start = min(starts, default=None)
    end = max(ends, default=None)
    if invalid_interval or not start or not end or start > end:
        return threads, None
    return threads, Turn(
        canonical,
        start,
        end,
        (*next(iter(contexts), ()), next(iter(reports), None)),
        None if blocked else next(iter(tags), "comparable"),
    )


def _sequence(turns):
    """Yield isolated turns; overlapping or same-start clusters reset comparison."""
    cluster = []
    end = None
    for turn in sorted(turns, key=lambda t: (t.start, t.end)):
        if cluster and end < turn.start:
            yield cluster[0] if len(cluster) == 1 else None
            cluster = []
            end = None
        cluster.append(turn)
        end = max(end, turn.end) if end else turn.end
    if cluster:
        yield cluster[0] if len(cluster) == 1 else None


def _threads(db, summary, require_tag):
    threads = defaultdict(list)
    undated = set()
    for canonical, copies in groupby(db.execute(ROWS), key=lambda r: r[0]):
        owners, turn = _turn(canonical, copies, summary, require_tag)
        for owner in owners:
            if turn is None:
                undated.add(owner)
            else:
                threads[owner].append(turn)
    for owner, turns in threads.items():
        if owner in undated:
            continue
        yield _sequence(turns)


def comparison_runs(db):
    """Map eligible turns to a continuous stretch of comparable settings."""
    result = {}
    for sequence in _threads(db, {"audited_turns": 0, "present_turns": 0}, False):
        previous = None
        for turn in sequence:
            if turn is None or turn.tag is None:
                previous = None
                continue
            if previous is None or turn.settings != previous.settings:
                run = turn.canonical
            result[turn.canonical] = (run, turn.start, turn.end)
            previous = turn
    return result


def assemble_markers(db):
    """Read aggregate hashes in the supplied snapshot. Missing tags are barriers."""
    summary = {
        "audited_turns": 0,
        "present_turns": 0,
        "comparable_pairs": 0,
        "changes": 0,
        "items": [],
    }
    for sequence in _threads(db, summary, True):
        previous = None
        for turn in sequence:
            if turn is None or turn.tag is None:
                previous = None
                continue
            if previous and previous.settings == turn.settings:
                summary["comparable_pairs"] += 1
                if previous.tag != turn.tag:
                    summary["changes"] += 1
                    version, configured, effort = turn.settings[:3]
                    summary["items"].append(
                        {
                            "time": turn.end.isoformat(),
                            "version": version,
                            "configured": configured,
                            "effort": effort,
                            "previous": previous.tag[:12],
                            "value": turn.tag[:12],
                        }
                    )
            previous = turn
    summary["items"].sort(key=lambda item: tuple(item.values()), reverse=True)
    summary["items"] = summary["items"][:200]
    return summary


def report_markers(store):
    """Read a dedicated, consistent SQLite snapshot from an existing AMO store."""
    with closing(
        sqlite3.connect(
            Path(store.path).resolve().as_uri() + "?mode=ro", uri=True, timeout=15
        )
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return assemble_markers(db)
