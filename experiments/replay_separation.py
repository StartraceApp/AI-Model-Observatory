"""Replay frozen daily uncertainty labels from anonymous scores, never from chat.

Supply a local NPZ with 'scores' (n,34,2 unweighted main/auxiliary logits),
'labels' in catalog order, 'y' (zero-based response-body labels), 'group'
(nonempty task identifiers) and 'catalog' (the reference digest). The caller
must partition by whole task before calibration and keep the archive private.
"""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np

from amo.live_audit import separation, unsure
from amo.model_inventory import UNIFORM_RANKING, catalog_ranking
from amo.multiturn import profile, winner

ROOT = Path(__file__).resolve().parents[1]


def replay(artifact, scores, labels, y, group):
    cat = artifact["ensemble"]["catalog"]
    n = len(y)
    if (
        cat["id"] != profile()["reference"]
        or cat["labels"] != list(labels)
        or scores.shape != (n, len(labels), 2)
        or not np.isfinite(scores).all()
        or y.shape != (n,)
        or y.dtype.kind not in "iu"
        or not n
        or np.any((y < 0) | (y >= len(labels)))
        or group.shape != (n,)
        or any(not str(key).strip() for key in group)
    ):
        raise ValueError("Invalid or mismatched panel")
    # Decisions receive a single anonymous answer, never targets or task IDs.
    decisions = []
    for pair in scores:
        ev = {
            "id": cat["id"],
            "ranking": UNIFORM_RANKING,
            "values": pair[:, 0].tolist(),
            "auxiliary": pair[:, 1].tolist(),
        }
        rank = catalog_ranking(artifact, {"catalog_evidence": ev}, None)
        current = separation(artifact, ev, rank)
        decisions.append(
            (
                labels.index(winner(rank)),
                not unsure(artifact, ev, rank),
                not current["weak"],
                bool(current.get("tentative")),
            )
        )
    top, before, clear, tentative = np.array(decisions, dtype=int).T
    return top, before.astype(bool), clear.astype(bool), tentative.astype(bool)


def report(result, y, group):
    top, old, clear, tentative = result
    hit = top == y
    sections = {
        "all": np.ones_like(hit),
        "before": old,
        "clear": clear,
        "tentative": tentative,
        "uncertain": ~(clear | tentative),
    }
    return {
        name: {
            "correct": int(hit[mask].sum()),
            "count": int(mask.sum()),
            "tasks": len(set(group[mask])),
        }
        for name, mask in sections.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    args = parser.parse_args()
    with gzip.open(
        ROOT / "models/controlled/aux34-dec18.json.gz", "rt", encoding="utf8"
    ) as f:
        artifact = json.load(f)["style_model"]
    with np.load(args.panel, allow_pickle=False) as data:
        if data["catalog"].item() != profile()["reference"]:
            raise ValueError("Wrong catalog")
        y, group = data["y"], data["group"]
        result = replay(artifact, data["scores"], data["labels"].tolist(), y, group)
        print(json.dumps(report(result, y, group), indent=2))


if __name__ == "__main__":
    main()
