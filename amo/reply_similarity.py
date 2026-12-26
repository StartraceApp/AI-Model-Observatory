"""Compare reply structure with earlier, opted-in Codex main-chat observations."""

import hashlib
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import median

from .ml.features import STRUCTURE, VERSION, extract
from .monitor_policy import pause_reason
from .reply_link import reply_id

_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_REFERENCE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}")
_SOURCE_LABEL = re.compile(r"[\w ./+()（）·、@-]{1,96}")
_POOLS = {
    "codex_controlled": "controlled_reference",
    "public_model_responses": "public_reference",
}
_ELIGIBLE = """
    WHERE client='codex' AND source='live' AND phase='final' AND review!='quarantined'
      AND observed_at>=:since AND observed_at<:until AND updated_at<:until
      AND julianday(coalesce(json_extract(record,'$.timing.started_at'),observed_at))>=julianday(:since)
      AND json_type(record,'$.metadata.background_main')='true'
      AND coalesce(json_extract(record,'$.metadata.mixed_configuration'),0)=0
      AND coalesce(json_extract(record,'$.metadata.reroute_count'),0)=0
      AND json_extract(record,'$.metadata.error_code') IS NULL
      AND json_extract(record,'$.features.version')=:version
      AND json_extract(record,'$.features.usable_tokens')>=32
      AND json_type(record,'$.features.behavior')='object'
      AND json_extract(record,'$.features.behavior.sentence_chars_mean')>0
      AND length(json_extract(record,'$.metadata.configured_model')) BETWEEN 1 AND 96
      AND json_extract(record,'$.metadata.configured_model') NOT GLOB '*[^A-Za-z0-9_.-]*'
"""


def _enabled(index):
    return bool(
        index.db
        and index.settings.get("monitor_enabled")
        and index.settings.get("inference_enabled")
        and not pause_reason(index.settings)
    )


def _bounds(index, until):
    if not _enabled(index) or not until or until.tzinfo is None:
        return None
    now = datetime.now(UTC)
    epoch = index.db.execute(
        "SELECT json_extract(value,'$') FROM settings WHERE name='monitor_since'"
    ).fetchone()
    if not epoch or not epoch[0]:
        return None
    since = datetime.fromisoformat(epoch[0]).astimezone(UTC)
    if days := index.settings.get("retention_days"):
        since = max(since, now - timedelta(days=days))
    until = min(now, until.astimezone(UTC))
    if since >= until:
        return None
    return {"since": since.isoformat(), "until": until.isoformat(), "version": VERSION}


def has_history(index):
    """Cheap prompt-hook preflight. The reply's language and task are checked later."""
    try:
        params = _bounds(index, datetime.now(UTC))
        return bool(
            params
            and (
                _reference_path(index) is not None
                or index.db.execute(
                    "SELECT 1 FROM replies INDEXED BY time_idx "
                    + _ELIGIBLE
                    + " ORDER BY observed_at DESC LIMIT 1",
                    params,
                ).fetchone()
            )
        )
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        return False


def _vector(behavior, coordinates):
    if not isinstance(behavior, dict):
        return None
    values = tuple(behavior.get(key) for key in coordinates)
    if not all(
        type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1e7 for v in values
    ):
        return None
    return values if any(values) else None


def _target(features):
    if (
        not isinstance(features, dict)
        or features.get("version") != VERSION
        or type(features.get("usable_tokens")) is not int
        or features["usable_tokens"] < 32
        or features.get("language") not in {"zh", "en", "mixed"}
        or not features.get("task")
    ):
        return None
    return _vector(features.get("behavior"), STRUCTURE)


def _reference_path(index):
    # Resolve the file relative to this particular AMO database, including in tests.
    for _, name, file in index.db.execute("PRAGMA database_list"):
        if name == "main" and file:
            path = Path(file).parent / "references" / "reply-controls-v1.json"
            return path if path.is_file() else None
    return None


def _distance(target, other):
    if other is None or not any(a and b for a, b in zip(target, other)):
        return None
    return math.fsum(
        abs(a - b) / (a + b) if a + b else 0.0 for a, b in zip(target, other)
    ) / len(STRUCTURE)


