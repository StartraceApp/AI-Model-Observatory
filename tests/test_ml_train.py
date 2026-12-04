import json
import subprocess
import sys

import pytest

from amo.ml import extract, predict
from amo.ml.evaluation import frozen_report
from amo.ml.model import vector
from amo.ml.splits import eligible, groups, split
from amo.ml.train import activate, train


def samples():
    # Deliberately separable engineering fixtures, never used in the published benchmark.
    for i in range(100):
        for label, phrase in (
            ("one", "First step. Then continue. "),
            ("two", "- word?!\n"),
        ):
            yield {
                "client": "chatgpt",
                "features": extract(phrase * 16, "", {"ttft_ms": i}, []),
                "label": label,
                "label_source": "reported",
                "conversation_id": str(i),
                "family_id": str(i),
                "metadata": {"model_slug": label},
                "sample_id": f"{label}-{i}",
            }


def test_abc_disjoint_channels_and_permuted_metadata():
    row = next(samples())
    row["features"]["behavior"]["model_slug"] = 777
    row["features"]["timing"]["selected_model"] = 999
    changed = {**row, "metadata": {"model_slug": "two"}}
    for scheme in "AB":
        assert vector(row, scheme, None) == vector(changed, scheme, None)
        assert "model_slug" not in vector(row, scheme, None)
        assert "selected_model" not in vector(row, scheme, None)
    assert "ttft_ms" not in vector(row, "A", None)
    assert "ttft_ms" in vector(row, "B", None)
    assert vector(row, "C", None) != vector(changed, "C", None)


def test_transitive_grouping_rejects_explicit_overlap():
    rows = [
        {"conversation_id": "x", "family_id": "a", "split": "train"},
        {"conversation_id": "x", "family_id": "b", "split": "train"},
        {"conversation_id": "y", "family_id": "b", "split": "test"},
    ]
    assert len(groups(rows)) == 1
    with pytest.raises(ValueError, match="spans"):
        split(rows)


def test_nested_prefix_stays_with_parent_without_final_metadata(tmp_path):
    from amo.ml import prefixes

    rows = list(samples())
    for row in rows:
        text = (
            "First step. Then continue. " if row["label"] == "one" else "- word?!\n"
        ) * 40
        _, prefix = next(prefixes(text))
        row["prefix_features"] = {"64": extract(prefix)}
    parts, _ = split(rows)
    for name in ("train", "validation"):
        assert not any(r.get("prefix_tokens") for r in parts[name])
    for name in ("calibration", "test"):
        full = {r["sample_id"]: r for r in parts[name] if not r.get("prefix_tokens")}
        partials = [r for r in parts[name] if r.get("prefix_tokens")]
        assert len(partials) == len(full)
        for partial in partials:
            parent = full[partial["sample_id"]]
            assert partial["_group"] == parent["_group"]
            assert partial["label"] == parent["label"]
            assert "metadata" not in partial
    train(rows, tmp_path, "chatgpt", algorithms=["logistic"], alpha=0.1)
    report = frozen_report(tmp_path, "chatgpt")
    assert report["schemes"]["A"]["calibrated_prefixes"] == [64]
    result = predict(
        rows[0]["prefix_features"]["64"], "chatgpt", tmp_path, partial=True
    )
    assert result["provisional"] and result["calibration_scope"] == "matching_prefix"


def test_source_filter_and_time_transfer():
    row = next(samples())
    excluded = [
        {**row, "label_source": s} for s in ("inferred", "selected", "unsupported")
    ]
    rows, counts = eligible([*excluded, {**row, "quarantined": True}, row], "chatgpt")
    assert len(rows) == 1 and counts["untrusted_or_quarantined"] == 4
    rows = [
        {
            **r,
            "timestamp": f"2026-01-01T00:{int(r['family_id']) // 2:02d}:{int(r['family_id']) % 2:02d}+00:00",
        }
        for r in samples()
    ]
    parts, details = split(rows)
    assert details["strategy"] == "time"
    assert max(r["timestamp"] for r in parts["train"]) < min(
        r["timestamp"] for r in parts["validation"]
    )
    for r in rows:
        r["environment"] = "held" if int(r["family_id"]) > 80 else "main"
    parts, _ = split(rows, holdout=("environment", "held"))
    assert all(r["environment"] == "held" for r in parts["test"])
    assert all(r["environment"] == "main" for r in parts["calibration"])


def test_train_calibrate_freeze_predict_and_corruption(tmp_path):
    rows = list(samples())
    path = train(
        rows, tmp_path, "chatgpt", algorithms=["logistic"], alpha=0.1, publish=False
    )
    assert predict(rows[0]["features"], "chatgpt", tmp_path)["reason"] == "untrained"
    activate(tmp_path, "chatgpt", path.name)
    result = predict(rows[0]["features"], "chatgpt", tmp_path, {"model_slug": "two"})
    assert result["label"] == "one"
    assert set(result["schemes"]) == set("ABC")
    assert sum(result["probabilities"].values()) == pytest.approx(1)
    assert not result["schemes"]["A"]["uses_metadata"]
    assert result["schemes"]["C"]["uses_metadata"]
    restored = subprocess.check_output(
        [
            sys.executable,
            "-c",
            (
                "import json, sys\nfrom pathlib import Path\nfrom amo.ml import predict\n"
                "r = predict(json.load(sys.stdin), 'chatgpt', Path(sys.argv[1]))\n"
                "print(json.dumps(r['schemes']['A']['probabilities']))"
            ),
            str(tmp_path),
        ],
        input=json.dumps(rows[0]["features"]).encode(),
    )
    assert json.loads(restored) == pytest.approx(
        result["schemes"]["A"]["probabilities"]
    )
    assert predict(rows[0]["features"], "codex", tmp_path)["status"] == "insufficient"
    assert predict(extract("tiny"), "chatgpt", tmp_path)["reason"] == "short_response"
    shifted = {**rows[0]["features"], "task": "unseen"}
    assert (
        predict(shifted, "chatgpt", tmp_path)["reason"]
        == "unsupported_language_or_task"
    )
    outlier = extract("!?.. YES; --- lower: 15 test. " * 40)
    assert predict(outlier, "chatgpt", tmp_path)["status"] == "unknown"
    report = json.loads((path / "report.json").read_text())
    assert (
        report["schemes"]["A"]["trials"]["logistic"]["test"]["unknown_recall"] is None
    )
    assert frozen_report(tmp_path, "chatgpt")["model_version"] == path.name
    with pytest.raises(ValueError, match="overlaps"):
        frozen_report(tmp_path, "chatgpt", records=rows)
    independent = {
        **rows[0],
        "sample_id": "new",
        "family_id": "new",
        "conversation_id": "new",
    }
    assert (
        frozen_report(tmp_path, "chatgpt", records=[independent])["schemes"]["A"][
            "test"
        ]["n"]
        == 1
    )
    (path / "model.joblib").write_bytes(b"corrupt")
    assert predict(rows[0]["features"], "chatgpt", tmp_path)["status"] == "insufficient"
