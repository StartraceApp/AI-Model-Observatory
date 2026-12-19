import json
from copy import deepcopy

import pytest

from amo.ml.features import extract
from amo.reply_forest import fit_forest, predict_forest
from amo.reply_style import CLIP


@pytest.fixture(scope="module")
def panel():
    labels = ["third", "first", "second"]
    sample = extract("The first paragraph explains the expected results. " * 7)
    rows = []
    for q in range(8):
        for i, label in enumerate(labels):
            f = deepcopy(sample)
            f["language"] = "zh" if q < 4 else "en"
            f["behavior"].update(
                function_0=(q + i % 2) / 12,
                question_coverage=i,
                json_valid=i,
                configured_model=i,
                shape_untrusted=i,
            )
            if i == 1:
                f["behavior"]["shape_dd"] = 0.125
            rows.append({"configured_model": label, "prompt_id": str(q), "features": f})
    return rows, labels, fit_forest(rows, labels)


def test_export_matches_sklearn_including_mixed_leaves(panel):
    import numpy as np
    from sklearn.ensemble import ExtraTreesClassifier
    from sklearn.preprocessing import StandardScaler

    rows, labels, original = panel
    forest = json.loads(json.dumps(original, allow_nan=False))
    # Classes 0 and 2 are indistinguishable. Label-bearing fields must be ignored.
    assert forest["columns"] == ["function_0", "shape_dd"]
    assert forest["classes"] == len(labels)
    values = np.array(
        [
            [row["features"]["behavior"].get(k, 0) for k in forest["columns"]]
            for row in rows
        ]
    )
    scale = StandardScaler().fit(values)
    x = scale.transform(values).clip(-CLIP, CLIP).astype(np.float32)
    y = [labels.index(row["configured_model"]) for row in rows]
    classifier = ExtraTreesClassifier(n_estimators=300, random_state=42).fit(x, y)
    queries = [deepcopy(row["features"]) for row in rows]
    for features in queries:
        features["behavior"]["function_0"] += 0.027
    expected = classifier.predict_proba(scale.transform(values + [0.027, 0]))
    actual = [predict_forest(forest, f) for f in queries]
    np.testing.assert_allclose(actual, expected, atol=1e-14)
    assert any(0 < v[0] < 1 and v[0] == v[2] for v in actual)
    assert predict_forest(forest, queries[0] | {"usable_tokens": 31}) is None
    assert predict_forest(forest, queries[0] | {"version": "other"}) is None
    del queries[0]["behavior"]["function_0"]
    assert predict_forest(forest, queries[0]) is None


def test_float32_input_and_damaged_tree_guards(panel):
    rows, _, trained = panel
    f = deepcopy(rows[0]["features"])
    f["behavior"]["function_0"] = 1 + 2**-26
    forest = trained | {
        "columns": ["function_0"],
        "mean": [0],
        "scale": [1],
        "trees": [[[0, 1, 2], 0, 1]] * 300,
    }
    assert predict_forest(forest, f) == [1, 0, 0]
    assert predict_forest(forest | {"columns": ["configured_model"]}, f) is None
    assert predict_forest(forest | {"scale": [0]}, f) is None
    for bad in (
        [],
        [-1],
        [3],
        [[0, 0, 0], 0, 1],
        [[0, 0, 3], 0, 1],
        [[-1, 1, 2], 0, 1],
        [[0, float("nan"), 2], 0, 1],
        [{"p": [1, 1, 0]}],
    ):
        assert predict_forest(forest | {"trees": [bad] * 300}, f) is None


def test_no_partial_prompt_or_label_leakage(panel):
    rows, labels, _ = panel
    with pytest.raises(ValueError, match="complete training panels"):
        fit_forest(rows[:2], labels)
    with pytest.raises(ValueError, match="distinct candidate"):
        fit_forest(rows, labels + [labels[0]])
