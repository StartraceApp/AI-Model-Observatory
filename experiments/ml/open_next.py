"""Fixed, offline open-set study. No learned state is saved or published."""

import argparse
import hashlib
import json
import os
import re
import urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np
import scipy
import sklearn
from scipy.stats import binomtest
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from threadpoolctl import threadpool_limits

from amo.ml import extract, sanitize
from amo.ml.model import Attribution, tail_p
from experiments.ml.alpaca import SOURCES, URL

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "private"
INDEX = ROOT / "open-next-sources.json"
ARENA = "https://raw.githubusercontent.com/Arena-OSS/arena-hard-auto/48e797c1eea94d4307f4fe2af00cc2e21cbfd10f/data/arena-hard-v0.1/"
KNOWN = (*SOURCES[:4], "gpt4_0613")
PROXY = (SOURCES[-1], "vicuna-13b-v1.5", "Qwen1.5-7B-Chat", "gpt-3.5-turbo-1106")
NOVEL = (
    "Meta-Llama-3-70B-Instruct",
    "Mistral-7B-Instruct-v0.3",
    "gemma-2b-it",
    "Yi-34B-Chat",
    "deepseek-llm-67b-chat",
)
TRANSFER = {
    "gpt-4-0613": "gpt4_0613",
    "gpt-4-0314": "gpt-4-0314",
    "gpt-3.5-turbo-0125": "gpt-3.5-turbo-0125",
}
ALPHA = 0.05
SEED = 1729
PRIMARY = "exposure_ratio"
WIDTHS = (1, 5)
# Only one primary method, tested separately by width and panel, must pass every source.
GATES = {
    "false_unknown": ("upper", 0.05),
    "known_coverage": ("lower", 0.50),
    "unknown_recall": ("lower", 0.50),
    "false_accept": ("upper", 0.10),
}
FAMILY_TESTS = len(WIDTHS) * 2 * (len(KNOWN) + len(NOVEL) + len(TRANSFER))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ordered(items):
    return sorted(items, key=lambda v: digest(f"{SEED}/{v}".encode()))


def verify(download):
    info = json.loads(INDEX.read_text(encoding="utf8"))
    if download:
        CACHE.mkdir(exist_ok=True)
    for filename, expected in info["sha256"].items():
        path = CACHE / filename
        if not path.exists() and download:
            url = (
                URL.format(path.stem)
                if path.suffix == ".json"
                else ARENA
                + ("" if filename == "question.jsonl" else "model_answer/")
                + filename
            )
            with urllib.request.urlopen(url, timeout=120) as reader:
                data = reader.read()
            if digest(data) != expected:
                raise ValueError(f"unexpected public file {filename}")
            path.write_bytes(data)
        if digest(path.read_bytes()) != expected:
            raise ValueError(f"checksum mismatch {filename}")
    return info["original_split_family_by_sorted_prompt"]


def lines(name):
    with (CACHE / (name + ".jsonl")).open(encoding="utf8") as stream:
        return [json.loads(line) for line in stream]


def plan(index):
    groups = {}
    for i, (old, g) in enumerate(index):
        if groups.setdefault(g, (old, i))[0] != old:
            raise ValueError("family crosses historical partition")
    fitting = ordered([g for g, (old, _) in groups.items() if old == "train"])
    audit = ordered(
        [g for g, (old, _) in groups.items() if old in ("validation", "calibration")]
    )
    return {
        k: [groups[g][1] for g in ids]
        for k, ids in (
            ("fit", fitting[:280]),
            ("cal", fitting[280:]),
            ("alpaca", audit),
        )
    }


def normalized(text):
    return re.sub(r"\d+", "0", text.casefold())


def arena(old_prompts):
    # One deterministic member per Arena topic cluster. Remove cross-corpus near matches.
    by_cluster = {}
    for q in sorted(lines("question"), key=lambda q: q["uid"]):
        by_cluster.setdefault(q["cluster"], q)
    questions = [by_cluster[k] for k in ordered(by_cluster)]
    encoder = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))
    train = encoder.fit_transform(map(normalized, old_prompts))
    test = encoder.transform(normalized(q["prompt"]) for q in questions)
    overlap = (test @ train.T).max(axis=1).toarray().ravel() >= 0.8
    answers = {}
    for key, label in TRANSFER.items():
        answers[label] = {}
        for row in lines(key):
            msg = row["messages"][-1]
            if row["model"] != key or msg["role"] != "assistant":
                raise ValueError("unexpected Arena record")
            answers[label][row["uid"]] = msg["content"]["answer"]
    return [
        (q["prompt"], {k: v[q["uid"]] for k, v in answers.items()})
        for q, skip in zip(questions, overlap, strict=True)
        if not skip
    ], int(overlap.sum())


