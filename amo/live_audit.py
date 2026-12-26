"""Prospective, local comparison. Ranking has no access to response labels.

Store only versioned predictions and audit information on
the original observation so later receipt repairs or library updates cannot turn
a new prediction into an apparent old success. Never feed this into alerts.
"""

import json
import math
import sqlite3
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

from . import (
    balanced_trial,
    codex_calibration,
    dynamic_evidence,
    probe_context,
    signature_trial,
)
from .model_inventory import (
    UNIFORM_RANKING,
    _shares,
    catalog_mix,
    catalog_ranking,
    without_primary_offset,
)
from .monitor_alerts import TRUSTED, _instant
from .multiturn import _signal_with_channels, signal, winner
from .reply_similarity import _enabled, _load_snapshot, _target

VERSION = "daily-uniform-geo3-v2"
TEXT_REVISION = "han-v2"
SHORT_VERSION = "short-consensus-v1"
OFFSET_VERSION = "zh-short-no-primary-offset-v1"
SEPARATION_VERSION = "daily-dual-v1"
LEAD_RATIO = 2.0
SHORT_WINDOW = timedelta(minutes=30)
_LIMIT = 60
_INVALID = (
    OSError,
    ArithmeticError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    sqlite3.Error,
)


def unsure(artifact, evidence, scores):
    """Independent of selection, reported ID, and whether the guess is right."""
    try:
        check = signal(artifact, evidence)
        if check:
            return check["weak"] or check["top"] != winner(scores)
    except _INVALID:
        pass
    # Older libraries have no compatible ambiguity calibration.
    return True


def separation(artifact, evidence, scores):
    """A daily display hint only. Do not reuse for routing, probes or ranking."""
    from .reply_terms import auxiliary_weight

    weak = {"weak": True}
    try:
        cat = artifact["ensemble"]["catalog"]
        if not auxiliary_weight(cat) or set(scores) != set(cat["labels"]):
            return weak
        result = _signal_with_channels(artifact, evidence)
        if not result:
            return weak
        check, main, aux = result
        if not check["agreement"] or check["top"] != winner(scores):
            return weak
        if evidence.get("ranking") != UNIFORM_RANKING or "reader" in evidence:
            # Other blends were not part of the two-channel replay.
            return {"weak": check["weak"]}
        first = check["top"]

        def leads(values):
            runner = max(v for k, v in values.items() if k != first)
            return values[first] > LEAD_RATIO * runner

        if not leads(scores) or not leads(check["scores"]):
            return weak
        # A large combined margin can come entirely from just one channel.
        if not leads(main) or not leads(aux):
            return {"weak": True, "tentative": True}
        return {"weak": False}
    except _INVALID:
        return weak


def _pooled(rows):
    if len(rows) == 1:
        return winner(rows[0])
    return winner(
        {
            label: math.fsum(math.log(max(1e-12, row[label])) for row in rows)
            / len(rows)
            for label in rows[0]
        }
    )


def combine(current, previous):
    """Do not carry history over a 4:1 contradiction on this turn."""
    rows = [current, *previous[:2]]
    if any(row.keys() != current.keys() for row in rows):
        raise ValueError("mixed catalogs")
    first = winner(current)
    if len(rows) == 1 or current[first] > 4 * current[_pooled(rows[1:])]:
        return first, 1
    return _pooled(rows), len(rows)


def _context(meta):
    if any(
        meta.get(k)
        for k in (
            "error_code",
            "mixed_configuration",
            "assisted",
            "reroute_count",
            "branched_history",
            "rollout_tool_context_mixed",
        )
    ):
        return None
    # Only compare boundaries. No model ID goes into the ranker.
    return tuple(
        meta.get(k)
        for k in (
            "configured_model",
            "requested_model_slug",
            "tool_environment",
            "rollout_tool_context",
        )
    )


