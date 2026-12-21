"""Measure the current local fingerprint against completed main-turn receipts."""

import sqlite3
from types import SimpleNamespace

from .monitor_alerts import TRUSTED
from .reply_similarity import _enabled, _load_snapshot, match_stored

PAIR = ("gpt-6.2-astra", "gpt-6.2-sol")


def daily_accuracy(store):
    """Never infer the reference label from settings, request, or an earlier step."""
    try:
        path = store.root / "references" / "reply-controls-v1.json"
        _, artifact = _load_snapshot(path)
        version = artifact["source_version"]
        ensemble = artifact["ensemble"]
        catalog = ensemble.get("catalog")
        key = catalog["id"] if catalog else ensemble["terms"]["id"]
        field = "catalog_evidence" if catalog else "style_evidence"
        with store.db() as db:
            index = SimpleNamespace(db=db, settings=store.settings(db))
            if not _enabled(index):
                return None
            rows = db.execute(
                f"""SELECT r.id, json_extract(record,'$.response_model') AS body
                    FROM replies r WHERE {TRUSTED}
                    AND r.review!='quarantined'
                    AND json_type(record,'$.response_model')='text'
                    AND length(json_extract(record,'$.response_model'))>0
                    AND json_extract(record,'$.features.{field}.id')=?
                    AND json_type(record,'$.features.catalog_evidence.ranking') IS NULL
                    AND coalesce(json_extract(record,'$.routing_conflict'),0)=0
                    AND coalesce(json_extract(record,'$.metadata.mixed_configuration'),0)=0
                    AND coalesce(json_extract(record,'$.metadata.reroute_count'),0)=0
                    AND json_extract(record,'$.metadata.error_code') IS NULL
                    ORDER BY r.observed_at DESC, r.id DESC LIMIT 60""",
                (key,),
            ).fetchall()
            totals = {"n": 0, "hits": 0, "pair_n": 0, "pair_hits": 0}
            for rid, reported in rows:
                scored = match_stored(index, rid) or {}
                shares = scored.get("catalog_shares" if catalog else "candidate_shares")
                if not shares or scored.get("version") != version:
                    continue
                leader = (
                    min(shares, key=lambda label: (-shares[label], label))
                    if catalog
                    else scored.get("label")
                )
                totals["n"] += 1
                totals["hits"] += int(leader == reported)
                if reported in PAIR and all(m in shares for m in PAIR):
                    other = PAIR[1] if reported == PAIR[0] else PAIR[0]
                    totals["pair_n"] += 1
                    totals["pair_hits"] += int(shares[reported] > shares[other])
            return totals
    except (OSError, ValueError, TypeError, AttributeError, KeyError, sqlite3.Error):
        return None