def datasets(index):
    if (
        set(KNOWN) & set(PROXY)
        or (set(KNOWN) | set(PROXY)) & set(NOVEL)
        or set(PROXY) & set(TRANSFER.values())
    ):
        raise ValueError("source overlap")
    data = {}
    for label in (*KNOWN, *PROXY, *NOVEL):
        items = json.loads((CACHE / (label + ".json")).read_bytes())
        if any(r["generator"] != label for r in items):
            raise ValueError("unexpected Alpaca generator")
        data[label] = {r["instruction"]: r["output"] for r in items}
    prompts = sorted(data[KNOWN[0]])
    if len(prompts) != len(index) or any(
        set(mapping) != set(prompts) for mapping in data.values()
    ):
        raise ValueError("prompt alignment mismatch")
    raw = {}
    for stage, ids in plan(index).items():
        labels = KNOWN + (
            PROXY if stage == "fit" else NOVEL if stage == "alpaca" else ()
        )
        raw[stage] = [
            (prompts[i], {k: data[k][prompts[i]] for k in labels}) for i in ids
        ]
    raw["arena"], overlap = arena(prompts)
    seen = set()
    panels = {}
    counts = {}
    for stage, groups in raw.items():
        rows = []
        dropped = 0
        for prompt, answers in groups:
            # Keep all sources paired. Later duplicates cannot change earlier panels.
            signatures = {
                s
                for answer in answers.values()
                if (s := re.sub(r"\s+", " ", sanitize(answer).casefold()))
                and len(s) >= 100
            }
            if signatures & seen or not all(answers.values()):
                dropped += 1
                continue
            seen.update(signatures)
            for label, answer in answers.items():
                rows.append({"label": label, "features": extract(answer, prompt)})
        panels[stage] = rows
        counts[stage] = {
            "groups_before_answer_filter": len(groups),
            "removed_duplicate_or_missing": dropped,
            "groups": len(groups) - dropped,
            "responses": len(rows),
            "near_prompt_exclusions": overlap if stage == "arena" else 0,
        }
        print(stage, counts[stage], flush=True)
    return panels, counts


def fit(rows):
    known = [r for r in rows if r["label"] in KNOWN]
    y = np.array([KNOWN.index(r["label"]) for r in known])
    model = Attribution("A", None, list(KNOWN), ALPHA, 32)
    x = model.fit_features(known, y)

    def learner():
        return HistGradientBoostingClassifier(
            max_iter=80,
            max_leaf_nodes=12,
            l2_regularization=2,
            early_stopping=False,
            random_state=SEED,
        )

    closed = learner().fit(x, y)
    exposed = learner().fit(
        model.transform(rows),
        [KNOWN.index(r["label"]) if r["label"] in KNOWN else len(KNOWN) for r in rows],
    )

    def score(observed):
        z = model.transform(observed)
        logits = exposed.decision_function(z)
        return {
            "centroid": np.column_stack(
                [np.linalg.norm(z - center, axis=1) for center in model.centers]
            ),
            "closed_surprisal": -np.log(np.maximum(closed.predict_proba(z), 1e-15)),
            PRIMARY: logits[:, [-1]] - logits[:, :-1],
        }

    return score


def blocks(values, width):
    x = np.asarray(values)
    n = len(x) // width
    if not n:
        raise ValueError("incomplete panel")
    return x[: n * width].reshape((n, width) + x.shape[1:]).mean(axis=1)


def references(rows, scores, width):
    labels = np.array([r["label"] for r in rows])
    if set(labels) != set(KNOWN):
        raise ValueError("only known calibration sources are allowed")
    refs = [
        np.sort(blocks(scores[labels == label, i], width))
        for i, label in enumerate(KNOWN)
    ]
    if any(1 / (len(ref) + 1) > ALPHA for ref in refs):
        raise ValueError("too few independent calibration blocks for alpha")
    return refs


def decisions(refs, values, lengths):
    plausible = np.column_stack(
        [tail_p(ref, values[:, i]) > ALPHA for i, ref in enumerate(refs)]
    )
    counts = plausible.sum(axis=1)
    pred = np.where(
        counts == 0, -1, np.where(counts == 1, plausible.argmax(axis=1), -2)
    )
    return np.where(np.asarray(lengths) >= 32, pred, -2)


