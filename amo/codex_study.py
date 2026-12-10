"""Read-only summaries of retained Codex observations and separate diagnostic grades."""

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from statistics import fmean, median

from .schema import safe_name
from .storage import home

# Rank narrow identifiers before fetching evidence. Never select raw, features,
# prompts, endpoint settings or diagnostic answers. One representative per turn.
TURNS = """
WITH ranked AS (
 SELECT id, row_number() OVER (
   PARTITION BY coalesce(nullif(json_extract(record,'$.training_message'),''),id)
   ORDER BY CASE phase WHEN 'final' THEN 2 WHEN 'partial' THEN 0 ELSE 1 END DESC,
            (source='live') DESC, updated_at DESC, id DESC
 ) AS pos
 FROM replies WHERE client='codex' AND source!='replay'
)
SELECT phase, updated_at, conversation_id, json_extract(record,
 '$.training_thread','$.reported_model','$.metadata','$.tools') AS fields
FROM ranked JOIN replies USING(id)
WHERE pos=1 AND phase IN ('final','partial')
ORDER BY updated_at DESC,id DESC
"""

GRADES = """
SELECT json_extract(result,
 '$.target','$.dimension','$.difficulty','$.split','$.version',
 '$.seed','$.group','$.item_id','$.repeat','$.score') AS fields
FROM diagnostics
WHERE json_extract(result,'$.client')='codex'
  AND coalesce(json_extract(result,'$.source'),'')!='replay'
ORDER BY id
"""


def _label(value):
    return safe_name(value) if isinstance(value, str) else None


def _count(value):
    return type(value) is int and value >= 0


SUM_FIELDS = (
    "tests_passed",
    "tests_failed",
    "command_count",
    "failed_commands",
    "file_changes",
    "tests_after_change_passed",
    "tests_after_change_failed",
    "usage_records",
    "reroute_count",
)
FLAGS = ("assisted", "mixed_configuration")


class _Turns:
    """Keep only running counts, distinct thread pseudonyms and median inputs."""

    def __init__(self, key):
        configured, effort, version = key
        self.group = {
            "configured": configured,
            "effort": effort,
            "version": version,
            "n": 0,
            "reported": 0,
            "rerouted": 0,
            "route_pairs": 0,
            "cached_n": 0,
            "invalid_cache_pairs": 0,
            "tools_n": 0,
        }
        self.threads = set()
        self.values = defaultdict(list)
        self.totals = defaultdict(int)

    def add(self, thread, reported, meta, calls):
        g = self.group
        self.threads.add(thread)
        g["n"] += 1
        g["reported"] += int(bool(reported))
        requested = _label(meta.get("requested_model_slug"))
        resolved = _label(meta.get("resolved_model_slug"))
        pair = bool(requested and resolved)
        g["route_pairs"] += int(pair)
        routes = meta.get("reroute_count")
        g["rerouted"] += int(
            routes > 0 if _count(routes) else pair and requested != resolved
        )
        for field in ("reasoning_output_tokens", "output_tokens"):
            if _count(v := meta.get(field)):
                self.values[field].append(v)
        for field in (*SUM_FIELDS, *FLAGS):
            v = meta.get(field)
            if type(v) is bool if field in FLAGS else _count(v):
                self.totals[field] += int(v)
                self.totals[field + "_n"] += 1
        total = meta.get("input_tokens")
        reused = meta.get("cached_input_tokens")
        if _count(total) and _count(reused):
            if reused <= total:
                self.totals["cached"] += reused
                self.totals["inputs"] += total
                g["cached_n"] += 1
            else:
                g["invalid_cache_pairs"] += 1
        if isinstance(calls, list):
            g["tools_n"] += 1
            self.totals["tools"] += len(calls)
            for call in calls:
                status = call.get("status") if isinstance(call, dict) else None
                if status in ("ok", "failed"):
                    self.totals["known"] += 1
                    self.totals["failed"] += int(status == "failed")

    def result(self):
        g = dict(self.group, threads=len(self.threads))
        t = self.totals
        g.update(
            cached_fraction=t["cached"] / t["inputs"] if t["inputs"] else None,
            tools=t["tools"] if g["tools_n"] else None,
            known_tools=t["known"] if g["tools_n"] else None,
            failed_tools=t["failed"]
            if t["known"] or (g["tools_n"] and not t["tools"])
            else None,
        )
        for prefix, field in (
            ("reasoning", "reasoning_output_tokens"),
            ("output", "output_tokens"),
        ):
            values = self.values[field]
            g[prefix + "_median"] = median(values) if values else None
            g[prefix + "_n"] = len(values)
        for field in (*SUM_FIELDS, *FLAGS):
            g[field] = t.get(field)
            g[field + "_n"] = t[field + "_n"]
        return g


