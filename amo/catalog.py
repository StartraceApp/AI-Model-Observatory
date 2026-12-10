"""Inventory of actual observations and isolated, versioned public reference corpora."""

import sqlite3
from contextlib import closing
from functools import lru_cache

from .storage import Store, dump


def inventory(store):
    with store.db() as db:
        rows = db.execute("""
        WITH samples AS (
          SELECT client,source,conversation_id,review,profile,reported,
          json_extract(record,'$.metadata.configured_model') AS configured,
          json_extract(record,'$.metadata.dom_model_slug') AS dom,
          json_extract(record,'$.metadata.selected_model') AS selected,
          json_extract(record,'$.metadata.model_version') AS version,
          json_extract(record,'$.metadata.reasoning_effort') AS effort,
          json_extract(record,'$.features.version') AS extractor,
          json_extract(record,'$.features.length_chars') AS chars,
          observed_at
          FROM replies WHERE phase='final' AND source!='replay'
        )
        SELECT client,source,
          CASE WHEN reported IS NOT NULL THEN 'reported'
               WHEN configured IS NOT NULL THEN 'configured'
               WHEN dom IS NOT NULL THEN 'dom'
               WHEN selected IS NOT NULL THEN 'selected' ELSE 'unlabelled' END AS provenance,
          coalesce(reported,configured,dom,selected) AS label,version,effort,extractor,
          count(*) AS n,count(distinct conversation_id) AS conversations,
          count(distinct profile) AS strata,round(avg(chars)) AS mean_chars,
          sum(review='approved' AND reported IS NOT NULL AND extractor IS NOT NULL) AS eligible,
          sum(review='quarantined') AS quarantined,max(observed_at) AS latest
        FROM samples GROUP BY client,source,provenance,label,version,effort,extractor
        ORDER BY latest DESC
        """).fetchall()
    folder = store.root / "references"
    public = [
        snapshot(file, file.stat().st_mtime_ns)
        for file in sorted(
            [*folder.glob("alpaca-*.sqlite3"), *folder.glob("arena-extra-*.sqlite3")]
        )
    ]
    return {"observations": [dict(r) for r in rows], "public": public}


@lru_cache(maxsize=32)
def snapshot(file, _stamp):
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            "version": file.stem,
            "descriptive_only": "-extra-" in file.stem,
            "sources": [
                dict(row)
                for row in db.execute(
                    "SELECT label,held_out,count(*) AS n,count(distinct family) AS families FROM samples GROUP BY label,held_out ORDER BY label"
                )
            ],
        }


if __name__ == "__main__":
    print(dump(inventory(Store())))
