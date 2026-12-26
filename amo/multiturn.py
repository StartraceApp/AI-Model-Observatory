"""Independent Codex calibration and short-window audit. No response labels in ranking."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from functools import lru_cache
from pathlib import Path

from .model_inventory import UNIFORM_RANKING, _shares, catalog_ranking
from .reply_similarity import _load_snapshot, _reference_path
from .trajectory_evidence import trajectory_evidence, trajectory_stability

# The calibration is frozen independently of the base library. Bound to exact
# label order and parameters by the full digest, never projected to an alias.
VERSION = "paired-19-v1"
PROFILE = Path(__file__).with_name("paired19.json")
N = 3


@lru_cache(maxsize=1)
def profile():
    raw = PROFILE.read_bytes().replace(b"\r\n", b"\n").strip()
    if (
        hashlib.sha256(raw).hexdigest()
        != "4781bf2e9833b187f8556c909ef17995e99a0e442a381f0ec8a0851fc6d38ce3"
    ):
        raise ValueError("calibration digest mismatch")
    return json.loads(raw)


def winner(scores):
    return min(scores, key=lambda m: (-scores[m], m))


def distribution(logits):
    peak = max(logits.values())
    weights = {k: math.exp(v - peak) for k, v in logits.items()}
    total = math.fsum(weights.values())
    return {k: v / total for k, v in weights.items()}


def signal(artifact, ev):
    """Also used by the sealed evaluator. Accept only anonymous score vectors."""
    result = _signal_with_channels(artifact, ev)
    return result[0] if result else None


def _signal_with_channels(artifact, ev):
    """Keep the two channel distributions local to the current comparison."""
    cfg = profile()
    cat = artifact["ensemble"]["catalog"]
    if (
        not isinstance(ev, dict)
        or cat.get("id") != cfg["reference"]
        or ev.get("id") != cfg["reference"]
        or len(cat["labels"]) != len(cfg["shift"])
    ):
        return None
    n = len(cat["labels"])
    for key in ("values", "auxiliary"):
        xs = ev.get(key)
        if (
            not isinstance(xs, list)
            or len(xs) != n
            or not all(
                type(x) in (int, float) and math.isfinite(x) and abs(x) <= 1e4
                for x in xs
            )
        ):
            return None
    if ev.get("ranking") != UNIFORM_RANKING and (
        type(ev.get("pair")) not in (int, float) or not math.isfinite(ev["pair"])
    ):
        return None
    full = catalog_ranking(artifact, {"catalog_evidence": ev}, None)
    if not full:
        return None
    main = _shares(cat, {"id": cat["id"], "values": ev["values"]})
    aux = _shares(cat, {"id": cat["id"], "values": ev["auxiliary"]})
    # The same environment correction applies to every reply regardless of
    # expected model, language, receipt, or settings.
    scores = distribution(
        {
            label: (math.log(max(full[label], 1e-12)) - shift) / cfg["temperature"]
            for label, shift in zip(cat["labels"], cfg["shift"], strict=True)
        }
    )
    top = winner(scores)
    size = sum(p >= scores[top] * math.exp(-cfg["gap"]) for p in scores.values())
    # The calibration sample is reused development data. This is a descriptive
    # ambiguity flag, never a probability of correctness or an unknown-model ID.
    agreement = winner(main) == winner(aux) == top
    result = {
        "version": VERSION,
        "scores": scores,
        "top": top,
        "plausible": size,
        "agreement": agreement,
        "weak": not agreement or size != 1,
    }
    return result, main, aux


def aggregate(window):
    """One bounded vote per completed turn, independent of the reported name."""
    if len(window) != N or any(not s or s.get("version") != VERSION for s in window):
        return None
    scores = [s["scores"] for s in window]
    if any(s.keys() != scores[0].keys() for s in scores[1:]):
        return None
    if len({tuple(sorted(s.items())) for s in scores}) != N:
        return None
    logs = []
    for s in scores:
        peak = max(s.values())
        logs.append(
            {k: max(-4.0, math.log(max(1e-12, v) / peak)) for k, v in s.items()}
        )
    pooled = distribution({k: math.fsum(row[k] for row in logs) / N for k in logs[0]})
    best = winner(pooled)
    supporters = sum(winner(s) == best for s in scores)
    return {"top": best, "scores": pooled, "support": supporters}


def review(window, expected):
    """Compare an already computed independent consensus to the declared name.

    Every turn must prefer the alternative. A 4:1 average clipped odds ratio
    and two independent leaders are required. A review is not a routing finding.
    """
    pooled = aggregate(window)
    if not pooled or expected not in pooled["scores"] or pooled["support"] < 2:
        return None
    alt = pooled["top"]
    if alt == expected:
        return None
    differences = [
        max(
            -2.5,
            min(
                2.5,
                math.log(
                    max(1e-12, x["scores"][alt]) / max(1e-12, x["scores"][expected])
                ),
            ),
        )
        for x in window
    ]
    if min(differences) <= 0 or math.fsum(differences) / N < math.log(4):
        return None
    return alt


def _history(db, rid, since):
    # Select the nearest records before applying exclusions, so an invalid
    # predecessor breaks the window. No prompts, outputs, tool arguments,
    # model receipts or free-form fields are read.
    row = db.execute(
        """SELECT conversation_id, observed_at FROM replies WHERE id=?
           AND client='codex' AND source='live' AND phase='final'""",
        (rid,),
    ).fetchone()
    if not row:
        return
    rows = db.execute(
        """SELECT r.id, r.phase, r.review, r.observed_at, r.updated_at,
        json_extract(record,'$.metadata.background_main','$.metadata.rollout_audited',
        '$.metadata.assisted','$.metadata.branched_history','$.metadata.error_code',
        '$.metadata.mixed_configuration','$.metadata.reroute_count','$.routing_conflict',
        '$.fingerprint_conflict','$.timing.started_at','$.family_id','$.training_message',
        '$.features.catalog_evidence','$.metadata.tests_after_change_passed',
        '$.metadata.tests_after_change_failed','$.metadata.configured_model',
        '$.metadata.requested_model_slug','$.features.usable_tokens',
        '$.metadata.tool_environment','$.metadata.rollout_tool_context',
        '$.metadata.rollout_tool_context_mixed','$.text_check.text_revision'),
        (SELECT json_group_array(json_object('name',json_extract(t.value,'$.name'),
           'status',json_extract(t.value,'$.status'))) FROM json_each(record,'$.tools') t
           WHERE t.type='object')
        FROM replies r WHERE r.conversation_id=? AND r.client='codex' AND r.source='live'
        AND r.observed_at<=? ORDER BY r.observed_at DESC, r.id DESC LIMIT 3""",
        (row[0], row[1]),
    )
    seen, before, previous = set(), None, None
    from .monitor_alerts import _instant

    for i, (key, phase, check, _, end, meta, tools) in enumerate(rows):
        if (not i and key != rid) or phase != "final" or check == "quarantined":
            break
        (
            main,
            audited,
            assisted,
            branched,
            error,
            mixed,
            reroute,
            conflict,
            fp,
            start,
            family,
            turn,
            ev,
            passed,
            failed,
            conf,
            req,
            length,
            env,
            context,
            mixed_tools,
            revision,
        ) = json.loads(meta)
        time = _instant(start)
        finish = _instant(end)
        if (
            not main
            or not audited
            or not time
            or not finish
            or time > finish
            or (before and finish >= before)
            or (since and time < since)
            or not family
            or not turn
            or family in seen
            or turn in seen
            or not isinstance(length, int)
            or length < 32
            or error
            or mixed
            or reroute
            or conflict
            or fp
        ):
            break
        if not isinstance(ev, dict):
            break
        boundary = (conf, req, env, context, ev.get("ranking"), revision)
        if previous and previous != boundary:
            break
        if i and (assisted or branched or mixed_tools):
            break
        tools_row = {
            "id": key,
            "tools": json.loads(tools),
            "metadata": {
                "tests_after_change_passed": passed,
                "tests_after_change_failed": failed,
                "tool_environment": env,
                "rollout_tool_context": context,
                "rollout_tool_context_mixed": mixed_tools,
                "assisted": assisted,
                "branched_history": branched,
            },
        }
        yield ev, tools_row
        if assisted or branched or mixed_tools:
            break
        before, previous = time, boundary
        seen.update((family, turn))


def diagnostics(index, rid):
    from .monitor_alerts import _instant
    from .reply_similarity import _enabled

    try:
        if not _enabled(index):
            return None
        path = _reference_path(index)
        if path is None:
            return None
        _, artifact = _load_snapshot(path)
        if (
            not artifact
            or artifact.get("ensemble", {}).get("catalog", {}).get("id")
            != profile()["reference"]
        ):
            return None
        epoch = index.db.execute(
            "SELECT value FROM settings WHERE name='monitor_since'"
        ).fetchone()
        since = _instant(json.loads(epoch[0])) if epoch else None
        if not since:
            return None
        states, tools = [], []
        for ev, row in _history(index.db, rid, since):
            s = signal(artifact, ev)
            if s is None:
                break
            states.append(s)
            tools.append(row)
        if not states:
            return None
        group = aggregate(states)
        current = states[0]
        return {
            "version": VERSION,
            "leader": current["top"],
            "ambiguous": current["weak"],
            "agreement": current["agreement"],
            "plausible": current["plausible"],
            "turns": len(states),
            "consensus": group["top"] if group else None,
            "support": group["support"] if group else None,
            "tools": trajectory_evidence(tools[0]),
            "stability": trajectory_stability(tools[::-1]),
        }
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        sqlite3.Error,
        ArithmeticError,
        AttributeError,
    ):
        return None
