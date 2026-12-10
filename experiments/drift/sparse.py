"""Offline-only comparison of cold start and changing input length mixtures."""

import argparse
import json
import random
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path

from threadpoolctl import threadpool_limits

from .routing import (
    END,
    RECOVERY,
    ROOT,
    SWITCH,
    fit,
    load,
    paired_predictions,
    summarize,
    trial,
)

PSEUDO = 8


def mid_count(reference, x):
    return (bisect_left(reference, x) + bisect_right(reference, x)) / 2


class Conditional:
    """Estimate per-direction margin quantiles using calibration answers only."""

    def __init__(self, groups):
        self.tables = defaultdict(list)
        self.n = 0
        for group in groups:
            for anchor, (_, condition, prediction, band) in group.items():
                if prediction.get("reason") not in {
                    "unique_supported_candidate",
                    "ambiguous_candidates",
                }:
                    continue
                self.n += 1
                probs = prediction["probabilities"]
                for name, p in probs.items():
                    if name != anchor:
                        for key in (band, None):
                            self.tables[anchor, name, condition, key].append(
                                p - probs[anchor]
                            )
        for values in self.tables.values():
            values.sort()

    def for_group(self, anchor, condition, band):
        def transform(margins):
            out = {}
            for name, x in margins.items():
                pooled = self.tables.get((anchor, name, condition, None), ())
                local = self.tables.get((anchor, name, condition, band), ())
                # Back off to pooled ranks, or a fixed monotone map in unseen strata.
                prior = (
                    (mid_count(pooled, x) + 0.5) / (len(pooled) + 1)
                    if pooled
                    else (x + 1) / 2
                )
                out[name] = (mid_count(local, x) + PSEUDO * prior) / (
                    len(local) + PSEUDO
                )
            return out

        return transform


def reordered(rows, label, reverse):
    # Extreme contrast using only input width, never scoring or filtering answers.
    ordered = sorted(rows, key=lambda group: group[label][3], reverse=reverse)
    count = END - SWITCH
    return ordered[:SWITCH] + ordered[-count:] + ordered[SWITCH:-count]


def run(path, repeats=100, seed=4381):
    parts, digest, manifest = load(path)
    with threadpool_limits(limits=1):
        model = fit(parts)
        calibration = paired_predictions(model, parts["calibration"])
        pool = paired_predictions(model, parts["test"])
    transform = Conditional(calibration)
    rng = random.Random(seed)
    schedules = [rng.sample(pool, RECOVERY) for _ in range(repeats)]
    panels = {"random": schedules}
    for descending, name in ((False, "short_to_long"), (True, "long_to_short")):
        panels[name] = [reordered(s, model.labels[0], descending) for s in schedules]
    report = {
        "scope": "Exploratory paired public replay. Only the strict detector is enabled online. Schedules reuse prompts.",
        "seed": seed,
        "repeats": repeats,
        "input_sha256": digest,
        "split_sha256": manifest,
        "pseudocount": PSEUDO,
        "calibration_families": len(calibration),
        "eligible_calibration_rows": transform.n,
        "test_families": len(pool),
        "panels": {},
    }
    for name, orders in panels.items():
        panel = {}
        for mode, strict, adjust in (
            ("strict", True, None),
            ("pooled", False, None),
            ("conditional", False, transform),
        ):
            stable = [
                trial(s, a, a, "stable", strict, adjust)
                for s in orders
                for a in model.labels
            ]
            shifted = [
                trial(s, a, b, "switch", strict, adjust)
                for s in orders
                for a in model.labels
                for b in model.labels
                if a != b
            ]
            panel[mode] = {
                "stable": summarize(stable, False),
                "switch": summarize(shifted, True),
            }
        report["panels"][name] = panel
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, default=ROOT.parent / "ml/private/style.jsonl"
    )
    parser.add_argument("--repeats", type=int, default=100)
    parser.add_argument("--output", type=Path, default=ROOT / "sparse.json")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    report = run(args.input, args.repeats)
    args.output.write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    for name, panel in report["panels"].items():
        for mode, result in panel.items():
            switch = result["switch"]
            print(
                name,
                mode,
                result["stable"]["ever_alerted"],
                switch["confirmed_in_change"],
                switch["correct_candidate"],
                switch["median_delay"],
            )
