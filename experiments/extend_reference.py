"""Index additional public responses for descriptive research, never online training."""

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from amo.ml import VERSION, extract
from amo.storage import Store, dump
from experiments.build_reference import sha
from experiments.ml.alpaca import CACHE, ROOT, SOURCES


def lines(name):
    with (CACHE / name).open(encoding="utf8") as stream:
        for line in stream:
            yield json.loads(line)


def outputs(corpus, files, index):
    if corpus == "arena":
        questions = {q["uid"]: q for q in lines("question.jsonl")}
        for file in files:
            for row in lines(file):
                q = questions[row["uid"]]
                msg = row["messages"][-1]
                if msg["role"] != "assistant" or row["model"] != Path(file).stem:
                    raise ValueError("unexpected Arena source")
                yield (
                    row["model"],
                    str(q["uid"]),
                    str(q["cluster"]),
                    "external",
                    q["prompt"],
                    msg["content"]["answer"],
                )
    else:
        prompts = sorted(
            {
                r["instruction"]
                for r in json.loads((CACHE / (SOURCES[0] + ".json")).read_bytes())
            }
        )
        if len(index) != len(prompts):
            raise ValueError("partition mismatch")
        for file in files:
            items = json.loads((CACHE / file).read_bytes())
            answers = {r["instruction"]: r["output"] for r in items}
            if set(answers) != set(prompts) or any(
                r["generator"] != Path(file).stem for r in items
            ):
                raise ValueError("unexpected Alpaca source")
            for i, p in enumerate(prompts):
                partition, family = index[i]
                yield (
                    Path(file).stem,
                    str(i),
                    "family-" + str(family),
                    partition,
                    p,
                    answers[p],
                )


def build(store, corpus):
    index_file = ROOT / "open-next-sources.json"
    spec = json.loads(index_file.read_bytes())
    files = sorted(
        k
        for k in spec["sha256"]
        if k.endswith(".jsonl" if corpus == "arena" else ".json")
        and k != "question.jsonl"
        and Path(k).stem not in SOURCES
    )
    checks = files + (
        ["question.jsonl"] if corpus == "arena" else [SOURCES[0] + ".json"]
    )
    hashes = {k: sha(CACHE / k) for k in checks}
    if not files or any(spec["sha256"][k] != v for k, v in hashes.items()):
        raise ValueError("missing or changed public source")
    meta = {
        "corpus": corpus,
        "source_sha256": hashes,
        "index_sha256": sha(index_file),
        "version": VERSION,
        "use": "descriptive only, never online training",
        "schema": 1,
        "label_source": "public benchmark attribution",
        "held_out": "excluded from original registered classifier",
    }
    version = hashlib.sha256(dump(meta).encode()).hexdigest()[:20]
    folder = store.root / "references"
    folder.mkdir(exist_ok=True)
    dest = folder / f"{corpus}-extra-{version}.sqlite3"
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            path = Path(tmp) / "new.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                CREATE TABLE provenance(value TEXT NOT NULL);
                CREATE TABLE samples(label TEXT,id TEXT,family TEXT,partition TEXT,extractor TEXT,
                  language TEXT,task TEXT,input_chars INTEGER,output_chars INTEGER,behavior TEXT,
                  held_out INTEGER DEFAULT 1,PRIMARY KEY(label,id));
                CREATE VIEW training AS SELECT * FROM samples WHERE 0;
                """)
                db.execute("insert into provenance values(?)", (dump(meta),))
                for label, uid, family, partition, prompt, answer in outputs(
                    corpus, files, spec["original_split_family_by_sorted_prompt"]
                ):
                    if not answer or not answer.strip():
                        continue
                    x = extract(answer, prompt)
                    if not x["usable_tokens"]:
                        continue
                    db.execute(
                        "insert into samples values(?,?,?,?,?,?,?,?,?,?,1)",
                        (
                            label,
                            uid,
                            family,
                            partition,
                            x["version"],
                            x["language"],
                            x["task"],
                            x["input_chars"],
                            x["length_chars"],
                            dump(x["behavior"]),
                        ),
                    )
                db.commit()
            path.replace(dest)
    with closing(sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("pragma integrity_check").fetchone()[0] != "ok" or db.execute(
            "select value from provenance"
        ).fetchone()[0] != dump(meta):
            raise ValueError("invalid snapshot")
        return dict(db.execute("select label,count(*) from samples group by label"))


if __name__ == "__main__":
    os.environ.pop("AMO_ENCODER_DIR", None)
    for name in ("alpaca", "arena"):
        print(name, build(Store(), name), flush=True)
