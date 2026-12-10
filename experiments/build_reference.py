"""Build an isolated research SQLite snapshot from the checked public benchmark."""

import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from amo.storage import Store, dump
from experiments.ml.alpaca import CACHE, ROOT


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def build(store):
    manifest = json.loads((ROOT / "sources.json").read_text(encoding="utf8"))
    for name, expected in manifest["source_sha256"].items():
        if sha(CACHE / (name + ".json")) != expected:
            raise ValueError("public source digest mismatch")
    data = CACHE / "style.jsonl"
    manifest["features_sha256"] = sha(data)
    manifest["label_source"] = "public benchmark attribution, not verified weights"
    manifest["schema"] = 1
    version = hashlib.sha256(dump(manifest).encode()).hexdigest()[:20]
    folder = store.root / "references"
    folder.mkdir(exist_ok=True)
    dest = folder / f"alpaca-{version}.sqlite3"
    if dest.exists():
        with closing(sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("pragma integrity_check").fetchone()[0] != "ok" or db.execute(
                "select value from provenance"
            ).fetchone()[0] != dump(manifest):
                raise ValueError("invalid existing snapshot")
        return dest
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        file = Path(tmp) / "reference.sqlite3"
        with closing(sqlite3.connect(file)) as db:
            db.executescript("""
            CREATE TABLE provenance(value TEXT NOT NULL);
            CREATE TABLE samples(id TEXT PRIMARY KEY,label TEXT NOT NULL,held_out INTEGER NOT NULL,
              family TEXT NOT NULL,partition TEXT NOT NULL,extractor TEXT NOT NULL,language TEXT,task TEXT,
              input_chars INTEGER,output_chars INTEGER,behavior TEXT NOT NULL);
            CREATE INDEX strata ON samples(label,partition,language,task);
            CREATE VIEW training AS SELECT * FROM samples WHERE held_out=0 AND partition='train';
            """)
            db.execute("insert into provenance values(?)", (dump(manifest),))
            with data.open(encoding="utf8") as f:
                for line in f:
                    row = json.loads(line)
                    if row.get("prefix_tokens"):
                        continue
                    label = row["label"]
                    if (
                        label not in manifest["source_sha256"]
                        or row["client"] != "alpaca_eval"
                        or row["split"]
                        not in {"train", "validation", "calibration", "test"}
                    ):
                        raise ValueError("unexpected reference sample")
                    x = row["features"]
                    if not x["behavior"] or not all(
                        isinstance(v, (int, float)) for v in x["behavior"].values()
                    ):
                        raise ValueError("expected numeric behavior features")
                    db.execute(
                        "insert into samples values(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            row["sample_id"],
                            label,
                            int(label == manifest["held_out_source"]),
                            row["family_id"],
                            row["split"],
                            x["version"],
                            x["language"],
                            x["task"],
                            x["input_chars"],
                            x["length_chars"],
                            dump(x["behavior"]),
                        ),
                    )
            counts = dict(
                db.execute("select label,count(*) from samples group by label")
            )
            if counts != {
                name: manifest["shared_prompts"] for name in manifest["source_sha256"]
            }:
                raise ValueError("incomplete snapshot")
            if db.execute(
                "select family from samples group by family having count(distinct partition)>1"
            ).fetchone():
                raise ValueError("family leakage")
            if sha(data) != manifest["features_sha256"]:
                raise ValueError("feature cache changed")
            db.commit()
            if db.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise ValueError("integrity error")
        file.replace(dest)
    return dest


if __name__ == "__main__":
    print(build(Store()))
