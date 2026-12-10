"""Separate score streams, with explicit baseline review and one observation per seed."""

import json

from .drift import observe
from .storage import dump, now


def sample(entry, stamp):
    return {
        "id": entry["item_id"],
        "time": stamp,
        "capability": entry["score"],
        "reasoning_tokens": entry.get("reasoning_tokens"),
        "features": {},
    }


def append_score(store, db, entry):
    stamp = now()
    if entry["split"] == "validation" and entry["score"] is not None:
        key = "cap-" + store.key(
            entry["client"],
            entry["target"],
            entry["dimension"],
            entry["difficulty"],
            entry.get("version"),
        )
        entry["profile"] = key
        duplicate = db.execute(
            """SELECT 1 FROM diagnostics WHERE json_extract(result,'$.profile')=?
                            AND json_extract(result,'$.seed')=? LIMIT 1""",
            (key, entry["seed"]),
        ).fetchone()
        if entry.get("version") == 101 and entry["dimension"] == "coding":
            # Changing hidden cases does not create an independent repair prompt.
            duplicate = db.execute(
                "SELECT 1 FROM diagnostics WHERE json_extract(result,'$.profile')=? AND json_extract(result,'$.score') IS NOT NULL LIMIT 1",
                (key,),
            ).fetchone()
        entry["repeat"] = bool(duplicate)
        current = db.execute("SELECT state FROM profiles WHERE id=?", (key,)).fetchone()
        if current and not duplicate and store.settings(db)["drift_enabled"]:
            outcome = observe(json.loads(current[0]), sample(entry, stamp))
            db.execute(
                "UPDATE profiles SET state=? WHERE id=?",
                (dump(outcome.pop("state")), key),
            )
            entry["drift"] = outcome
    db.execute(
        "INSERT INTO diagnostics(created,result) VALUES (?,?)", (stamp, dump(entry))
    )


def reference(db, key):
    rows = db.execute(
        """SELECT created,result FROM diagnostics WHERE json_extract(result,'$.profile')=?
                       AND json_extract(result,'$.repeat')=0 ORDER BY id""",
        (key,),
    )
    result = []
    for stamp, payload in rows:
        entry = json.loads(payload)
        if entry.get("drift", {}).get("quarantine"):
            continue
        result.append(sample(entry, stamp) | {"approved": True})
    return result
