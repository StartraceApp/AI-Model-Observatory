"""Replay synthetic routing schedules on paired public AlpacaEval answers."""

import argparse
import hashlib
import json
import random
import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from threadpoolctl import threadpool_limits

from amo.drift.routing import FAMILY_ALPHA, HORIZON, REFERENCE, _update
from amo.ml.model import Attribution
from amo.ml.splits import split

ROOT = Path(__file__).resolve().parent
SWITCH = 32
END = 60
RECOVERY = 80
TIMES = [
    (datetime(2000, 1, 1, tzinfo=UTC) + timedelta(minutes=i)).isoformat()
    for i in range(RECOVERY)
]


def load(path):
    digest = hashlib.sha256()
    rows = []
    with path.open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            if row.get("prefix_tokens") is None:
                if row["client"] != "alpaca_eval":
                    raise ValueError(
                        "only the project public AlpacaEval replay is supported"
                    )
                rows.append(row)
    parts, manifest = split(rows)
    return parts, digest.hexdigest(), manifest["manifest_sha256"]


def fit(parts):
    train = parts["train"]
    calibration = parts["calibration"]
    labels = sorted({r["label"] for r in train})

    def y(rows):
        return np.array([labels.index(r["label"]) for r in rows])

    model = Attribution("A", None, labels, 0.05, 32)
    model.algorithm = "logistic"
    model.estimator = LogisticRegression(C=0.2, max_iter=500).fit(
        model.fit_features(train, y(train)), y(train)
    )
    model.full_calibration = model.calibrate(calibration, y(calibration))
    return model


def paired_predictions(model, rows):
    # The common input band is fixed in advance. Match each exact prompt across
    # all schedules. Retain short, ambiguous and unsupported answers in denominators.
    paired = defaultdict(dict)
    for row in rows:
        f = row["features"]
        if not 32 <= f["input_chars"] < 256:
            continue
        key = row["conversation_id"]
        condition = (f["language"], f["task"])
        paired[key][row["label"]] = (
            row["family_id"],
            condition,
            model.predict_one(row),
            int(f["input_chars"]).bit_length(),
        )
    groups = {}
    for key, by_source in sorted(paired.items()):
        if set(by_source) != set(model.labels):
            continue
        # A single prompt per held-out family. Match task/response language per
        # observation rather than dropping a pair based on an alternative's score.
        family = by_source[model.labels[0]][0]
        groups.setdefault(family, by_source)
    return list(groups.values())


def trial(rows, anchor, other, scenario, strict=False, conditional=None):
    states = {}
    hits = []
    recoveries = []
    usable_at_switch = 0
    ready = False
    for i, index in enumerate(rows):
        changed = SWITCH <= i < END
        if scenario == "single":
            changed = i == SWITCH
        if scenario == "mixed":
            changed = changed and i % 2 == 0
        actual = (
            other
            if changed and scenario in {"switch", "single", "mixed", "explicit"}
            else anchor
        )
        reported = actual if scenario == "explicit" else anchor
        family, condition, score, band = index[actual]
        profile = repr(condition)
        if scenario == "condition" and changed:
            profile += ":new-task"
        sample = {
            "profile": profile,
            "condition": str(band) if strict else "broad",
            "stream": family,
            "time": TIMES[i],
            "reported_model": reported,
            "latency_ms": 30000 if scenario == "latency" and changed else 500,
            "explicit_switch": scenario == "explicit" and i in {SWITCH, END},
            "inference": {"model_version": "fixed-public-A", "schemes": {"A": score}},
        }
        transform = (
            conditional.for_group(reported, condition, band) if conditional else None
        )
        state, _, event = _update(
            states.get(profile), sample, margin_transform=transform
        )
        states[profile] = state
        if i == SWITCH - 1:
            cohorts = [c for s in states.values() for c in s["cohorts"].values()]
            usable_at_switch = max((len(c["times"]) for c in cohorts), default=0)
            ready = any(
                len(c["times"]) >= REFERENCE and c["reference_votes"] > REFERENCE // 2
                for c in cohorts
            )
        if event:
            if event["kind"] == "suspected_routing_change":
                hits.append((i, event["candidate"], TIMES.index(event["estimated_at"])))
            elif event["kind"] == "routing_recovered":
                recoveries.append(i)
    return {
        "hits": hits,
        "recoveries": recoveries,
        "reference_filled": usable_at_switch >= REFERENCE,
        "ready": ready,
        "target": other,
    }


