"""Read only the selected rollout and save a field-presence report without values."""

import argparse
import json
from pathlib import Path

from amo.codex import Reader
from amo.storage import Store, now


def check(path):
    store = Store()
    reader = Reader(store, path)
    accepted = reader.scan()
    more = reader.scan()
    with store.db() as db:
        cursor = json.loads(
            db.execute(
                "SELECT state FROM cursors WHERE id=?", (reader.key,)
            ).fetchone()[0]
        )
        conversation = store.key("codex", "import", cursor["thread"])
        rows = db.execute(
            "SELECT record,raw IS NULL AS omitted FROM replies WHERE conversation_id=?",
            (conversation,),
        ).fetchall()
    observations = []
    for row in rows:
        r = json.loads(row["record"])
        observations.append(
            {
                "phase": r["phase"],
                "present_metadata": sorted(r["metadata"]),
                "timing_fields": sorted(r["timing"]),
                "has_tools": bool(r["tools"]),
                "features_present": bool(r["features"]),
                "raw_omitted": bool(row["omitted"]),
                "inference_status": r["inference"]["status"],
                "report_available": bool(r["reported_model"]),
            }
        )
    assert observations and all(r["raw_omitted"] for r in observations)
    return {
        "time": now(),
        "source": "selected real Codex rollout, offline import",
        "accepted": accepted,
        "second_scan_updates": more,
        "skipped": reader.ignored,
        "observations": observations,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    result = check(args.path)
    Path(__file__).with_name("codex-check.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result))
