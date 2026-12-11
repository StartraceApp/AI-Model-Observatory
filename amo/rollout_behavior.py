"""Compare visible answer structures across two closed Codex weeks."""

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache

import numpy as np
from scipy.spatial.distance import cdist

from .schema import safe_name

METHOD = "codex-weekly-energy-1"
MIN_THREADS = 16
MAX_THREADS = 32
MAX_GROUPS = 8
MAX_ROWS = 8192
ANNUAL_ALPHA = 0.05
WEEK_ALPHA = ANNUAL_ALPHA / 53
STRUCTURE = (
    "newlines",
    "space",
    "sentence_chars_mean",
    "sentence_chars_sd",
    "paragraph_chars_mean",
    "word_chars_mean",
    "list",
    "heading",
    "code_blocks",
    "code_indent",
)
CONTROL = (
    "configured_model",
    "client_version",
    "reasoning_effort",
    "service_tier",
    "model_version",
    "tool_environment",
    "rollout_tool_context",
)
PATHS = [
    *("$.metadata." + key for key in CONTROL),
    "$.features.version",
    "$.features.task",
    "$.features.language",
    "$.features.input_chars",
    "$.features.usable_tokens",
    "$.metadata.assisted",
    "$.metadata.mixed_configuration",
    "$.metadata.reroute_count",
    "$.metadata.error_code",
    "$.metadata.branched_history",
    "$.metadata.compaction_config_mixed",
    "$.metadata.rollout_tool_context_mixed",
    *("$.features.behavior." + key for key in STRUCTURE),
]
FIELDS = ", ".join("'" + path + "'" for path in PATHS)
SQL = f"""
SELECT json_extract(record,'$.training_thread'),json_extract(record,'$.training_message'),
       json_extract(record,'$.timing.started_at'),observed_at,updated_at,phase,
       json_type(record,'$.metadata.rollout_audited')='true',json_extract(record,{FIELDS})
FROM replies WHERE client='codex' AND source IN ('live','import')
 AND updated_at>=? AND updated_at<? LIMIT ?
"""