def _window(db, artifact, thread, message, start, meta, family, since, current):
    boundary = _context(meta)
    cutoff = _instant(start)
    if not boundary or not cutoff or not since or cutoff < since:
        return []
    # Limit BEFORE filtering. Skipping over a missing, quarantined, branched,
    # late or incompatible turn would make separate tasks look continuous.
    prior = db.execute(
        """SELECT id,phase,review,observed_at,updated_at,
        json_extract(record,'$.metadata.background_main','$.metadata.rollout_audited',
        '$.metadata.configured_model','$.metadata.requested_model_slug',
        '$.metadata.tool_environment','$.metadata.rollout_tool_context',
        '$.metadata.error_code','$.metadata.mixed_configuration','$.metadata.reroute_count',
        '$.metadata.branched_history','$.metadata.rollout_tool_context_mixed',
        '$.timing.started_at','$.family_id','$.features.catalog_evidence',
        '$.text_check.version','$.text_check.top','$.text_check.text_revision',
        '$.features.usable_tokens','$.metadata.assisted')
        FROM replies WHERE client='codex' AND source='live' AND conversation_id=?
        AND id!=? ORDER BY observed_at DESC,id DESC LIMIT 2""",
        (thread, message),
    )
    seen = {family}
    frames = []
    for _, phase, review, observed, end, packed in prior:
        (
            main,
            audited,
            conf,
            req,
            env,
            context,
            error,
            mixed,
            rerouted,
            branch,
            tools,
            began,
            group,
            ev,
            version,
            top,
            revision,
            tokens,
            assisted,
        ) = json.loads(packed)
        begin, finish, observed_at = _instant(began), _instant(end), _instant(observed)
        if (
            phase != "final"
            or review == "quarantined"
            or not main
            or not audited
            or any((error, mixed, rerouted, branch, tools, assisted))
            or (conf, req, env, context) != boundary
            or not begin
            or not finish
            or not observed_at
            or not (since <= begin <= finish < cutoff)
            or observed_at >= cutoff
            or (group and group != thread and group in seen)
            or version != VERSION
            or revision != TEXT_REVISION
            or not top
        ):
            break
        dist = catalog_ranking(artifact, {"catalog_evidence": ev}, None)
        if (
            not dist
            or dist == current
            or any(dist == frame[0] for frame in frames)
            or winner(dist) != top[0]
        ):
            break
        frames.append((dist, ev, tokens, finish))
        seen.add(group)
        cutoff = begin
    return frames


def _choices(catalog, evidence):
    if not isinstance(evidence, dict) or evidence.get("ranking") != UNIFORM_RANKING:
        return None
    choices = []
    for channel in ("values", "auxiliary"):
        dist = _shares(
            catalog, {"id": evidence.get("id"), "values": evidence.get(channel)}
        )
        if not dist:
            return None
        top = winner(dist)
        if sum(value == dist[top] for value in dist.values()) != 1:
            return None
        choices.append(top)
    return choices


def _short_check(catalog, features, current, prior, start):
    """A separate, label-blind trial. Its denominator includes unchanged predictions."""
    n = features.get("usable_tokens")
    if type(n) is not int or not 32 <= n < 256:
        return None
    choices = _choices(catalog, features.get("catalog_evidence"))
    if not choices:
        return None
    result = {"version": SHORT_VERSION, "top": winner(current), "used": False}
    cutoff = _instant(start)
    if not cutoff or choices[0] == choices[1]:
        return result
    supporters = []
    for dist, evidence, tokens, end in prior[:2]:
        if not cutoff - SHORT_WINDOW <= end < cutoff or type(tokens) is not int:
            break
        previous = _choices(catalog, evidence)
        if previous and previous[0] == previous[1] and tokens > n:
            supporters.append(dist)
    names = {winner(dist) for dist in supporters}
    if len(names) == 1 and names.issubset(
        sorted(current, key=lambda k: (-current[k], k))[:3]
    ):
        result.update(top=_pooled([current, *supporters]), used=True)
    return result


def _bounded_check(catalog, features, current, prior, start):
    """Keep the experimental result separate. Never feed it to the scorer or alerts."""
    cutoff = _instant(start)
    if (
        not cutoff
        or len(prior) != 2
        or catalog.get("id") != codex_calibration.REFERENCE
        or len(current) != dynamic_evidence.N
        or any(not cutoff - SHORT_WINDOW <= end < cutoff for _, _, _, end in prior)
    ):
        return None
    for ev in [features.get("catalog_evidence"), *(row[1] for row in prior)]:
        if (
            not isinstance(ev, dict)
            or ev.get("id") != catalog["id"]
            or ev.get("ranking") != UNIFORM_RANKING
            or "reader" in ev
            or not ev.get("auxiliary")
        ):
            return None
    trial = dynamic_evidence.evaluate(current, [row[0] for row in prior])
    if trial:
        scores, distance = trial
        return {
            "version": dynamic_evidence.VERSION,
            "top": winner(scores),
            "zh": features.get("language") == "zh",
            "shift": distance > dynamic_evidence.SHIFT_CUTOFF,
        }
    return None