def _result(distances, count):
    if not distances:
        return None
    closest = min(distances.values())
    labels = sorted(
        label
        for label, distance in distances.items()
        if math.isclose(distance, closest, abs_tol=1e-12, rel_tol=0)
    )
    return {
        "status": "historical_match",
        "label": labels[0] if len(labels) == 1 else None,
        "labels": labels,
        "score": 1 - closest,
        "distance": closest,
        "candidate_similarities": {
            name: 1 - distance for name, distance in distances.items()
        },
        "config_count": len(distances),
        "sample_count": count,
        "dimensions": len(STRUCTURE),
    }


def _balanced_panel(by_prompt):
    """Choose identical prompt coverage across models; avoid ranking disconnected, tied panels."""
    rosters = Counter(
        frozenset(cells) for cells in by_prompt.values() if len(cells) >= 2
    )
    if not rosters:
        return None
    # Include the shared core if incomplete panels contain extra models.
    candidates = set(rosters)
    common = frozenset.intersection(*rosters)
    if len(common) >= 2:
        candidates.add(common)
    panels = {}
    for roster in candidates:
        prompts = sum(n for available, n in rosters.items() if roster <= available)
        panels[roster] = (len(roster) * prompts, len(roster))
    best = max(panels.values())
    strongest = [roster for roster, size in panels.items() if size == best]
    return strongest[0] if len(strongest) == 1 else None


@lru_cache(maxsize=2)
def _read_reference(path, signature):
    # The caller keys immutable snapshots by file identity and nanosecond mtime.
    from .reference_setup import DIGEST, SIZE

    raw = path.read_bytes()
    # The exact release digest authenticates every byte, including the samples
    # and all weights. No second serialization of the 40 MB model on each hook.
    bundled = len(raw) == SIZE and hashlib.sha256(raw).hexdigest() == DIGEST
    if bundled:
        from pydantic_core import from_json

        document = from_json(raw)
    else:
        document = json.loads(raw.decode("utf-8-sig"))
    del raw
    artifact = document.get("style_model") if isinstance(document, dict) else None
    if artifact is not None:
        from .reply_style import artifact_compatible, artifact_matches

        verify = artifact_compatible if bundled else artifact_matches
        if not verify(artifact, document):
            artifact = None
    return document, artifact


def _load_snapshot(path):
    stat = path.stat()
    return _read_reference(
        path, (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    )


def _snapshot_for_reply(path, features):
    """Re-use the corresponding reference for a stored lexical score after an upgrade."""
    current = _load_snapshot(path)
    artifact = current[1]
    evidence = features.get("style_evidence")
    if not artifact or not isinstance(evidence, dict):
        return current
    key = evidence.get("id")
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        return current
    if artifact.get("ensemble", {}).get("terms", {}).get("id") == key:
        return current
    try:
        saved = path.with_name(f"reply-archive-{key}.json")
        if saved.is_symlink() or not saved.is_file():
            return current
        old = _load_snapshot(saved)
        previous = old[1]
        if (
            previous
            # The stored vocabulary key pins the old column order. Adding
            # candidates to a later library must not relabel existing scores.
            and previous["labels"]
            == [label for label in artifact["labels"] if label in previous["labels"]]
            and previous["ensemble"]["terms"]["id"] == key
        ):
            return old
    except (OSError, KeyError, TypeError, ValueError, RecursionError, AttributeError):
        pass
    return current


def add_text_evidence(root, features, text):
    """Optional, bounded live inference. Never store the sequence or its term counts."""
    from .reply_terms import attach_term_scores

    try:
        _, artifact = _load_snapshot(root / "references" / "reply-controls-v1.json")
        attach_term_scores(features, text, artifact)
        if features.get("catalog_evidence"):
            from .reader_runtime import attach

            attach(root, features, text, artifact["ensemble"]["catalog"])
            return artifact["ensemble"]["catalog"]["labels"]
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
    ):
        # A missing or invalid optional model must not prevent capture.
        return


