"""Offline regression gate for paired 34-way predictions, never a fitting step.

Run python -m experiments.rank_acceptance panel.json. The file has "labels"
and "rows". Each row has a unique synthetic id, source (api, cli, multi or
local), language of the answer, tokens, truth, old, new, old_weak, new_weak.
Rankings are complete best-first permutations of labels or null for abstention.
Weak includes tentative predictions. Every row counts in the hit denominator.
Only pass frozen, independent evaluation panels. No answer text is needed.
All 34 labels need API examples with scorable old and new rankings.
When supplied, multi-turn and local Chinese shorts are also checked separately.
Track other models being mistaken for the focus trio even on wrong-to-wrong flips.
"""

import argparse
import json
from pathlib import Path

FOCUS = ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra")
SOURCES = ("api", "cli", "multi", "local")


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_names(values):
    return (
        isinstance(values, (list, tuple))
        and len(values) == 34
        and all(map(_name, values))
    )


def _pair(row, labels, seen):
    if not isinstance(row, dict) or not _name(row.get("id")) or row["id"] in seen:
        raise ValueError("Expected a unique non-empty row id")
    seen.add(row["id"])
    if (
        row.get("source") not in SOURCES
        or not _name(row.get("truth"))
        or row["truth"] not in labels
        or not _name(row.get("language"))
        or type(row.get("tokens")) is not int
        or row["tokens"] < 0
    ):
        raise ValueError("Invalid source, reference label, answer language or length")
    result = {}
    for side in ("old", "new"):
        if side not in row or type(row.get(side + "_weak")) is not bool:
            raise ValueError("Both rankings and both uncertainty flags are required")
        rank = row[side]
        if rank is not None and (not _valid_names(rank) or set(rank) != labels):
            raise ValueError(
                "Each ranking must contain all 34 models exactly once or be null"
            )
        hit = rank is not None and rank[0] == row["truth"]
        clear = rank is not None and not row[side + "_weak"]
        result.update(
            {
                side: int(hit),
                side + "_unscored": int(rank is None),
                side + "_clear": int(clear),
                side + "_clear_hits": int(clear and hit),
                side + "_other_as_focus": int(
                    row["truth"] not in FOCUS and rank is not None and rank[0] in FOCUS
                ),
            }
        )
    result["gained"] = int(result["new"] > result["old"])
    result["lost"] = int(result["old"] > result["new"])
    return result


def evaluate(rows, labels):
    """Return aggregate counts only. Missing required panels fail closed."""
    if (
        not _valid_names(labels)
        or len(set(labels)) != 34
        or not set(FOCUS) <= set(labels)
    ):
        raise ValueError(
            "Expected 34 distinct models including the three tracked models"
        )
    labels = set(labels)
    seen = set()
    api_covered = set()
    groups = {}
    failures = []
    for row in rows:
        pair = _pair(row, labels, seen)
        source = row["source"]
        if source == "api" and row["old"] is not None and row["new"] is not None:
            api_covered.add(row["truth"])
        tags = ["all", source]
        if source != "api" and row["language"] == "zh" and 32 <= row["tokens"] < 256:
            tags.append(source + "_zh_short")
        model = row["truth"] if row["truth"] in FOCUS else "other31"
        for tag in tags:
            group = groups.setdefault(tag, {"by_model": {}})
            subset = group["by_model"].setdefault(model, {})
            for dest in (group, subset):
                dest["n"] = dest.get("n", 0) + 1
                for key, value in pair.items():
                    dest[key] = dest.get(key, 0) + value

    if api_covered != labels:
        failures.append("api:incomplete_coverage")
    for tag in ("api", "cli", "cli_zh_short"):
        if tag not in groups:
            failures.append(tag + ":missing")
            continue
        required = (*FOCUS, "other31") if tag == "api" else FOCUS
        for model in required:
            if model not in groups[tag]["by_model"]:
                failures.append(tag + ":" + model + ":missing")
    for tag, group in groups.items():
        if group["new"] < group["old"]:
            failures.append(tag + ":hits_down")
        elif tag in ("cli", "cli_zh_short") and group["new"] == group["old"]:
            failures.append(tag + ":no_gain")
        if group["new_other_as_focus"] > group["old_other_as_focus"]:
            failures.append(tag + ":other_as_focus_up")
        for model, subset in group["by_model"].items():
            if subset["new"] < subset["old"]:
                failures.append(tag + ":" + model + ":hits_down")
        if not tag.endswith("_zh_short"):
            continue
        if group["new_clear_hits"] < group["old_clear_hits"]:
            failures.append(tag + ":clear_hits_down")
        if group["old_clear"] and (
            not group["new_clear"]
            or group["new_clear_hits"] * group["old_clear"]
            < group["old_clear_hits"] * group["new_clear"]
        ):
            failures.append(tag + ":clear_precision_down")
    return {"passed": not failures, "failures": failures, "groups": groups}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.panel.read_bytes())
        report = evaluate(data["rows"], data["labels"])
    except (OSError, TypeError, KeyError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
