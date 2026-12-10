"""Group by connected conversation, prompt family and response IDs before fitting."""

import hashlib
import random
from collections import Counter, defaultdict
from datetime import datetime

from .features import VERSION

SPLITS = ("train", "validation", "calibration", "test")
SOURCES = {"controlled", "reported"}


def _date(value):
    date = datetime.fromisoformat(value)
    if date.tzinfo is None:
        raise ValueError("timestamp needs a timezone")
    return date.timestamp()


def eligible(records, client, transfer_client=None):
    rows = []
    excluded = Counter()
    seen = set()
    for row in records:
        f = row.get("features", {})
        if row.get("client") not in {client, transfer_client} or not row.get("client"):
            excluded["different_client"] += 1
        elif (
            row.get("quarantined")
            or row.get("label_source") not in SOURCES
            or not row.get("label")
        ):
            excluded["untrusted_or_quarantined"] += 1
        elif f.get("version") != VERSION or not f.get("behavior"):
            excluded["missing_or_incompatible_features"] += 1
        elif not row.get("conversation_id") or not row.get("family_id"):
            excluded["missing_group"] += 1
        else:
            if row.get("sample_id"):
                key = (row["client"], row["sample_id"], row.get("prefix_tokens"))
                if key in seen:
                    raise ValueError("duplicate sample_id and prefix")
                seen.add(key)
            rows.append(dict(row))
    return rows, dict(excluded)


def expand_prefixes(rows):
    """Attach partial observations only after the parent response has a fixed partition."""
    expanded = list(rows)
    seen = {
        (r.get("sample_id"), r.get("prefix_tokens")) for r in rows if r.get("sample_id")
    }
    for row in rows:
        if row.get("prefix_tokens"):
            continue
        for key, features in (row.get("prefix_features") or {}).items():
            length = int(key)
            if (
                length < 1
                or features.get("version") != VERSION
                or not features.get("behavior")
            ):
                raise ValueError("invalid nested prefix features")
            identity = (row.get("sample_id"), length)
            if identity[0] and identity in seen:
                raise ValueError("duplicate nested and explicit response prefix")
            seen.add(identity)
            partial = {**row, "prefix_tokens": length, "features": features}
            partial.pop("metadata", None)
            partial.pop("prefix_features", None)
            expanded.append(partial)
    return expanded


def groups(rows):
    parents = list(range(len(rows)))
    seen = {}

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for i, row in enumerate(rows):
        for field in ("conversation_id", "family_id", "sample_id"):
            if row.get(field):
                key = (field, row[field])
                other = seen.setdefault(key, i)
                parents[root(i)] = root(other)
    result = defaultdict(list)
    for i, row in enumerate(rows):
        result[root(i)].append(row)
    return list(result.values())


def domain(row, field):
    if field in ("task", "language"):
        return row["features"].get(field)
    return row.get(field)


def partition(rows, seed=42, strategy="auto", holdout=None):
    """Split complete groups, purging boundary overlaps for time and transfer panels."""
    grouped = groups(rows)
    partitions = {k: [] for k in SPLITS}
    discarded = Counter()
    explicit = any(row.get("split") for row in rows)
    if explicit and holdout:
        raise ValueError("use either explicit splits or a transfer holdout")
    if strategy == "auto":
        strategy = "time" if all(r.get("timestamp") for r in rows) else "group"
    pool = []
    for group in grouped:
        ids = sorted({str(r["family_id"]) for r in group})
        group_id = hashlib.sha256(repr(ids).encode()).hexdigest()
        for row in group:
            row["_group"] = group_id
        if explicit:
            names = {r.get("split") for r in group}
            if len(names) != 1 or next(iter(names)) not in partitions:
                raise ValueError(
                    "split missing or a conversation/family spans multiple splits"
                )
            partitions[next(iter(names))].extend(group)
        elif holdout and any(domain(r, holdout[0]) == holdout[1] for r in group):
            selected = [r for r in group if domain(r, holdout[0]) == holdout[1]]
            partitions["test"].extend(selected)
            discarded["overlap_with_holdout"] += len(group) - len(selected)
        else:
            pool.append(group)
    if not explicit:
        names = SPLITS[:3] if holdout else SPLITS
        if len(pool) < len(names):
            raise ValueError(
                "too few independent groups for separate fit, selection, calibration and test"
            )
        if strategy == "time":
            for group in pool:
                for row in group:
                    row["_date"] = _date(row["timestamp"])
            pool.sort(key=lambda g: min(r["_date"] for r in g))
        elif strategy == "group":
            pool.sort(key=lambda g: g[0]["_group"])
            random.Random(seed).shuffle(pool)
        else:
            raise ValueError("invalid split strategy")
        step = max(1, round(len(pool) * (0.18 if holdout else 0.15)))
        edges = [
            0,
            *(len(pool) - i * step for i in reversed(range(1, len(names)))),
            len(pool),
        ]
        for i, name in enumerate(names):
            end = edges[i + 1]
            for group in pool[edges[i] : end]:
                if strategy == "time" and end < len(pool):
                    boundary = min(r["_date"] for r in pool[end])
                    if max(r["_date"] for r in group) >= boundary:
                        discarded["overlap_with_time_boundary"] += len(group)
                        continue
                partitions[name].extend(group)
    return partitions, discarded, "explicit" if explicit else strategy


def split(rows, seed=42, strategy="auto", holdout=None, unknown=()):
    partitions, discarded, strategy = partition(rows, seed, strategy, holdout)
    for name in SPLITS[:-1]:
        before = len(partitions[name])
        partitions[name] = [r for r in partitions[name] if r["label"] not in unknown]
        discarded["reserved_unknown"] += before - len(partitions[name])
    labels = {r["label"] for r in partitions["train"]}
    if len(labels) < 2:
        raise ValueError("need at least two approved training labels")
    for name in SPLITS[:-1]:
        if {r["label"] for r in partitions[name]} != labels:
            raise ValueError(f"{name} must cover exactly the known labels")
        for label in labels:
            if len({r["_group"] for r in partitions[name] if r["label"] == label}) < 2:
                raise ValueError(f"{name} needs two independent groups per known label")
    if not partitions["test"]:
        raise ValueError("no independent test records")
    for name in ("calibration", "test"):
        partitions[name] = expand_prefixes(partitions[name])
    details = {
        "strategy": strategy,
        "holdout": holdout,
        "discarded": dict(discarded),
        "groups": {k: len({r["_group"] for r in v}) for k, v in partitions.items()},
        "full_responses": {
            k: sum(not r.get("prefix_tokens") for r in v) for k, v in partitions.items()
        },
        "counts": {
            k: dict(Counter(r["label"] for r in v)) for k, v in partitions.items()
        },
        "manifest_sha256": hashlib.sha256(
            repr(
                sorted(
                    (k, r["_group"], r["label"], r.get("prefix_tokens") or 0)
                    for k, v in partitions.items()
                    for r in v
                )
            ).encode()
        ).hexdigest(),
    }
    return partitions, details