def _reference_match(index, target, language, task, features, *, draft=None, frozen=None):
    path = _reference_path(index)
    if path is None:
        return None
    try:
        document, artifact = _snapshot_for_reply(
            path, features if draft is None else {}
        )
    except (OSError, ValueError, RecursionError):
        return None
    if (
        not isinstance(document, dict)
        or document.get("format") != "amo-reply-controls-v1"
    ):
        return None
    source = document.get("source_kind")
    label, version, samples = (
        document.get(k) for k in ("source_label", "version", "samples")
    )
    if (
        not isinstance(source, str)
        or source not in _POOLS
        or not isinstance(label, str)
        or not _SOURCE_LABEL.fullmatch(label)
        or not isinstance(version, str)
        or not _REFERENCE_MODEL.fullmatch(version)
        or not isinstance(samples, list)
    ):
        return None
    if artifact is not None:
        from .model_inventory import catalog_ranking
        from .reply_style import predict_reference
        from .reply_terms import attach_term_scores

        if draft:
            attach_term_scores(features, draft, artifact)
            if features.get("catalog_evidence"):
                from .reader_runtime import attach

                attach(path.parent.parent, features, draft, artifact["ensemble"]["catalog"])
        learned = predict_reference(artifact, features)
        # Keep legacy conditional scores for the existing warning rules.
        # Both the display and its explanation use the full catalog.
        catalog = catalog_ranking(artifact, features, learned)
        if catalog:
            if learned is None:
                learned = {
                    "pool": _POOLS[source],
                    "method": "catalog_terms",
                    "version": version,
                }
            learned["catalog_shares"] = catalog
            if artifact["ensemble"]["catalog"].get("auxiliary"):
                from .live_audit import separation, unsure, winner

                evidence = features.get("catalog_evidence")
                if frozen is None:
                    learned.update(separation(artifact, evidence, catalog))
                    from .catalog_scope import text_reason

                    reason = text_reason(
                        artifact["ensemble"]["catalog"], features, catalog, learned.get("weak")
                    )
                    if reason:
                        learned["text_scope"] = reason
                elif (
                    isinstance(frozen, dict)
                    and frozen.get("catalog") == artifact["ensemble"]["catalog"].get("id")
                    and type(frozen.get("weak")) is bool
                    and isinstance(frozen.get("top"), list)
                    and frozen["top"][:1] == [winner(catalog)]
                ):
                    # Do not retroactively relabel a saved decision after an upgrade.
                    learned["weak"] = frozen["weak"]
                    if frozen.get("text_scope") in ("atypical", "ambiguous"):
                        learned["text_scope"] = frozen["text_scope"]
                    if frozen["weak"] and frozen.get("tentative") is True:
                        learned["tentative"] = True
                else:
                    learned["weak"] = unsure(artifact, evidence, catalog)
        if learned is not None:
            if artifact.get("ensemble"):
                learned["training_count"] = len(samples)
            return learned
    by_prompt = defaultdict(lambda: defaultdict(dict))
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        f = sample.get("features")
        model, prompt = sample.get("configured_model"), sample.get("prompt_id")
        if (
            not isinstance(f, dict)
            or f.get("version") != VERSION
            or f.get("language") != language
            or not isinstance(f.get("task"), str)
            or not f["task"]
            or type(f.get("usable_tokens")) is not int
            or f["usable_tokens"] < 32
            or not isinstance(model, str)
            or not _REFERENCE_MODEL.fullmatch(model)
            or not isinstance(prompt, str)
            or not 0 < len(prompt) <= 256
        ):
            continue
        vector = _vector(f.get("behavior"), STRUCTURE)
        distance = _distance(target, vector)
        if distance is not None:
            by_prompt[(f["task"], prompt)][model][vector] = distance
    same_task = {key: cells for key, cells in by_prompt.items() if key[0] == task}
    selected = _balanced_panel(same_task)
    scope = "same_task" if selected else "same_language"
    if selected:
        by_prompt = same_task
    else:
        selected = _balanced_panel(by_prompt)
    if not selected:
        return None
    distances, counts, prompts = {}, Counter(), 0
    for cells in by_prompt.values():
        if not selected.issubset(cells):
            continue
        prompts += 1
        for model in selected:
            reps = cells[model]
            # One vote per model/prompt. Repeated runs cannot win by taking many attempts.
            counts[model] += len(reps)
            distances[model] = min(
                distances.get(model, math.inf), median(reps.values())
            )
    return _result(distances, sum(counts.values())) | {
        "pool": _POOLS[source],
        "source_label": label,
        "match_scope": scope,
        "version": version,
        "prompt_count": prompts,
        "available_config_count": len(
            set().union(*(cells.keys() for cells in by_prompt.values()))
        ),
        "comparison_count": len(selected) * prompts,
        "samples_by_config": dict(sorted(counts.items())),
    }


