"""Read public historical measurements. No inference endpoints are contacted."""

import hashlib
import json
import statistics
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

REV = "ad2f69295797a5f03e7b480246080d91087d9007"
URL = (
    f"https://raw.githubusercontent.com/timothee-chauvin/token-efficient-change-detection-llm-apis/{REV}/"
    "b3it_demo/data/mistralai2fmistral-7b-instruct-v0.323together/phase_2.json"
)
SHA = "94b7d020ad3ffb297510cf6c29e933fd3ad52ed38338a70b4c255ad2de098ad7"


def _proportions(samples):
    counts = Counter(s[1] for s in samples)
    return {k: v / len(samples) for k, v in counts.items()}


def b3it(path=None):
    if path:
        raw = Path(path).read_bytes()
    else:
        with urllib.request.urlopen(URL, timeout=30) as response:
            raw = response.read(1_000_000)
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("unexpected replay archive digest")
    data = json.loads(raw)
    dates = sorted({d for batches in data.values() for d in batches})
    reference = {
        k: _proportions(b[dates[0]]) for k, b in data.items() if b.get(dates[0])
    }

    def balance(k):
        top = sorted(reference[k].values(), reverse=True)
        return top[1] / top[0] if len(top) > 1 else 0

    selected = sorted(reference, key=balance, reverse=True)[:20]
    series = []
    skipped = 0
    for day in dates[1:]:
        distance = []
        for key in selected:
            samples = data[key].get(day)
            if not samples:
                skipped += 1
                continue
            p, q = reference[key], _proportions(samples)
            distance.append(
                sum(abs(p.get(t, 0) - q.get(t, 0)) for t in p.keys() | q.keys()) / 2
            )
        if distance:
            series.append((day, statistics.mean(distance)))
    streak = 0
    last = -100
    events = []
    for i, (day, value) in enumerate(series):
        # Clamp the upper slice bound during warm-up so future rows cannot leak.
        history = [x for _, x in series[max(0, i - 18) : max(0, i - 4)]]
        if len(history) < 5:
            continue
        unusual = abs(value - statistics.mean(history)) > max(
            0.2, 4 * statistics.stdev(history)
        )
        streak = streak + 1 if unusual else 0
        if streak == 3 and i - last >= 10:
            events.append({"estimated_onset": series[i - 2][0], "confirmed": day})
            last = i
    return {
        "source": URL,
        "sha256": SHA,
        "prompts": len(data),
        "selected": len(selected),
        "reference": dates[0],
        "batches": len(series),
        "skipped_prompt_batches": skipped,
        "events": events,
    }


def alpaca(path, seed=42, trials=160, target=0.05):
    """Controlled label swaps on paired historical outputs with held-out prompts."""
    import numpy as np

    from .study import compare

    labels = [
        "Meta-Llama-3-8B-Instruct",
        "Mistral-7B-Instruct-v0.2",
        "Qwen2-72B-Instruct",
        "gemma-7b-it",
        "Mixtral-8x7B-Instruct-v0.1",
    ]
    fields = [
        "log_chars",
        "type_ratio",
        "entropy",
        "newlines",
        "caps",
        "digits",
        "repeat_2",
        "repeat_3",
        "bold",
        "numbered",
        "heading",
        "connection",
    ]
    pool = defaultdict(lambda: defaultdict(dict))
    owners = {}
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for line in source:
            digest.update(line)
            row = json.loads(line)
            if row.get("prefix_tokens") is not None or row["split"] == "validation":
                continue
            key = row["family_id"]
            split = row["split"]
            if owners.setdefault(key, split) != split:
                raise ValueError("family spans splits")
            values = row["features"]["behavior"]
            pool[split][row["conversation_id"]][row["label"]] = [
                values[k] for k in fields
            ]

    def paired(split):
        return np.array(
            [
                [by_model[m] for m in labels]
                for by_model in pool[split].values()
                if all(m in by_model for m in labels)
            ]
        )

    ref, cal, test = (paired(s) for s in ("train", "calibration", "test"))
    length, onset = 32, 12
    if min(map(len, (ref, cal, test))) < length:
        raise ValueError("need at least 32 complete paired prompts per split")
    rng = np.random.default_rng(seed)

    def sample(x, n):
        return x[
            np.stack([rng.choice(len(x), size=length, replace=False) for _ in range(n)])
        ]

    calibration = sample(cal, max(200, trials))[:, :, 0]
    matched = sample(test, trials)
    stable = matched[:, :, 0]
    scenarios = {"same_label": (stable, None)}
    for idx, label in enumerate(labels[1:], 1):
        changed = stable.copy()
        changed[:, onset:] = matched[:, onset:, idx]
        scenarios[label] = (changed, onset)
    return {
        "source": "Stanford AlpacaEval historical outputs, resampled paired prompts",
        "input_sha256": digest.hexdigest(),
        "baseline_label": labels[0],
        "features": fields,
        "seed": seed,
        "target_block_fpr": target,
        "horizon": length,
        "change_index": onset,
        "calibration_trials": len(calibration),
        "unique_prompts": {
            "train": len(ref),
            "calibration": len(cal),
            "test": len(test),
        },
        "methods": compare(ref[:, 0], calibration, scenarios, seed, target),
    }
