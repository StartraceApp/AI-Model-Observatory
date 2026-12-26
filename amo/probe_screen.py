"""Cheap 34-way screening for a separate synthetic probe. Never an alert or a rank.

Only the declared model selects a null distribution. No model is proposed
as the replacement, and no settings or receipts enter the text classifier.
"""

import hashlib
import io
import math
from functools import lru_cache
from pathlib import Path

from .codex_calibration import REFERENCE
from .model_inventory import UNIFORM_RANKING, catalog_mix

PACK = Path(__file__).with_name("screen34.npz")
SHA256 = "2169b959b5d716bbf6255511e552090e6214ce72fcffa4cb5e92ceb0cf420db6"
VERSION = "probe-screen-v1-" + SHA256[:16]
SIZE = 34
# Global thresholds calibrated on maxima of normal development paths, with
# all answers to the same task held out together. Extra caution at cold start.
LIMITS = (5.0, 3.75, 2.5)


@lru_cache(maxsize=1)
def reference():
    import numpy as np

    if PACK.is_symlink() or PACK.stat().st_size != 26910:
        raise ValueError("invalid probe reference")
    raw = PACK.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("changed probe reference")
    with np.load(io.BytesIO(raw), allow_pickle=False) as bank:
        return tuple(
            bank[key].tolist() for key in ("labels", "offset", "scale", "log_weight")
        )


def logits(catalog, evidence, size):
    """Reconstruct exactly the two channels used to calibrate the screen.

    Optional READER stays in the displayed 34-way ranking. It has no matching
    controls in this independent detector and never changes its trigger.
    """
    if (
        type(size) is not int
        or size < 32
        or not isinstance(evidence, dict)
        or evidence.get("ranking") != UNIFORM_RANKING
        or catalog.get("id") != REFERENCE
        or catalog.get("labels") != reference()[0]
    ):
        return None
    data = {k: v for k, v in evidence.items() if k != "reader"}
    mixed = catalog_mix(catalog, data)
    if mixed and mixed[1] and not mixed[2]:
        return mixed[0]


def signal(labels, target, rows):
    """Return a reason to check, or None. Rows run from oldest to newest.

    Each of 33 alternatives has a positive weight. Clip residuals to limit
    outliers. Repetition only helps the *same* alternative on adjacent turns.
    """
    names, offset, scale, weights = reference()
    if list(labels) != names or target not in names or not 1 <= len(rows) <= 3:
        return None
    i = names.index(target)

    def standardized(row):
        return [
            max(-3.0, min(3.0, (x - row[i] - b) / s))
            for x, b, s in zip(row, offset[i], scale[i], strict=True)
        ]

    if any(
        len(row) != SIZE
        or any(
            type(x) not in (int, float) or not math.isfinite(x) or abs(x) > 1e6
            for x in row
        )
        or min(row) == max(row)
        for row in rows
    ):
        return None
    current = standardized(rows[-1])
    threshold = math.exp(LIMITS[len(rows) - 1])
    if (
        math.fsum(math.exp(w + 2 * z) for w, z in zip(weights[i], current, strict=True))
        > threshold
    ):
        return "sudden"
    if len(rows) > 1:
        previous = standardized(rows[-2])
        if (
            math.fsum(
                math.exp(w + 3 * min(a, b))
                for w, a, b in zip(weights[i], previous, current, strict=True)
            )
            > threshold
        ):
            return "repeated"
    return None
