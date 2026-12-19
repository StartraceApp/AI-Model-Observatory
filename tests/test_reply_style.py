import json
import math
import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest

from amo.ml.features import extract
from amo.reply_similarity import reference_match
from amo.reply_style import (
    _digest,
    _fit_domains,
    _groups,
    _rank,
    artifact_matches,
    calibrate_reference,
    fit_calibrated_reference,
    fit_reference,
    predict_reference,
)
from amo.storage import DEFAULTS


@pytest.fixture(scope="module")
def panel():
    rows = []
    base = extract(
        "本地车站已经开通服务，旅客可以按时间表购票。提前阅读站台上的指引可以节约时间，工作人员也会提供详细的帮助。"
    )
    for fold in range(4):
        for task in ("general", "planning"):
            for i, label in enumerate(("a", "b", "c", "d")):
                f = deepcopy(base)
                for j in range(4):
                    f["behavior"][f"function_{j}"] = (i == j) * 0.1
                f["behavior"]["question_coverage"] = i / 4
                f["behavior"]["json_valid"] = i
                rows.append(
                    {
                        "configured_model": label,
                        "prompt_id": f"q-{fold}-{task}",
                        "family_id": f"family-{fold}-{task}",
                        "fold_group": f"fold-{fold}",
                        "batch_id": f"batch-{fold}-{label}",
                        "draft_task": task,
                        "features": f,
                    }
                )
    return {
        "format": "amo-reply-controls-v1",
        "complete": True,
        "split": "dev",
        "source_kind": "codex_controlled",
        "source_label": "受控样本",
        "version": "dev-v2",
        "samples": rows,
    }


@pytest.fixture(scope="module")
def fitted(panel):
    return fit_reference(panel)


def test_combined_text_model_is_portable_and_keeps_private_terms_out_of_records(
    panel, tmp_path
):
    from amo.reply_ensemble import fit_ensemble
    from amo.reply_similarity import add_text_evidence
    from amo.reply_terms import attach_term_scores, term_counts

    data = deepcopy(panel)
    for r in data["samples"]:
        r["label_source"] = "requested_configuration"
        r["features"]["control_terms"] = term_counts(
            {
                "a": "see the final list",
                "b": "restore stored work",
                "c": "灯影随流水远去",
                "d": "大树已经发芽了",
            }[r["configured_model"]]
        )
    with pytest.raises(ValueError, match="development"):
        fit_ensemble(data | {"split": "blind"})
    document, report = fit_ensemble(data)
    assert report["rows"] == 32
    assert "control_terms" not in json.dumps(document)
    artifact = document["style_model"]
    assert artifact_matches(artifact, document)
    assert artifact["method"] == "style_ensemble"
    folder = tmp_path / "references"
    folder.mkdir()
    (folder / "reply-controls-v1.json").write_text(
        json.dumps(document), encoding="utf8"
    )
    text = "大树已经发芽了。这里是仅供本地测试的私人词组，不能被写入记录。"
    query = deepcopy(panel["samples"][3]["features"])
    live = deepcopy(query)
    attach_term_scores(live, text, artifact)
    saved = deepcopy(query)
    add_text_evidence(tmp_path, saved, text)
    assert saved == live
    assert set(saved) - set(query) == {"style_evidence"}
    assert set(saved["style_evidence"]) == {"values", "id"}
    assert len(saved["style_evidence"]["values"]) == 4
    stored = json.dumps(saved, ensure_ascii=False)
    assert "私人词组" not in stored and "control_terms" not in stored
    assert not any(h in stored for h in term_counts(text))
    result = predict_reference(artifact, live)
    assert result["label"] == "d"
    assert math.isclose(sum(result["candidate_shares"].values()), 1)
    assert predict_reference(artifact, json.loads(stored)) == result
    saved["style_evidence"]["id"] = "different-model"
    assert predict_reference(artifact, saved) == predict_reference(artifact, query)
    live["usable_tokens"] = 12
    assert predict_reference(artifact, live) is None