def freeze(
    root,
    db,
    features,
    thread,
    message,
    start,
    meta,
    family,
    epoch,
    *,
    text=None,
    rank_body=None,
    probe_scope=None,
):
    """Called only on first live final ingestion. No receipt parameter by design."""
    try:
        _, artifact = _load_snapshot(root / "references" / "reply-controls-v1.json")
        catalog = artifact["ensemble"]["catalog"]
        if not catalog.get("auxiliary"):
            return None
        result = {
            "version": VERSION,
            "catalog": catalog["id"],
            "text_revision": TEXT_REVISION,
        }
        if _target(features) is None:
            return result
        current = catalog_ranking(artifact, features, None)
        if not current:
            return result
        ordered = sorted(current, key=lambda label: (-current[label], label))
        prior = _window(
            db, artifact, thread, message, start, meta, family, _instant(epoch), current
        )
        alternate, turns = combine(current, [frame[0] for frame in prior])
        known = meta.get("configured_model") or meta.get("requested_model_slug")
        if known and (
            bounded := _bounded_check(catalog, features, current, prior, start)
        ):
            result["bounded"] = bounded
        if short := _short_check(
            catalog, features, current, prior if known else [], start
        ):
            result["short_context"] = short
        tokens = features.get("usable_tokens")
        if (
            features.get("language") == "zh"
            and type(tokens) is int
            and 32 <= tokens < 256
            and (
                trial := without_primary_offset(
                    catalog, features.get("catalog_evidence")
                )
            )
        ):
            result["zh_offset"] = {"version": OFFSET_VERSION, "top": winner(trial)}
        if (
            text
            and (balanced := balanced_trial.predict(catalog, features, text)) in current
        ):
            result["balanced"] = {
                "version": balanced_trial.VERSION,
                "top": balanced,
                "zh": features.get("language") == "zh",
            }
        if (
            text
            and rank_body
            and (
                signature := signature_trial.predict(catalog, features, text, rank_body)
            )
            in current
        ):
            result["signature"] = {
                "version": signature_trial.VERSION,
                "top": signature,
                "zh": features.get("language") == "zh",
            }
        candidate = codex_calibration.predict(catalog, features.get("catalog_evidence"))
        if candidate in current:
            result["calibration"] = {
                "version": codex_calibration.VERSION,
                "top": candidate,
            }
        separation_flags = separation(
            artifact, features.get("catalog_evidence"), current
        )
        from .catalog_scope import text_reason

        if reason := text_reason(catalog, features, current, separation_flags["weak"]):
            result["text_scope"] = reason
        if (
            probe_scope
            and (features.get("catalog_evidence") or {}).get("ranking")
            == UNIFORM_RANKING
        ):
            settings, requests, exclusions = probe_scope
            if recent := probe_context.preview(
                db,
                settings,
                start,
                epoch,
                {**meta, **exclusions},
                requests,
                current,
                separation_flags["weak"],
            ):
                result["recent"] = {**recent, "zh": features.get("language") == "zh"}
        return {
            **result,
            "top": ordered[:3],
            "alt": alternate,
            "turns": turns,
            "weak_version": SEPARATION_VERSION,
            **separation_flags,
        }
    except _INVALID:
        # Optional audit data must never block capture.
        return None


def _paired_choices(catalog, evidence, top):
    """Only split scores that reproduce the original, complete two-channel ranking."""
    if (
        not isinstance(evidence, dict)
        or evidence.get("ranking") != UNIFORM_RANKING
        or "reader" in evidence
    ):
        return None
    try:
        mixed = catalog_mix(catalog, evidence)
        # catalog_mix validates the version and both vectors against this
        # catalog. A paired count needs no model-specific calibration.
        if not mixed or not 0 < mixed[1] < 1:
            return None
        labels = catalog["labels"]

        def order(values):
            return sorted(zip(labels, values, strict=True), key=lambda p: (-p[1], p[0]))

        if [k for k, _ in order(mixed[0])[:3]] != top:
            return None
        return order(evidence["values"])[0][0], order(evidence["auxiliary"])[0][0]
    except _INVALID:
        return None


