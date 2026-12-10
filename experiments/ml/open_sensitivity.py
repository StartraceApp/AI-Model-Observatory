"""Post-hoc sensitivity on already viewed panels. No positive naming or publishing."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
from scipy.special import logsumexp
from sklearn.ensemble import HistGradientBoostingClassifier
from threadpoolctl import threadpool_limits

from amo.ml.model import Attribution
from amo.ml.novelty import NoveltyRank
from experiments.ml.open_next import (
    KNOWN,
    PRIMARY,
    ROOT,
    SEED,
    WIDTHS,
    blocks,
    datasets,
    fit,
    rate,
    verify,
)

ALPHAS = (0.01, 0.05, 0.10)
INNER_GROUPS = 52


def scorers(fitting):
    base = fit(fitting)
    features = Attribution("A", None, list(KNOWN), 0.05, 32)
    known = [r for r in fitting if r["label"] in KNOWN]
    features.fit_features(known, np.array([KNOWN.index(r["label"]) for r in known]))
    binary = HistGradientBoostingClassifier(
        max_iter=80,
        max_leaf_nodes=12,
        l2_regularization=2,
        early_stopping=False,
        random_state=SEED,
    )
    binary.fit(
        features.transform(fitting), [int(r["label"] not in KNOWN) for r in fitting]
    )

    def score(rows):
        values = base(rows)
        values["binary_proxy"] = binary.decision_function(features.transform(rows))[
            :, None
        ]
        # Each component is proxy logit minus one known logit.
        values["pooled_proxy"] = -logsumexp(-values[PRIMARY], axis=1, keepdims=True)
        return values

    return score


def grouped(rows, values, width, start=0, stop=None):
    # The frozen loader uses the same complete, ordered prompt grid for every
    # source. Check it before using within-source ordinal as a paired group ID.
    sources = list(dict.fromkeys(r["label"] for r in rows))
    if [r["label"] for r in rows] != sources * (len(rows) // len(sources)):
        raise ValueError("incomplete or reordered paired panel")
    out = []
    labels = []
    groups = []
    lengths = []
    for i, label in enumerate(sources):
        x = blocks(values[i :: len(sources)][start:stop], width)
        length = np.asarray(
            [
                r["features"]["usable_tokens"]
                for r in rows[i :: len(sources)][start:stop]
            ]
        )
        out.extend(x)
        lengths.extend(blocks(length, width) * width)
        labels.extend([label] * len(x))
        groups.extend(start + width * np.arange(len(x)))
    return np.asarray(out), np.asarray(labels), groups, np.asarray(lengths)


def summary(detector, panel, alpha):
    x, labels, _, lengths = panel
    eligible = lengths >= 32
    flags = detector.flag(x, alpha) & eligible
    by_source = {}
    fpr = []
    tpr = []
    for label in sorted(set(labels.tolist())):
        mask = labels == label
        n = int(mask.sum())
        stat = rate(flags[mask].sum(), n)
        known = label in KNOWN
        (fpr if known else tpr).append(stat["rate"])
        by_source[label] = {
            "known": known,
            "eligible": int(eligible[mask].sum()),
            "flagged": stat,
        }
    return {
        "mean_false_unknown": float(np.mean(fpr)),
        "worst_false_unknown": max(fpr),
        "mean_unknown_recall": float(np.mean(tpr)),
        "worst_unknown_recall": min(tpr),
        "by_source": by_source,
    }


def trial(panels, values, method, width):
    cal = panels["cal"]
    inner = grouped(cal, values["cal"], width, stop=INNER_GROUPS)[:3]
    outer = grouped(cal, values["cal"], width, start=INNER_GROUPS)[:3]
    detector = NoveltyRank.fit(KNOWN, inner, outer, method)
    audit = {k: grouped(panels[k], values[k], width) for k in ("alpaca", "arena")}
    return {
        "inner_per_class": len(set(inner[2])),
        "outer_per_class": len(set(outer[2])),
        "minimum_p": detector.minimum_p,
        "targets": {
            str(a): (
                {k: summary(detector, panel, a) for k, panel in audit.items()}
                if a >= detector.minimum_p
                else {"unattainable": True}
            )
            for a in ALPHAS
        },
    }


def main():
    os.environ.pop("AMO_ENCODER_DIR", None)
    os.environ["AMO_MODEL_ALIASES"] = "Yi,01.AI,Meta AI,Together AI"
    panels, counts = datasets(verify(False))
    score = scorers(panels["fit"])
    values = {k: score(v) for k, v in panels.items() if k != "fit"}
    results = {}
    for name in values["cal"]:
        for method in (
            ("direct",) if values["cal"][name].shape[1] == 1 else ("rank", "smooth")
        ):
            results[name + "/" + method] = {
                str(w): trial(
                    panels, {k: v[name] for k, v in values.items()}, method, w
                )
                for w in WIDTHS
            }
    files = [
        Path(__file__),
        ROOT / "open_next.py",
        ROOT / "open-next-sources.json",
        ROOT.parents[1] / "amo/ml/novelty.py",
    ]
    report = {
        "scope": "Post-hoc exploration on previously inspected panels. No independent acceptance, no model publication, no positive known identification. All unflagged blocks abstain. Intervals are pointwise only.",
        "alpha_unit": "one eligible or short block, within each known source, per detector and width, under exchangeability. Short blocks cannot flag and stay in denominators.",
        "counts": counts,
        "sha256_lf": {
            p.name: hashlib.sha256(p.read_text(encoding="utf8").encode()).hexdigest()
            for p in files
        },
        "trials": results,
    }
    (ROOT / "open-sensitivity-report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        main()
