"""Read-only diagnostics for a single stored reply and one requested candidate."""

import math
from statistics import quantiles

from .reply_ensemble import METHOD, explain_score
from .reply_similarity import _reference_path, _snapshot_for_reply
from .reply_style import _eligible_panels

# Only measurable, named fields from the actual text classifier. Never use
# configuration, tool counts, latency, or prompt-dependent features as evidence.
TRAITS = (
    "sentence_chars_mean",
    "paragraph_chars_mean",
    "sentence_chars_sd",
    "newlines",
    "space",
    "type_ratio",
    "repeat_2",
    "digits",
    "han",
    "bold",
    "list",
    "numbered",
    "inline_code",
    "code_blocks",
    "log_chars",
)


def _compare(ensemble, features, peers, index):
    if len(peers) < 4:
        return []
    observed = features["behavior"]
    columns = set(ensemble["forest"]["columns"])
    rows = []
    for key in TRAITS:
        if key not in columns:
            continue
        value = observed.get(key)
        values = [peer.get(key) for peer in peers]
        if not all(
            type(v) in (float, int) and math.isfinite(v) and 0 <= v <= 1e7
            for v in [value, *values]
        ):
            continue
        low, middle, high = quantiles(values, n=4, method="inclusive")
        # A shared absence (e.g. no code blocks) is not a distinctive match.
        if low == value == high:
            continue
        row = {
            "key": key,
            "value": value,
            "low": low,
            "median": middle,
            "high": high,
            "similar": low <= value <= high,
        }
        # Single-coordinate sensitivity, not a decomposition. Keep every other
        # value (including any aggregate lexical signal) fixed.
        trial = features | {"behavior": observed | {key: middle}}
        result = explain_score(ensemble, trial, index)
        if result:
            row["at_median"] = result["share"]
        rows.append(row)
    return rows


def explain_match(index, record, requested, *, evidence=None):
    """Match the displayed score first. Never explain a different predictor."""
    if record.get("catalog_shares"):
        from .catalog_explanation import explain_catalog

        return explain_catalog(index, record, requested, evidence)
    match = record.get("reference_match") or {}
    summary = record.get("behavior_summary") or record.get("model_summary") or {}
    if (
        summary.get("source") != "inferred"
        or match.get("pool") != "controlled_reference"
        or match.get("method") != METHOD
    ):
        return None
    try:
        path = _reference_path(index)
        if not path:
            return None
        document, artifact = _snapshot_for_reply(path, record["features"])
        if not artifact or artifact["source_version"] != match["version"]:
            return None
        shares = match["candidate_shares"]
        labels = artifact["labels"]
        if set(shares) != set(labels) or len(labels) < 2:
            return None
        model = requested if requested in shares else summary["models"][0]["name"]
        if model not in shares:
            return None
        i = labels.index(model)
        features = record["features"]
        ensemble = artifact["ensemble"]
        score = explain_score(ensemble, features, i)
        if not score or not math.isclose(score["share"], shares[model], abs_tol=1e-12):
            return None
        # Use precisely the balanced, deduplicated same-language panels used
        # for the reference geometry, excluding incomplete prompt sets.
        lang = features["language"]
        samples = document["samples"]
        # The vocabulary may include API-only controls. Only show structure
        # examples that the fitted reference actually used for this language.
        geometry = artifact.get("domains", {}).get(lang, {}).get("geometry")
        if geometry is not None:
            prompts = {point[1] for point in geometry}
            samples = [s for s in samples if s["prompt_id"] in prompts]
        panels = _eligible_panels(samples, labels).get(lang, [])
        peers = [
            s["features"]["behavior"] for panel in panels for s in panel[model].values()
        ]
        if len(peers) != match["samples_by_config"][model]:
            return None
        return {
            "model": model,
            "language": lang,
            "samples": len(peers),
            "score": score,
            "traits": _compare(ensemble, features, peers, i),
        }
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
        IndexError,
        AttributeError,
    ):
        # Explanations are optional; older records must still open normally.
        return None
