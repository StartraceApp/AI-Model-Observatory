"""Independent catalogue coverage for display. No ranking or alert side effects."""

import math
import re
from functools import lru_cache

from . import model_inventory
from .reply_evidence import MODEL_IDENTIFIER

# A low share alone is common for known replies. Require poor agreement with
# *every* frozen score profile as well. Both checks use the existing 34 columns.
MAX_SHARE = 0.11
MAX_COSINE = 0.60
CAPTIONS = {
    "unlisted_receipt": "终稿型号未收录，可能是新模型",
    "unlisted_step": "步骤型号未收录，待终稿确认",
    "unlisted_target": "目标型号未收录，实际型号待核",
    "unsupported": "该型号暂无文字参考",
    "atypical": "指纹偏离参考，可能是库外模型",
    "ambiguous": "指纹待定",
}

# Only read the necessary receipt fields for a timeline page. These are
# trusted record paths, never request parameters. Nested keys are unique.
RECEIPT_PATHS = (
    "response_model",
    "response_header_model",
    "reported_model",
    "reported_models",
    "routing_conflict",
    "fingerprint_conflict",
    "metadata.mixed_configuration",
    "metadata.reroute_count",
    "metadata.error_code",
    "conflicts",
    "requested_models",
    "metadata.configured_model",
    "metadata.selected_model",
    "metadata.requested_model_slug",
)


def _direction(values):
    center = math.fsum(values) / len(values)
    centered = tuple(v - center for v in values)
    length = math.hypot(*centered)
    if length <= 1e-9:
        return None
    return tuple(v / length for v in centered)


@lru_cache(maxsize=1)
def _directions():
    # Only anonymous population averages are cached. Centering cancels the
    # class-relative origin used by the existing paired reference.
    from .probe_screen import reference

    return tuple(_direction(row) for row in reference()[1])


def text_reason(catalog, features, shares, weak):
    """Return a cautious display hint from the answer alone, or abstain."""
    from .probe_screen import logits

    size = features.get("usable_tokens")
    if (
        weak is not True
        or type(size) is not int
        or not 32 <= size < 256
        or features.get("language") != "zh"
        or not isinstance(shares, dict)
        or len(shares) != 34
    ):
        return None
    try:
        evidence = features.get("catalog_evidence")
        if (
            not isinstance(evidence, dict)
            or "reader" in evidence
            or set(shares) != set(catalog["labels"])
            or not all(type(v) in (float, int) and 0 <= v <= 1 for v in shares.values())
            or not math.isclose(math.fsum(shares.values()), 1, abs_tol=1e-8)
            or max(shares.values()) > MAX_SHARE
        ):
            return None
        values = logits(catalog, evidence, size)
        if not values or not all(math.isfinite(x) and abs(x) < 1e5 for x in values):
            return None
        direction = _direction(values)
        if not direction or max(shares.values()) <= 2 / len(shares):
            return "ambiguous"
        similarity = max(math.sumprod(direction, row) for row in _directions())
        if similarity < MAX_COSINE:
            return "atypical"
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
        ImportError,
        IndexError,
    ):
        # A missing auxiliary reference must not invalidate a measured ranking.
        pass
    return None


def _identifier(info, terminal):
    """Keep the evidence source explicit. A target never implies a receipt."""
    meta = info.get("metadata") or {}
    if not isinstance(meta, dict) or info.get("review") == "quarantined":
        return None
    if any(
        info.get(k) or meta.get(k)
        for k in (
            "routing_conflict",
            "fingerprint_conflict",
            "mixed_configuration",
            "reroute_count",
            "error_code",
            "conflicts",
        )
    ):
        return None
    if terminal and (info.get("response_model") or info.get("response_header_model")):
        name = info.get("response_model") or info.get("response_header_model")
        source = "receipt"
    elif any(
        info.get(k)
        for k in (
            "response_model",
            "response_header_model",
            "reported_model",
            "reported_models",
        )
    ):
        return None
    elif info.get("state") == "active" and info.get("step_model"):
        name = info.get("step_model")
        source = "step"
    elif (terminal or info.get("state") == "active") and not info.get("step_model"):
        requested = info.get("requested_models") or []
        if not isinstance(requested, list) or len(requested) > 1:
            return None
        targets = [
            *requested,
            info.get("configured_model"),
            meta.get("configured_model"),
            info.get("requested_model_slug"),
            meta.get("requested_model_slug"),
            info.get("selected_model"),
            meta.get("selected_model"),
        ]
        if any(k is not None and not isinstance(k, str) for k in targets):
            return None
        present = {k.casefold() for k in targets if k}
        if len(present) != 1:
            return None
        name = present.pop()
        source = "target"
    else:
        return None
    if not isinstance(name, str) or not re.fullmatch(MODEL_IDENTIFIER, name):
        return None
    reports = info.get("reported_models") or []
    if not isinstance(reports, list) or len(reports) > 1:
        return None
    for other in (
        info.get("response_header_model"),
        info.get("reported_model"),
        *reports,
    ):
        if other and (
            not isinstance(other, str) or other.casefold() != name.casefold()
        ):
            return None
    return source, name.casefold()


def _coverage(catalog, source, name):
    """Do not guess alias mappings from a date or a family-name prefix."""
    labels = catalog.get("labels")
    rows = catalog.get("models")
    if not (isinstance(labels, list) and labels and isinstance(rows, list) and rows):
        return None
    supported = {k.casefold() for k in labels}
    if name in supported:
        return None
    entries = {m["id"].casefold(): m for m in rows}
    if len(entries) != len(rows) or not supported <= entries.keys():
        return None
    if name in entries:
        row = entries[name]
        if (
            row.get("state") == "alias"
            and (row.get("canonical") or "").casefold() in supported
        ):
            return None
        return "unsupported" if source == "receipt" else None
    return "unlisted_" + source


def annotate(root, info, match, *, receipts, terminal):
    """Combine evidence only after text scoring has completed."""
    info.pop("catalog_scope", None)
    reason = (match or {}).get("text_scope")
    if reason not in ("atypical", "ambiguous"):
        reason = None
    if receipts:
        try:
            observation = _identifier(info, terminal)
            scores = (match or {}).get("catalog_shares")
            if observation and not (scores and observation[1] in scores):
                catalog = model_inventory._catalog(root)
                if not scores or scores.keys() == set(catalog.get("labels", ())):
                    reason = _coverage(catalog, *observation) or reason
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RecursionError,
        ):
            pass
    if reason:
        info["catalog_scope"] = {"reason": reason}


def caption(info):
    return CAPTIONS.get((info.get("catalog_scope") or {}).get("reason"))
