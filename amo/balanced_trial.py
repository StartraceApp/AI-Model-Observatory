"""Prospective full-catalog check only. Never feeds the caption or alerts.

The second classifier is fitted on synthetic controls reweighted across
length/language strata. Only its single winning label leaves this module.
"""

from __future__ import annotations

import hashlib
import io
import math
from functools import lru_cache
from pathlib import Path

from .codex_calibration import REFERENCE
from .model_inventory import UNIFORM_RANKING, catalog_mix
from .reply_terms import term_counts

PACK = Path(__file__).with_name("balanced22.npz")
SHA256 = "c91ac9e89bb2eb94a70eb9096ef7fc912f23b69b953ce36086aaa8a4d7fcb3c4"
VERSION = "balanced-34-" + SHA256[:16]


@lru_cache(maxsize=1)
def _parameters():
    import numpy as np

    if PACK.is_symlink() or PACK.stat().st_size != 6_884_153:
        raise ValueError("invalid trial pack")
    raw = PACK.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("changed trial pack")
    with np.load(io.BytesIO(raw), allow_pickle=False) as f:
        p = {k: f[k] for k in f.files}
    p["labels"] = p["labels"].tolist()
    p["cols"] = p["cols"].tolist()
    p["keys"] = {format(int(v), "016x"): i for i, v in enumerate(p["keys"])}
    return p


def _scores(catalog, ev, counts, behavior, language, size):
    """Reproduce the locked training transformation for one feature row."""
    import numpy as np

    if (
        catalog.get("id") != REFERENCE
        or ev.get("ranking") != UNIFORM_RANKING
        or type(size) is not int
        or size < 32
        or language not in ("zh", "mixed", "en")
    ):
        return None
    mixed = catalog_mix(catalog, ev)
    if not mixed or not mixed[1] or mixed[2]:
        return None
    p = _parameters()
    if p["labels"] != catalog["labels"]:
        return None
    group = {"zh": 0, "en": 4, "mixed": 8}[language]
    group += sum(size >= bound for bound in (128, 256, 512))
    shape = np.sqrt([float(behavior.get(k, 0)) for k in p["cols"]])
    shape = np.clip((shape - p["mu"]) / p["sd"], -3, 3) - p["off"][group]
    norm = np.linalg.norm(shape)
    if norm:
        shape /= norm
    keys = p["keys"]
    # Gather only non-zero rows. Avoid constructing the full sparse vocabulary.
    entries = [(keys[k], 1 + math.log(v)) for k, v in counts.items() if k in keys]
    score = p["intercept"].copy()
    if entries:
        idx, tf = zip(*entries)
        ids = list(idx)
        values = p["idf"][ids] * tf
        values /= np.linalg.norm(values)
        score += np.einsum("i,ij->j", values, p["coef"][ids])
    score += 0.42 * np.einsum("i,ij->j", shape, p["coef"][len(keys) :])
    current, extra = p["theta"]
    result = current * np.asarray(mixed[0]) + extra * score
    if np.isfinite(result).all():
        return result
    return None


def predict(catalog, features, text):
    """Restrict inputs to the final answer and its anonymous text channels."""
    try:
        if not text or not isinstance(text, str) or catalog.get("id") != REFERENCE:
            return None
        scores = _scores(
            catalog,
            features.get("catalog_evidence"),
            term_counts(text),
            features["behavior"],
            features["language"],
            features["usable_tokens"],
        )
        if scores is None:
            return None
        labels = catalog["labels"]
        return labels[min(range(len(labels)), key=lambda i: (-scores[i], labels[i]))]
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
        return None