def _summarize(rows, labels, *, catalog=None):
    counts = Counter(
        dict.fromkeys(
            (
                "total",
                "excluded",
                "missing",
                "unscored",
                "n",
                "hits",
                "top3",
                "weak",
                "weak_hits",
                "alt_hits",
                "pooled",
                "preview_n",
                "preview_hits",
                "preview_changed",
                "preview_final_hits",
            ),
            0,
        )
    )
    groups = {}
    lengths = {}
    channels = {}
    mismatches = {}
    calibration = {"n": 0, "hits": 0, "base_hits": 0, "gained": 0, "lost": 0}
    short_context = {**calibration, "used": 0}
    zh_offset = {}
    balanced = {}
    bounded = {}
    signature = {}
    recent = {}
    threads = set()
    for thread, review, packed in rows:
        counts["total"] += 1
        (
            check,
            receipt,
            header,
            collision,
            fp_conflict,
            mixed,
            reroute,
            error,
            conflicts,
            reports,
            preview,
            tokens,
            *detail,
        ) = json.loads(packed)
        if (
            review == "quarantined"
            or any((collision, fp_conflict, mixed, reroute, error, conflicts, reports))
            or (header and receipt and header != receipt)
        ):
            counts["excluded"] += 1
            continue
        if not receipt:
            counts["missing"] += 1
            continue
        top = check.get("top")
        if (
            receipt not in labels
            or not isinstance(top, list)
            or len(top) != 3
            or len(set(top)) != 3
            or not set(top) <= labels
            or check.get("alt") not in labels
            or check.get("turns") not in (1, 2, 3)
            or type(check.get("weak")) is not bool
        ):
            counts["unscored"] += 1
            continue
        hit = top[0] == receipt
        if catalog and len(detail) == 4:
            evidence, language, assisted, branched = detail
            choices = _paired_choices(catalog, evidence, top)
            if choices:
                primary, auxiliary = choices
                bands = ["all"]
                if (
                    language == "zh"
                    and type(tokens) is int
                    and 32 <= tokens < 256
                    and not assisted
                    and not branched
                ):
                    bands.append("zh_short")
                if not hit:
                    miss = mismatches.setdefault((receipt, top[0]), Counter())
                    miss["n"] += 1
                    miss["short_n"] += "zh_short" in bands
                    miss["primary"] += primary == top[0]
                    miss["auxiliary"] += auxiliary == top[0]
                    miss["both"] += primary == auxiliary == top[0]
                for band in bands:
                    paired = channels.setdefault(band, Counter())
                    paired["n"] += 1
                    paired["primary"] += primary == receipt
                    paired["auxiliary"] += auxiliary == receipt
                    paired["combined"] += hit
                    paired["gained"] += hit and primary != receipt
                    paired["lost"] += not hit and primary == receipt
                    paired["both_wrong"] += primary != receipt and auxiliary != receipt
        for key, version, bucket in (
            ("balanced", balanced_trial.VERSION, balanced),
            ("bounded", dynamic_evidence.VERSION, bounded),
            ("signature", signature_trial.VERSION, signature),
            ("recent", probe_context.VERSION, recent),
        ):
            trial = check.get(key)
            if (
                type(tokens) is int
                and tokens >= 32
                and check.get("text_revision") == TEXT_REVISION
                and isinstance(trial, dict)
                and (key != "recent" or trial.get("kind") == "both")
                and trial.get("version") == version
                and isinstance(trial.get("top"), str)
                and trial["top"] in labels
                and type(trial.get("zh")) is bool
            ):
                correct = trial["top"] == receipt
                zh_short = trial["zh"] and tokens < 256
                row = bucket.setdefault(receipt, Counter())
                row["n"] += 1
                row["base_hits"] += hit
                row["hits"] += correct
                row["gained"] += correct and not hit
                row["lost"] += hit and not correct
                row["short_n"] += zh_short
                row["short_base_hits"] += zh_short and hit
                row["short_hits"] += zh_short and correct
                if key == "bounded":
                    row["previous_hits"] += check["alt"] == receipt
                    row["shifts"] += trial.get("shift") is True
        offset = check.get("zh_offset")
        if (
            type(tokens) is int
            and 32 <= tokens < 256
            and check.get("text_revision") == TEXT_REVISION
            and isinstance(offset, dict)
            and offset.get("version") == OFFSET_VERSION
            and isinstance(offset.get("top"), str)
            and offset["top"] in labels
        ):
            # Count unchanged decisions as well, separately for every receipt.
            row = zh_offset.setdefault(receipt, Counter())
            correct = offset["top"] == receipt
            row["n"] += 1
            row["base_hits"] += hit
            row["hits"] += correct
            row["gained"] += correct and not hit
            row["lost"] += hit and not correct
        # Both counts must refer to the same newly captured replies. Never
        # reconstruct the candidate after its label becomes available.
        candidate = check.get("calibration")
        if (
            isinstance(candidate, dict)
            and candidate.get("version") == codex_calibration.VERSION
            and check.get("text_revision") == TEXT_REVISION
            and isinstance(candidate.get("top"), str)
            and candidate["top"] in labels
        ):
            trial_hit = candidate["top"] == receipt
            calibration["n"] += 1
            calibration["hits"] += trial_hit
            calibration["base_hits"] += hit
            calibration["gained"] += trial_hit and not hit
            calibration["lost"] += hit and not trial_hit
        short = check.get("short_context")
        if (
            type(tokens) is int
            and 32 <= tokens < 256
            and isinstance(short, dict)
            and check.get("text_revision") == TEXT_REVISION
            and short.get("version") == SHORT_VERSION
            and type(short.get("used")) is bool
            and isinstance(short.get("top"), str)
            and short["top"] in labels
            and (short["used"] or short["top"] == top[0])
        ):
            matched = short["top"] == receipt
            short_context["n"] += 1
            short_context["used"] += short["used"]
            short_context["hits"] += matched
            short_context["base_hits"] += hit
            short_context["gained"] += matched and not hit
            short_context["lost"] += hit and not matched
        threads.add(thread)
        group = groups.setdefault(receipt, Counter())
        for bucket in (counts, group):
            bucket["n"] += 1
            bucket["hits"] += hit
            bucket["alt_hits"] += check["alt"] == receipt
            bucket["weak"] += check["weak"]
        counts["top3"] += receipt in top
        counts["weak_hits"] += hit and check["weak"]
        counts["pooled"] += check["turns"] > 1
        # Use the original local estimate, never a later read of the answer.
        if type(tokens) is int and tokens >= 32:
            band = "short" if tokens < 256 else "medium" if tokens < 512 else "long"
            segment = lengths.setdefault(band, {"n": 0, "hits": 0})
            segment["n"] += 1
            segment["hits"] += hit
        if preview in labels:
            counts["preview_n"] += 1
            counts["preview_hits"] += preview == receipt
            counts["preview_changed"] += preview != top[0]
            counts["preview_final_hits"] += hit
    if mismatches:
        # Bounded diagnostics only. No individual id, timestamp or score vector.
        channels["confusions"] = [
            {"reported": k[0], "first": k[1], **v}
            for k, v in sorted(
                mismatches.items(), key=lambda pair: (-pair[1]["n"], pair[0])
            )[:2]
        ]
    return {
        **counts,
        "channels": channels,
        "version": VERSION,
        "threads": len(threads),
        "calibration": calibration,
        "short_context": short_context,
        "bounded": [
            {"model": k, **v}
            for k, v in sorted(bounded.items(), key=lambda p: (-p[1]["n"], p[0]))
        ],
        "balanced": [
            {"model": k, **v}
            for k, v in sorted(balanced.items(), key=lambda p: (-p[1]["n"], p[0]))
        ],
        "recent": [
            {"model": k, **v}
            for k, v in sorted(recent.items(), key=lambda p: (-p[1]["n"], p[0]))
        ],
        "signature": [
            {"model": k, **v}
            for k, v in sorted(signature.items(), key=lambda p: (-p[1]["n"], p[0]))
        ],
        "zh_offset": [
            {"model": k, **v}
            for k, v in sorted(zh_offset.items(), key=lambda p: (-p[1]["n"], p[0]))
        ],
        "models": len(groups),
        "lengths": [
            {"band": band, **lengths[band]}
            for band in ("short", "medium", "long")
            if band in lengths
        ],
        "rows": [
            {"model": k, **v}
            for k, v in sorted(groups.items(), key=lambda p: (-p[1]["n"], p[0]))
        ],
    }


