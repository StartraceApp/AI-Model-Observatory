"""Audit public-only snapshots without exporting any personal observations or text."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from amo.catalog import inventory
from amo.storage import Store


def check(store):
    reports = []
    for item in inventory(store)["public"]:
        path = store.root / "references" / (item["version"] + ".sqlite3")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise ValueError("invalid snapshot")
            fields = {r[1] for r in db.execute("pragma table_info(samples)")}
            if fields != {
                "id",
                "label",
                "held_out",
                "family",
                "partition",
                "extractor",
                "language",
                "task",
                "input_chars",
                "output_chars",
                "behavior",
            }:
                raise ValueError("unexpected fields")
            if db.execute(
                "select 1 from samples,json_each(behavior) where json_each.type not in ('integer','real') limit 1"
            ).fetchone():
                raise ValueError("non-numeric behavior")
            if db.execute(
                "select 1 from training where held_out or partition!='train' limit 1"
            ).fetchone():
                raise ValueError("held-out sample in original training view")
            if db.execute(
                "select family from samples group by family having count(distinct partition)>1 limit 1"
            ).fetchone():
                raise ValueError("family overlaps partitions")
            reports.append(
                item
                | {
                    "integrity": "ok",
                    "numeric_behavior": True,
                    "original_training_view": db.execute(
                        "select count(*) from training"
                    ).fetchone()[0],
                }
            )
    if not reports:
        raise ValueError("build the reference library first")
    return {
        "scope": "public research only; labels supplied by benchmark authors",
        "snapshots": reports,
        "samples": sum(s["n"] for r in reports for s in r["sources"]),
    }


if __name__ == "__main__":
    result = check(Store())
    Path(__file__).with_name("reference-check.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf8"
    )
    print(result["samples"])