def _scores(db):
    # Both the dashboard and CLI persist seed. The CLI also stores a group.
    # Choose the first graded observation per seed, including an explicit zero.
    groups = {}
    for row in db.execute(GRADES):
        (
            target,
            dimension,
            difficulty,
            split,
            version,
            seed,
            family,
            item,
            repeat,
            score,
        ) = json.loads(row[0])
        target, dimension, split = map(_label, (target, dimension, split))
        if not (target and dimension and split and _count(difficulty)):
            continue
        if type(version) is not int:
            version = _label(version)
        key = (target, dimension, difficulty, split, version)
        if key not in groups:
            groups[key] = (
                {
                    "target": target,
                    "dimension": dimension,
                    "difficulty": difficulty,
                    "split": split,
                    "version": version,
                    "repeats": 0,
                    "unscored": 0,
                    "unidentified": 0,
                },
                {},
                set(),
            )
        group, grades, items = groups[key]
        if type(score) not in (int, float) or not 0 <= score <= 1:
            group["unscored"] += 1
            continue
        token = (
            ("seed", seed)
            if type(seed) is int
            else ("group", family)
            if isinstance(family, str) and family
            else None
        )
        if dimension == "coding" and version == 101:
            token = ("template", "half_open_overlap")
        item = item if isinstance(item, str) and item else None
        if token is None and item:
            token = ("item", item)
        if repeat or (item and item in items) or token in grades:
            group["repeats"] += 1
        elif token is None:
            group["unidentified"] += 1
        else:
            grades[token] = score
        if item:
            items.add(item)
    results = [
        dict(group, n=len(grades), mean=fmean(grades.values()) if grades else None)
        for group, grades, _ in groups.values()
    ]
    return sorted(
        results,
        key=lambda r: (
            r["target"],
            r["dimension"],
            r["difficulty"],
            r["split"],
            str(r["version"]),
        ),
    )


def _trials(db):
    fields = (
        "configured",
        "effort",
        "client_version",
        "reported",
        "dimension",
        "seed",
        "score",
        "status",
        "elapsed_ms",
        "ttft_ms",
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "tool_count",
        "details.passed",
        "details.total",
    )
    paths = ",".join("'$." + f + "'" for f in fields)
    rows = db.execute(f"""SELECT created,json_extract(result,{paths}) FROM diagnostics
        WHERE json_extract(result,'$.client')='codex' AND json_extract(result,'$.source')='desktop_trial'
        ORDER BY id DESC LIMIT 100""")
    return [
        {
            "created": stamp,
            **dict(
                zip([f.split(".")[-1] for f in fields], json.loads(data), strict=True)
            ),
        }
        for stamp, data in rows
    ]


def _read(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        groups = {}
        recent = None
        partial = 0
        for phase, stamp, thread, fields in db.execute(TURNS):
            training_thread, reported, meta, tools = json.loads(fields)
            meta = meta if isinstance(meta, dict) else {}
            key = tuple(
                _label(meta.get(k))
                for k in ("configured_model", "reasoning_effort", "client_version")
            )
            reported = _label(reported)
            if recent is None:
                recent = dict(
                    configured=key[0],
                    effort=key[1],
                    version=key[2],
                    reported=reported,
                    phase=phase,
                    updated_at=stamp,
                    **{
                        f: meta[f] if type(meta.get(f)) is bool else None for f in FLAGS
                    },
                )
            if phase == "partial":
                partial += 1
            else:
                if key not in groups:
                    groups[key] = _Turns(key)
                groups[key].add(training_thread or thread, reported, meta, tools)
        return {
            "recent": recent,
            "partial": partial,
            "groups": [group.result() for group in groups.values()],
            "scores": _scores(db),
            "trials": _trials(db),
        }


def study(store):
    """Return aggregates from one SQLite snapshot, without creating or migrating a DB."""
    return _read(store.path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", type=Path, default=home() / "amo.sqlite3", help="existing AMO database"
    )
    args = parser.parse_args(argv)
    try:
        report = _read(args.db)
    except sqlite3.Error as error:
        parser.error(f"Cannot read AMO database ({type(error).__name__})")
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
