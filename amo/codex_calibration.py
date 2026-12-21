"""Prospective Codex check, separate from production ranking and alert rules.

Frozen on 13 complete matched API/CLI prompt groups (39 pairs). Remove
the common environment shift per channel, then combine its raw and
within-reply standardized scores. The four weights are shared by all
34 labels. Only the first choice is retained, never a success probability.
"""

import math

from .model_inventory import UNIFORM_RANKING

VERSION = "codex-paired-v1"
REFERENCE = "523cb9c6e64eb02628f053970a9f8901544a428aee5e4d6b37c54b3c7931dcdd"
_WEIGHTS = (0.673331982718, 0.649187330345, 0.050175949277, 0.350702767608)
# Catalog ID binds both the weights of the underlying model and the label order.
_SHIFT = (
    (
        0.014940473936,
        0.174542981219,
        0.169811144315,
        0.268564037542,
        -0.000359928825,
        0.037887206858,
        0.006406353845,
        -0.224807188576,
        -0.173160119551,
        -0.132940576723,
        0.027698134403,
        -0.008361182366,
        -0.194865329826,
        -0.038850431688,
        0.135566697159,
        0.027875740823,
        -0.008286404098,
        0.168260276312,
        0.076018254295,
        -0.231941466347,
        -0.113665945188,
        -0.096976856423,
        -0.032817877904,
        0.060733630046,
        -0.129169919840,
        -0.062117930556,
        0.150536968382,
        -0.041801492535,
        0.105752962426,
        0.071624394208,
        0.191788674631,
        -0.060989586727,
        -0.196455070458,
        0.059559377232,
    ),
    (
        -0.058598091714,
        0.053055835160,
        0.036962102159,
        0.217615743976,
        0.028779625459,
        0.119413166113,
        0.006951913164,
        -0.088844119595,
        -0.071282632563,
        -0.072407724956,
        -0.032035359803,
        -0.073418967688,
        -0.099712333993,
        0.006784457420,
        0.014925060730,
        -0.017750464572,
        -0.001077365036,
        0.012758560048,
        0.012747650305,
        -0.045574032890,
        -0.090224838367,
        -0.013926359951,
        -0.024929055831,
        -0.001427668611,
        -0.032150812054,
        -0.014742845962,
        0.089138068005,
        0.055592015789,
        0.027914074223,
        0.061151280285,
        0.053776977472,
        -0.023217774443,
        -0.021292717348,
        -0.014953364934,
    ),
)


def predict(catalog, evidence):
    """Take only full-catalog scores, before the receipt is joined."""
    if (
        not isinstance(catalog, dict)
        or catalog.get("id") != REFERENCE
        or not isinstance(evidence, dict)
        or evidence.get("id") != REFERENCE
        or evidence.get("ranking") != UNIFORM_RANKING
    ):
        return None
    names = catalog.get("labels")
    count = len(_SHIFT[0])
    if not isinstance(names, list) or len(names) != count:
        return None
    scores = [0.0] * count
    for j, key in enumerate(("values", "auxiliary")):
        values = evidence.get(key)
        if (
            not isinstance(values, list)
            or len(values) != count
            or not all(type(v) in (int, float) and -1e4 <= v <= 1e4 for v in values)
        ):
            return None
        corrected = [v - d for v, d in zip(values, _SHIFT[j], strict=True)]
        mean = math.fsum(corrected) / count
        centered = [v - mean for v in corrected]
        sd = max(0.1, math.sqrt(math.fsum(v * v for v in centered) / count))
        weight = _WEIGHTS[j] + _WEIGHTS[j + 2] / sd
        for i, value in enumerate(centered):
            scores[i] += value * weight
    return names[min(range(count), key=lambda i: (-scores[i], names[i]))]
