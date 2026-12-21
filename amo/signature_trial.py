"""Independent, prospective ranking of all 34 labels from answer scores alone.

Use same-task contrasts and mean similarity per label so a more frequent
training label gets no extra votes. No receipts, session history or model
settings enter the score. Never use this experiment for notifications.
"""

from __future__ import annotations

import hashlib
import io
from functools import lru_cache
from pathlib import Path

from .codex_calibration import REFERENCE
from .model_inventory import UNIFORM_RANKING, catalog_mix

PACK = Path(__file__).with_name("signature34.npz")
SHA256 = "5916f5bf2bd400ddd4ca3acf1ae57ecf9cfdd717eb75b450c665af59ecd5bbfa"
VERSION = "signature-agreement-v2-" + SHA256[:16]


@lru_cache(maxsize=1)
def _parameters():
    import numpy as np

    if PACK.is_symlink() or PACK.stat().st_size != 351_260:
        raise ValueError("invalid signature pack")
    raw = PACK.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("changed signature pack")
    with np.load(io.BytesIO(raw), allow_pickle=False) as archive:
        p = {k: archive[k] for k in archive.files}
    p["labels"] = p["labels"].tolist()
    p["cuts"] = np.cumsum(p["counts"]) - p["counts"]
    return p


def _scores(catalog, ev, size):
    """Frozen mix of length-adjusted neighbors and task-centered discriminants."""
    import numpy as np

    if (
        catalog.get("id") != REFERENCE
        or not isinstance(ev, dict)
        or ev.get("ranking") != UNIFORM_RANKING
        or "reader" in ev
        or type(size) is not int
        or size < 32
    ):
        return None
    mixed = catalog_mix(catalog, ev)
    if not mixed or not mixed[1] or mixed[2]:
        return None
    p = _parameters()
    if p["labels"] != catalog["labels"]:
        return None
    values = np.column_stack((ev["values"], ev["auxiliary"]))
    centered = values - values.mean(0)
    z = (centered / np.maximum(centered.std(0), 0.25)).ravel()
    unit = z / max(np.linalg.norm(z), 0.01)
    cosine = np.einsum("ij,j->i", p["units"], unit)
    affinity = np.exp(6 * (cosine - 0.15 * np.log(size / p["length"]) ** 2))
    neighbors = np.log(np.add.reduceat(affinity, p["cuts"]) / p["counts"])
    adjusted = z - p["trend"][0] - np.log(size / 180) * p["trend"][1]
    contrast = np.einsum("i,ij->j", adjusted, p["W"]) + p["b"]

    def normalized(v):
        v = v - v.max()
        return v - np.log(np.exp(v).sum())

    # Keep the original distribution when the two input channels agree or
    # when the two extra estimators disagree. Never pick a threshold by label.
    base = np.asarray(mixed[0])
    if (
        values[:, 0].argmax() == values[:, 1].argmax()
        or neighbors.argmax() != contrast.argmax()
    ):
        return normalized(base)
    scores = np.logaddexp(
        np.log(0.6) + normalized(np.asarray(mixed[0]) + neighbors),
        np.log(0.4) + normalized(contrast / 3),
    )
    if not np.isfinite(scores).all():
        return None
    if scores.argmax() != contrast.argmax():
        return normalized(base)
    return scores


def predict(catalog, features, text, body):
    """Compute locally at first finalization. Keep only the winner."""
    try:
        if not text or not body or catalog.get("id") != REFERENCE:
            return None
        from .ml.features import _behavior, _language, sanitize, token_ends
        from .rank_text import clean_rank_text
        from .reply_terms import auxiliary_logits, catalog_logits, term_counts

        ev = features["catalog_evidence"]
        size = features["usable_tokens"]
        mixed = catalog_mix(catalog, ev)
        if (
            not mixed
            or not mixed[1]
            or "reader" in ev
            or ev.get("ranking") != UNIFORM_RANKING
            or type(size) is not int
            or size < 32
            or "/#reply/" in body.rstrip().rsplit("\n", 1)[-1]
        ):
            return None
        clean = clean_rank_text(body)
        if clean != sanitize(text):
            size = sum(1 for _ in token_ends(clean))
            language = _language(clean)
            if size < 32 or language == "other":
                return None
            temporary = {
                "language": language,
                "usable_tokens": size,
                "behavior": _behavior(clean, ""),
            }
            counts = term_counts(clean)
            ev = {
                "id": catalog["id"],
                "ranking": UNIFORM_RANKING,
                "values": catalog_logits(catalog, counts, temporary),
                "auxiliary": auxiliary_logits(catalog, counts, temporary),
            }
        scores = _scores(catalog, ev, size)
        if scores is not None:
            labels = catalog["labels"]
            return labels[
                min(range(len(labels)), key=lambda i: (-scores[i], labels[i]))
            ]
    except (
        ArithmeticError,
        AttributeError,
        ImportError,
        IndexError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        RuntimeError,
    ):
        pass
    return None