def rate(hits, n):
    if n == 0:
        return None
    b = binomtest(int(hits), int(n))
    ci = b.proportion_ci(confidence_level=0.95, method="exact")
    return {
        "hits": int(hits),
        "n": int(n),
        "rate": float(hits / n),
        "ci95": [float(ci.low), float(ci.high)],
    }


def assess(label, pred):
    known = label in KNOWN
    n = len(pred)
    named = int((pred >= 0).sum())
    result = {
        "false_unknown" if known else "unknown_recall": rate((pred == -1).sum(), n),
        "known_coverage" if known else "false_accept": rate(named, n),
        "abstain": rate((pred == -2).sum(), n),
        "decision_coverage": rate((pred != -2).sum(), n),
    }
    if known:
        result["correct_given_named"] = rate((pred == KNOWN.index(label)).sum(), named)
    passed = True
    for key, (side, limit) in GATES.items():
        if key not in result:
            continue
        stat = result[key]
        # Use one-sided Bonferroni exact bounds across primary panels, sources and widths.
        ci = binomtest(
            stat["hits"], n, alternative="less" if side == "upper" else "greater"
        ).proportion_ci(confidence_level=1 - 0.05 / FAMILY_TESTS)
        bound = ci.high if side == "upper" else ci.low
        stat[side + "_simultaneous"] = float(bound)
        passed = passed and (bound <= limit if side == "upper" else bound >= limit)
    return result, bool(passed)


def evaluate(rows, scores, refs, width):
    by_source = {}
    passed = True
    labels = np.array([r["label"] for r in rows])
    lengths = np.array([r["features"]["usable_tokens"] for r in rows])
    for label in sorted(set(labels.tolist())):
        mask = labels == label
        pred = decisions(
            refs, blocks(scores[mask], width), blocks(lengths[mask], width) * width
        )
        by_source[label], ok = assess(label, pred)
        passed = passed and ok
    macro = defaultdict(list)
    for label, stats in by_source.items():
        for key, stat in stats.items():
            if stat and key != "correct_given_named":
                macro[("known/" if label in KNOWN else "unknown/") + key].append(
                    stat["rate"]
                )
    return {
        "passes_bounds": passed,
        "macro_by_source": {k: float(np.mean(v)) for k, v in macro.items()},
        "by_source": by_source,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--download",
        action="store_true",
        help="Fetch only missing pinned public corpus files and exit",
    )
    args = cli.parse_args()
    index = verify(args.download)
    if args.download:
        return
    os.environ.pop("AMO_ENCODER_DIR", None)
    os.environ["AMO_MODEL_ALIASES"] = "Yi,01.AI,Meta AI,Together AI"
    panels, counts = datasets(index)
    score = fit(panels["fit"])
    values = {k: score(v) for k, v in panels.items() if k != "fit"}
    trials = {}
    passed = True
    for method, cal in values["cal"].items():
        trials[method] = {}
        for width in WIDTHS:
            refs = references(panels["cal"], cal, width)
            result = {
                stage: evaluate(panels[stage], values[stage][method], refs, width)
                for stage in ("alpaca", "arena")
            }
            if method == PRIMARY:
                passed = passed and all(r["passes_bounds"] for r in result.values())
            result["calibration_blocks_per_class"] = list(map(len, refs))
            trials[method][str(width)] = result
    report = {
        "research_only": True,
        "published_model": False,
        "primary": PRIMARY,
        "primary_passes_all_bounds": passed,
        "known": KNOWN,
        "proxy_fit_only": PROXY,
        "alpaca_new": NOVEL,
        "arena_mapping": TRANSFER,
        "alpha_per_known_source_per_block": ALPHA,
        "gates": GATES,
        "simultaneous_primary_bounds": FAMILY_TESTS,
        "counts": counts,
        "seed": SEED,
        "versions": {
            "sklearn": sklearn.__version__,
            "numpy": np.__version__,
            "scipy": scipy.__version__,
        },
        "sha256": {
            p.name: digest(p.read_bytes().replace(b"\r\n", b"\n"))
            for p in [
                Path(__file__),
                INDEX,
                ROOT.parents[1] / "amo/ml/features.py",
                ROOT.parents[1] / "amo/ml/model.py",
            ]
        },
        "trials": trials,
    }
    (ROOT / "open-next-report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        main()