def test_tfidf_matches_sklearn_and_masks_model_names():
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.feature_extraction.text import TfidfTransformer
    from sklearn.linear_model import LogisticRegression

    from amo.reply_terms import fit_terms, term_counts, term_logits

    assert term_counts("本次比较 gpt-6.2-sol 已经结束") == term_counts(
        "本次比较 gpt-6.3-astra 已经结束"
    )
    labels = ["a", "b", "c"]
    docs = [
        "各有各的好处",
        "各有各的好处和局限",
        "hello again",
        "hello world",
        "书桌上的笔",
        "桌上的笔和纸",
    ]
    rows = [
        {
            "configured_model": labels[i // 2],
            "features": {"control_terms": term_counts(d)},
        }
        for i, d in enumerate(docs)
    ]
    trained = fit_terms(rows, labels)
    matrix = DictVectorizer().fit_transform([term_counts(d) for d in docs])
    x = TfidfTransformer(sublinear_tf=True).fit_transform(
        matrix[:, matrix.getnnz(axis=0) >= 2]
    )
    ref = LogisticRegression(C=6, max_iter=500, random_state=42).fit(
        x, [i // 2 for i in range(6)]
    )
    for text, logits in zip(docs, ref.decision_function(x), strict=True):
        assert term_logits(trained, term_counts(text)) == pytest.approx(logits)


def test_grouped_fit_selects_generalizing_features_and_excludes_prompt_metadata(
    panel, fitted
):
    model, report = fitted
    assert report["folds"] == 4 and report["rows"] == 32
    assert report["methods"]["canberra_10"]["answered"] == 0
    assert report["methods"][model["method"]]["correct"] == 32
    assert model["method"] == "shrunken_centroid"
    assert not set(model["domains"]["zh"]["columns"]) & {
        "question_coverage",
        "json_valid",
    }
    query = deepcopy(panel["samples"][3]["features"])
    result = predict_reference(json.loads(json.dumps(model)), query)
    assert result["label"] == "d" and result["decision_gap"] > 0
    assert (
        result["score_kind"] == "nearest_structure_similarity" and result["score"] == 1
    )
    query["behavior"].update(question_coverage=-999, json_valid=-2, configured_model=5)
    query.update(
        metadata={"configured_model": "a"}, prompt_id="outside", semantic=[5.0]
    )
    assert predict_reference(model, query) == result
    assert predict_reference(model, query | {"language": "en"}) is None
    assert predict_reference(model, query | {"usable_tokens": 31}) is None
    assert predict_reference(model, query | {"version": "outdated"}) is None
    del query["behavior"]["function_0"]
    assert predict_reference(model, query) is None


def test_groups_never_split_related_prompts_families_or_calls(panel):
    rows = deepcopy(panel["samples"])
    rows[0]["family_id"] = rows[8]["family_id"]
    rows[8]["batch_id"] = rows[16]["batch_id"]
    folds = _groups(rows)
    assert sorted(map(len, folds)) == [8, 24]
    for field in ("prompt_id", "family_id", "fold_group", "batch_id"):
        assert {s[field] for s in folds[0]}.isdisjoint(s[field] for s in folds[1])
    with pytest.raises(ValueError, match="complete controlled development"):
        fit_reference(panel | {"split": "holdout"})


def test_pure_python_export_matches_sklearn_decision_values(panel):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.svm import LinearSVC

    rows = panel["samples"]
    labels = sorted({r["configured_model"] for r in rows})
    methods = {
        "logistic_l2": LogisticRegression(C=0.2, max_iter=1000, random_state=42),
        "linear_svm": LinearSVC(C=0.1, max_iter=5000, random_state=42, dual="auto"),
    }
    domains = _fit_domains(rows, labels, methods)
    for method, estimator in methods.items():
        d = domains[method]["zh"]
        x = np.asarray(
            [[r["features"]["behavior"].get(k, 0) for k in d["columns"]] for r in rows]
        )
        x = np.clip((x - d["mean"]) / d["scale"], -8, 8)
        y = [labels.index(r["configured_model"]) for r in rows]
        estimator.fit(x, y)
        expected = sorted(estimator.decision_function(x[:1])[0], reverse=True)
        vote = _rank(method, d, labels, rows[0]["features"])
        assert vote["decision_value"] == pytest.approx(expected[0])
        assert vote["decision_gap"] == pytest.approx(expected[0] - expected[1])


def test_atomic_bound_reference_uses_learned_results_and_rejects_modified_source(
    tmp_path, panel, fitted
):
    model, _ = fitted
    doc = deepcopy(panel)
    doc["samples"].reverse()
    assert artifact_matches(model, doc)
    doc["style_model"] = model
    target = doc["samples"][0]["features"]
    directory = tmp_path / "references"
    directory.mkdir()
    path = directory / "reply-controls-v1.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with sqlite3.connect(tmp_path / "test.sqlite3") as db:
        index = SimpleNamespace(db=db, settings=DEFAULTS | {"monitor_enabled": True})
        assert reference_match(index, target) == predict_reference(model, target)
        doc["samples"][0]["features"]["behavior"]["function_0"] = 0.875
        assert not artifact_matches(model, doc)
        replacement = directory / "replacement.json"
        replacement.write_text(json.dumps(doc), encoding="utf-8")
        replacement.replace(path)
        structural = reference_match(index, target)
        assert structural["config_count"] == 4 and "method" not in structural


def test_temperature_uses_grouped_heldout_logits_and_keeps_ranking(
    panel, fitted, monkeypatch
):
    import numpy as np

    from amo.ml import model as native_model

    rows = panel["samples"]
    labels = fitted[0]["labels"]
    method = "logistic_l2"
    frozen = {k: v for k, v in fitted[0].items() if k != "artifact_sha256"}
    frozen.update(method=method, domains=_fit_domains(rows, labels, [method])[method])
    frozen["artifact_sha256"] = _digest(frozen)
    sample = rows[0]["features"]
    full = _rank(
        method, frozen["domains"]["zh"], labels, sample, include_decisions=True
    )
    held_in = [s for s in rows if s["fold_group"] != rows[0]["fold_group"]]
    fold_domain = _fit_domains(held_in, labels, [method])[method]["zh"]
    held_out = _rank(method, fold_domain, labels, sample, include_decisions=True)
    expected = held_out["candidate_decisions"][0]
    assert expected != pytest.approx(full["candidate_decisions"][0])

    def verify_oof(raw, y):
        assert raw.shape == (32, 4)
        np.testing.assert_allclose(raw[np.arange(len(y)), y], expected)
        return 2.0

    monkeypatch.setattr(native_model, "fit_temperature", verify_oof)
    calibrated = calibrate_reference(panel, frozen)
    assert (
        calibrated["calibration"]["folds"] == 4
        and calibrated["calibration"]["oof_rows"] == 32
    )
    assert artifact_matches(calibrated, panel) and artifact_matches(frozen, panel)
    assert calibrated["calibration"]["parent_sha256"] == frozen["artifact_sha256"]
    old = predict_reference(frozen, sample)
    upgraded = predict_reference(calibrated, sample)
    shares = upgraded.pop("candidate_shares")
    assert old == upgraded and "candidate_shares" not in old
    logits = full["candidate_decisions"]
    factor = sum(math.exp(v / 2.0) for v in logits)
    assert shares == pytest.approx(
        {k: math.exp(v / 2.0) / factor for k, v in zip(labels, logits, strict=True)}
    )
    assert sum(shares.values()) == pytest.approx(1.0)
    tied = deepcopy(calibrated)
    tied["domains"]["zh"]["intercept"] = [1e30] * 4
    prediction = predict_reference(tied, sample)
    assert prediction["candidate_shares"] == dict.fromkeys(labels, 0.25)
    assert prediction["labels"] == labels
    with pytest.raises(ValueError, match="complete controlled development"):
        calibrate_reference(panel | {"split": "blind"}, frozen)
    invalid = calibrated | {
        "calibration": calibrated["calibration"] | {"temperature": 0}
    }
    assert predict_reference(invalid, sample) == old


def test_fixed_logistic_refits_an_expanded_candidate_panel(panel):
    new_panel = deepcopy(panel)
    for row in panel["samples"]:
        if row["configured_model"] == "d":
            extra = deepcopy(row)
            extra.update(configured_model="e", batch_id=row["batch_id"] + "-e")
            extra["features"]["behavior"].update(function_3=0, function_4=0.1)
            new_panel["samples"].append(extra)
    model = fit_calibrated_reference(new_panel)
    assert model["method"] == "logistic_l2" and artifact_matches(model, new_panel)
    assert model["calibration"]["oof_rows"] == 40
    vote = predict_reference(model, new_panel["samples"][-1]["features"])
    shares = vote["candidate_shares"]
    assert set(shares) == {"a", "b", "c", "d", "e"}
    assert vote["label"] == max(shares, key=shares.get) == "e"
    assert sum(shares.values()) == pytest.approx(1.0)