def audit(store):
    """Use frozen predictions only. Include missing receipts in coverage."""
    try:
        with store.db() as db:
            if not _enabled(SimpleNamespace(db=db, settings=store.settings(db))):
                return None
            _, artifact = _load_snapshot(
                store.root / "references" / "reply-controls-v1.json"
            )
            cat = artifact["ensemble"]["catalog"]
            if not cat.get("auxiliary"):
                return None
            rows = db.execute(
                f"""SELECT r.conversation_id,r.review,json_extract(r.record,
                '$.text_check','$.response_model','$.response_header_model','$.routing_conflict',
                '$.fingerprint_conflict','$.metadata.mixed_configuration','$.metadata.reroute_count',
                '$.metadata.error_code','$.conflicts','$.reported_models','$.caption_models[0].name',
                '$.features.usable_tokens','$.features.catalog_evidence','$.features.language',
                '$.metadata.assisted','$.metadata.branched_history')
                FROM replies r WHERE {TRUSTED}
                AND json_extract(r.record,'$.text_check.version')=?
                AND json_extract(r.record,'$.text_check.catalog')=?
                ORDER BY r.observed_at DESC,r.id DESC LIMIT ?""",
                (VERSION, cat["id"], _LIMIT),
            )
            stats = _summarize(rows, set(cat["labels"]), catalog=cat)
            if not store.settings(db).get("probe_context_enabled"):
                stats.pop("recent")
            if cat.get("id") != codex_calibration.REFERENCE:
                stats.pop("calibration")
            return stats
    except _INVALID:
        return None