def summarize(trials, changed):
    n = len(trials)
    alarms = [t for t in trials if t["hits"]]
    result = {
        "trials": n,
        "reference_filled_by_switch": sum(t["reference_filled"] for t in trials),
        "aligned_reference_by_switch": sum(t["ready"] for t in trials),
        "ever_alerted": len(alarms),
        "alert_fraction": len(alarms) / n,
    }
    if changed:
        early = [t for t in alarms if t["hits"][0][0] < SWITCH]
        hits = [t for t in alarms if SWITCH <= t["hits"][0][0] < END]
        delays = [t["hits"][0][0] - SWITCH for t in hits]
        errors = [abs(t["hits"][0][2] - SWITCH) for t in hits]
        correct = sum(t["hits"][0][1] == t["target"] for t in hits)
        recovered = [i - END + 1 for t in hits for i in t["recoveries"][:1] if i >= END]
        result.update(
            premature=len(early),
            confirmed_in_change=len(hits),
            correct_candidate=correct,
            detected_fraction=len(hits) / n,
            correct_candidate_fraction=correct / n,
            missed_or_late=n - len(early) - len(hits),
            median_delay=statistics.median(delays) if delays else None,
            median_absolute_onset_error=statistics.median(errors) if errors else None,
            p90_delay=float(np.quantile(delays, 0.9)) if delays else None,
            recovered_after_return=len(recovered),
            median_recovery_observations=statistics.median(recovered)
            if recovered
            else None,
        )
    return result


def strict_panel(pool, labels, rng, repeats, length):
    schedules = [rng.sample(pool, length) for _ in range(repeats)]
    stable = [trial(s, a, a, "stable", True) for s in schedules for a in labels]
    switches = [
        trial(s, a, b, "switch", True)
        for s in schedules
        for a in labels
        for b in labels
        if a != b
    ]
    return {
        "families": len(pool),
        "observations_per_trial": length,
        "stable": summarize(stable, False),
        "switch": summarize(switches, True),
    }


def run(path, repeats=100, seed=4381):
    parts, digest, manifest = load(path)
    with threadpool_limits(limits=1):
        model = fit(parts)
        observations = paired_predictions(model, parts["test"])
        pooled = paired_predictions(model, parts["test"] + parts["validation"])
    if len(observations) < RECOVERY:
        raise ValueError("insufficient independent paired prompt families")
    rng = random.Random(seed)
    schedules = [rng.sample(observations, RECOVERY) for _ in range(repeats)]
    scenarios = defaultdict(list)
    by_pair = {}
    for j, anchor in enumerate(model.labels):
        alternate = model.labels[(j + 1) % len(model.labels)]
        for schedule in schedules:
            stable = trial(schedule, anchor, alternate, "stable")
            latency = trial(schedule, anchor, alternate, "latency")
            assert stable == latency
            scenarios["stable"].append(stable)
            scenarios["latency"].append(latency)
            for control in ("condition", "explicit", "single"):
                scenarios[control].append(trial(schedule, anchor, alternate, control))
        for other in model.labels:
            if other == anchor:
                continue
            runs = [trial(s, anchor, other, "switch") for s in schedules]
            by_pair[anchor + " -> " + other] = summarize(runs, True)
            scenarios["switch"].extend(runs)
            scenarios["mixed"].extend(
                trial(s, anchor, other, "mixed") for s in schedules
            )
    counts = Counter()
    for row in observations:
        for _, _, prediction, _ in row.values():
            counts[prediction["reason"]] += 1
    bands = defaultdict(list)
    for row in pooled:
        bands[row[model.labels[0]][3]].append(row)
    strict_test = strict_panel(observations, model.labels, rng, repeats, RECOVERY)
    strict_pooled = {
        str(k): strict_panel(v, model.labels, rng, repeats, END)
        for k, v in sorted(bands.items())
        if len(v) >= END
    }
    return {
        "scope": "Paired historical AlpacaEval text. Label schedules, condition resets and latency are simulated. Episodes reuse test prompts. This is an exploratory replay.",
        "input_sha256": digest,
        "split_sha256": manifest,
        "seed": seed,
        "repeats": repeats,
        "model": "fixed scheme A logistic C=0.2, temperature fitted on independent calibration groups",
        "temperature": model.full_calibration[0],
        "labels": model.labels,
        "training_rows": len(parts["train"]),
        "calibration_rows": len(parts["calibration"]),
        "test_prompt_families": len(observations),
        "response_eligibility": dict(counts),
        "input_characters": [32, 255],
        "reference_size": REFERENCE,
        "monitoring_horizon": HORIZON,
        "profile_alpha": FAMILY_ALPHA,
        "switch_index_zero_based": SWITCH,
        "return_index_zero_based": END,
        "raw_observations_per_trial": RECOVERY,
        "scenarios": {
            k: summarize(v, k in {"switch", "mixed"}) for k, v in scenarios.items()
        },
        "strict_test_by_input_bit_length": strict_test,
        "supplementary_validation_plus_test_single_band_no_return": strict_pooled,
        "ordered_pairs": by_pair,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, default=ROOT.parent / "ml/private/style.jsonl"
    )
    parser.add_argument("--repeats", type=int, default=100)
    parser.add_argument("--output", type=Path, default=ROOT / "routing.json")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    report = run(args.input, args.repeats)
    args.output.write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(report["scenarios"], indent=2))