def reference_match(index, features):
    """Score an already authorized, anonymous feature record against the independent reference."""
    try:
        if not _enabled(index):
            return None
        target = _target(features)
        return (
            _reference_match(
                index, target, features["language"], features["task"], features
            )
            if target
            else None
        )
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, OverflowError):
        return None


def historical_match(
    index, thread, turn, snapshot, *, draft=None, record_id=None, warning_features=None
):
    """Return the nearest historical configuration label(s), never an identity probability."""
    if not snapshot or snapshot.get("state") not in {"active", "final"}:
        return None
    if snapshot.get("reported_model") or snapshot.get("reported_models"):
        return None
    if (snapshot.get("prediction") or {}).get("status") == "known":
        return None
    try:
        record_id = record_id or reply_id(index, str(thread), str(turn))
    except (TypeError, ValueError, AttributeError):
        return None
    return _score(index, record_id, snapshot, draft, warning_features)


def match_stored(index, record_id):
    """Use the same comparison for a paired details page, given its reply ID."""
    return _score(index, record_id, {"state": "final"}, None)


def _score(index, record_id, snapshot, draft, warning_features=None):
    try:
        if not _enabled(index):
            return None
        started_at = snapshot.get("started_at")
        frozen = None
        if snapshot["state"] == "final":
            draft = None
            row = index.db.execute(
                """SELECT json_extract(record,'$.features'), json_extract(record,'$.timing.started_at'),
                          json_extract(record,'$.text_check')
                   FROM replies WHERE id=? AND client='codex' AND source='live' AND phase='final'
                     AND json_type(record,'$.metadata.background_main')='true'""",
                (record_id,),
            ).fetchone()
            if not row or not row[0]:
                return None
            features = json.loads(row[0])
            started_at = row[1] or started_at
            frozen = json.loads(row[2]) if row[2] else {}
        elif isinstance(draft, str) and 0 < len(draft) <= 500_000:
            from .schema import reply_body

            draft = reply_body(draft)
            features = extract(draft)
        else:
            return None
        observed_start = datetime.fromisoformat(started_at)
        now = datetime.now(UTC)
        if observed_start.tzinfo is None or observed_start > now:
            return None
        if (
            days := index.settings.get("retention_days")
        ) and observed_start < now - timedelta(days=days):
            return None
        params = _bounds(index, observed_start)
        if not params and snapshot["state"] != "final":
            return None
        target = _target(features)
        if target is None:
            return None
        reference = _reference_match(
            index, target, features["language"], features["task"], features,
            draft=draft, frozen=frozen,
        )
        if reference:
            # Reuse only the two fields needed by this draft's warning check.
            # Keep them out of the returned match and the public snapshot.
            if draft and warning_features is not None and features.get("style_evidence"):
                warning_features.update(
                    usable_tokens=features["usable_tokens"],
                    style_evidence=features["style_evidence"],
                )
            return reference
        if not params:
            return None
        params.update(
            id=record_id, language=features["language"], task=features["task"]
        )
        candidates = index.db.execute(
            """SELECT json_extract(record,'$.metadata.configured_model'),
                      json_extract(record,'$.features.behavior') FROM replies """
            + _ELIGIBLE
            + """
               AND id!=:id AND json_extract(record,'$.features.language')=:language
               AND json_extract(record,'$.features.task')=:task""",
            params,
        )
        distances, counts = {}, Counter()
        for label, encoded in candidates:
            if not isinstance(label, str) or not _MODEL.fullmatch(label):
                continue
            other = _vector(json.loads(encoded), STRUCTURE)
            distance = _distance(target, other)
            if distance is None:
                continue
            distances[label] = min(distances.get(label, math.inf), distance)
            counts[label] += 1
        if not counts:
            return None
        return _result(distances, sum(counts.values())) | {
            "pool": "local_history",
            "source_label": "本机历史回复",
            "samples_by_config": dict(sorted(counts.items())),
        }
    except (
        sqlite3.Error,
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        OverflowError,
    ):
        return None