def _utc(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    return None


def _week_end(as_of):
    if as_of is None:
        as_of = datetime.now(UTC)
    if type(as_of) is date:
        as_of = datetime.combine(as_of, datetime.min.time(), tzinfo=UTC)
    current = _utc(as_of)
    if current is None:
        raise ValueError("as_of requires an aware datetime or UTC date")
    return (current - timedelta(days=current.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def _digest(data):
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(payload).hexdigest()


def _label(value):
    # Keep unknown controls distinct from observed values. Tool settings can be
    # private and are used solely as match keys, never emitted in the report.
    return safe_name(value) if isinstance(value, str) else None


def _display(value):
    return value if re.fullmatch(r"[\w.+-]{1,96}", value) else "unavailable"


def _signature(fields):
    (
        configured,
        client,
        effort,
        tier,
        model_version,
        environment,
        context,
        extractor,
        task,
        language,
        chars,
        usable,
        assisted,
        mixed,
        reroutes,
        error,
        branch,
        comp_mixed,
        tool_mixed,
        *features,
    ) = fields
    if any((assisted, mixed, reroutes, error, branch, comp_mixed, tool_mixed)):
        return None, "mixed_assisted_or_error"
    controls = tuple(
        _label(v) for v in (configured, client, effort, tier, extractor, task, language)
    )
    if not all(controls) or (model_version is not None and not _label(model_version)):
        return None, "missing_conditions"
    tool = []
    if environment is not None:
        if not _label(environment):
            return None, "missing_tool_context"
        tool.append(("declared", environment))
    if context is not None:
        if not isinstance(context, str) or not re.fullmatch("[0-9a-f]{32}", context):
            return None, "missing_tool_context"
        tool.append(("visible_policy", context))
    if not tool:
        return None, "missing_tool_context"
    if type(chars) is not int or chars < 1:
        return None, "missing_input_length"
    if type(usable) is not int or usable < 32:
        return None, "short_or_missing_output"
    if not all(
        type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1e7 for v in features
    ):
        return None, "missing_structure"
    key = (*controls, model_version or "", chars.bit_length() - 1, tuple(tool))
    return (key, tuple(map(float, features))), None


@lru_cache(maxsize=1)
def _signs():
    # Simultaneously swapping all pairs gives identical energy. Fix the first
    # swap, enumerate the other 14 and count every tie including the identity.
    choices = np.arange(1 << 14, dtype=np.uint16)[:, None]
    signs = np.ones((len(choices), 15))
    signs[:, 1:] = 1.0 - 2.0 * ((choices >> np.arange(14, dtype=np.uint16)) & 1)
    signs.flags.writeable = False
    return signs


def _energy(left, right):
    n = len(left)
    values = np.array([*left, *right], dtype=float)
    # Scaling pools both arms and is invariant under every allowed relabeling.
    scale = values.std(axis=0)
    values = (values - values.mean(axis=0)) / np.where(scale > 1e-12, scale, 1.0)
    distances = cdist(values, values)
    matrix = (
        distances[:n, n:] + distances[n:, :n] - distances[:n, :n] - distances[n:, n:]
    ) / (n * n)
    # Each pair is one prior and one recent thread. Couple swaps from disjoint
    # pairs into 15 blocks independently of their observed answer structures.
    membership = np.eye(15)[np.arange(n) % 15]
    compressed = membership.T @ matrix @ membership
    signs = _signs()
    # Avoid a multithreaded BLAS launch during monitoring.
    stats = np.einsum("bi,ij,bj->b", signs, compressed, signs, optimize=False)
    observed = float(stats[0])
    tolerance = 1e-12 * max(1.0, abs(observed))
    return max(0.0, observed), float(np.mean(stats >= observed - tolerance))


def _snapshot(db, start, middle, end, report):
    excluded = Counter()
    touched = defaultdict(set)
    copies = defaultdict(list)
    for i, row in enumerate(
        db.execute(SQL, (start.isoformat(), end.isoformat(), MAX_ROWS + 1))
    ):
        if i == MAX_ROWS:
            report["reason"] = "row_limit"
            return None
        thread, turn, started, observed, updated, phase, audited, encoded = row
        if (
            not isinstance(thread, str)
            or not thread
            or not isinstance(turn, str)
            or not turn
        ):
            excluded["missing_canonical_id"] += 1
            continue
        finish = _utc(updated)
        begin = _utc(started) if started is not None else _utc(observed)
        if (
            begin is None
            or finish is None
            or begin > finish
            or not start <= finish < end
        ):
            excluded["invalid_time"] += 1
            continue
        week = int(finish >= middle)
        touched[thread].add(week)
        if begin < middle <= finish:
            touched[thread].add(0)
        # Keep contradictory terminal copies as a barrier. Partial snapshots only
        # establish activity; a completed copy can still be used.
        if phase in ("cancelled", "error"):
            copies[turn].append((thread, week, None))
            continue
        if phase != "final" or not audited:
            continue
        if begin < (middle if week else start):
            excluded["crossing_turn"] += 1
            continue
        signature, reason = _signature(json.loads(encoded))
        if reason:
            excluded[reason] += 1
        copies[turn].append((thread, week, signature))
    choices = {}
    for turn, observations in copies.items():
        if len(set(observations)) != 1:
            excluded["conflicting_turn_copies"] += 1
            continue
        thread, week, signature = observations[0]
        if signature is None or len(touched[thread]) != 1:
            continue
        priority = _digest([METHOD, "turn", turn])
        # Select one eligible turn per thread across all strata, without reading
        # the answer when choosing between matching candidates.
        if thread not in choices or priority < choices[thread][0]:
            choices[thread] = (priority, turn, week, signature)
    groups = defaultdict(lambda: [[], []])
    for thread, (_, turn, week, (key, vector)) in choices.items():
        groups[key][week].append((_digest([METHOD, "thread", thread]), turn, vector))
    report["cross_week_threads"] = sum(len(w) > 1 for w in touched.values())
    report["excluded"] = dict(sorted(excluded.items()))
    report["prior_threads"] = sum(len(g[0]) for g in groups.values())
    report["recent_threads"] = sum(len(g[1]) for g in groups.values())
    return groups


def assemble_behavior(db, as_of=None, *, selected=None):
    """Read a snapshot and compute provisional weekly statistics. Apply the durable lock before publishing."""
    end = _week_end(as_of)
    middle = end - timedelta(days=7)
    start = middle - timedelta(days=7)
    report = {
        "method": METHOD,
        "status": "insufficient",
        "prior_start": start.isoformat(),
        "recent_start": middle.isoformat(),
        "week_end": end.isoformat(),
        "prior_threads": 0,
        "recent_threads": 0,
        "cross_week_threads": 0,
        "tested_groups": 0,
        "flagged_groups": 0,
        "weekly_alpha": WEEK_ALPHA,
        "annual_alpha": ANNUAL_ALPHA,
        "min_threads_per_week": MIN_THREADS,
        "groups": [],
        "reason": "insufficient_matched_threads",
        "panel_digest": None,
    }
    groups = _snapshot(db, start, middle, end, report)
    if groups is None:
        return report
    eligible = [
        key for key, pair in groups.items() if min(map(len, pair)) >= MIN_THREADS
    ]
    eligible.sort(key=lambda key: (-min(map(len, groups[key])), key))
    selected_groups = eligible[:MAX_GROUPS]
    report["eligible_groups"] = len(eligible)
    if not selected_groups:
        return report
    alpha = WEEK_ALPHA / len(selected_groups)
    panel = []
    flagged = 0
    for key in selected_groups:
        left, right = groups[key]
        n = min(len(left), len(right), MAX_THREADS)
        prior = sorted(left)[:n]
        recent = sorted(right)[:n]
        panel.append((key, prior, recent))
        if selected is not None:
            selected.append(([row[1] for row in prior], [row[1] for row in recent]))
        stat, p_value = _energy([r[2] for r in prior], [r[2] for r in recent])
        difference = p_value <= alpha
        flagged += int(difference)
        (
            configured,
            client,
            effort,
            tier,
            extractor,
            task,
            language,
            version,
            power,
            tool,
        ) = key
        report["groups"].append(
            {
                "configured_model": _display(configured),
                "client_version": _display(client),
                "reasoning_effort": _display(effort),
                "service_tier": _display(tier),
                "model_version": _display(version) if version else None,
                "extractor": _display(extractor),
                "task": _display(task),
                "language": _display(language),
                "input_chars_min": 2**power,
                "input_chars_max": 2 ** (power + 1) - 1,
                "tool_context_types": [kind for kind, _ in tool],
                "prior_threads": len(left),
                "recent_threads": len(right),
                "used_per_week": n,
                "energy": stat,
                "p_value": p_value,
                "alpha": alpha,
                "difference": difference,
            }
        )
    report.update(
        status="difference_observed" if flagged else "no_detected_difference",
        reason=None,
        flagged_groups=flagged,
        tested_groups=len(selected_groups),
        panel_digest=_digest([METHOD, end.isoformat(), STRUCTURE, alpha, panel]),
    )
    return report


def apply_week_lock(db, model_behavior):
    """Publish only the first tested panel for an ISO week in caller's AMO write transaction."""
    result = dict(model_behavior)
    fingerprint = result.pop("panel_digest")
    if fingerprint is None:
        return result
    if not db.in_transaction:
        raise RuntimeError("weekly decision requires a transaction")
    select = "SELECT panel_digest FROM rollout_behavior_weeks WHERE week_end=?"
    week = (result["week_end"],)
    frozen = db.execute(select, week).fetchone()
    if frozen is None:
        db.execute(
            "INSERT OR IGNORE INTO rollout_behavior_weeks(week_end,panel_digest) VALUES(?,?)",
            (result["week_end"], fingerprint),
        )
        frozen = db.execute(select, week).fetchone()
    if frozen[0] != fingerprint:
        result.update(
            status="insufficient",
            reason="panel_changed",
            tested_groups=0,
            flagged_groups=0,
            groups=[],
        )
    return result
