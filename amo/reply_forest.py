"""Fit a pooled text-only Extra Trees model and score its data-only JSON offline."""

import math
import re
from array import array

from .ml.features import VERSION, _behavior

_TREES = 300
_DENSE = frozenset(_behavior("Hello.", ""))
_SPARSE = re.compile(
    r"shape_[dhwsp]{2,3}|python_(?:invalid|parsed|FunctionDef|ClassDef|For|If|Try|ListComp)"
)


def _export_tree(tree):
    # Preorder puts the left child immediately after the split. Most leaves
    # are pure. Preserve mixtures when different labels have identical inputs.
    nodes = []
    for i, left in enumerate(tree.children_left):
        if left >= 0:
            if left != i + 1:
                raise ValueError("expected a depth-first tree")
            nodes.append(
                [
                    int(tree.feature[i]),
                    float(tree.threshold[i]),
                    int(tree.children_right[i]),
                ]
            )
        else:
            mass = tree.value[i, 0]
            if (mass > 0).sum() == 1:
                nodes.append(int(mass.argmax()))
            else:
                nodes.append({"p": (mass / mass.sum()).tolist()})
    return nodes


def fit_forest(rows, labels):
    """Pool only complete prompt panels. Feature selection and scaling use training rows."""
    import numpy as np
    from sklearn.ensemble import ExtraTreesClassifier
    from sklearn.preprocessing import StandardScaler

    from .ml.model import vector
    from .reply_style import CLIP, EXCLUDED, _eligible_panels

    if len(labels) < 2 or len(set(labels)) != len(labels):
        raise ValueError("expected distinct candidate labels")
    samples, y = [], []
    for panels in _eligible_panels(rows, labels).values():
        for panel in panels:
            for i, label in enumerate(labels):
                for row in panel[label].values():
                    style = vector({"features": row["features"]}, "A", None)
                    for name in EXCLUDED:
                        style.pop(name, None)
                    samples.append(style)
                    y.append(i)
    if not samples:
        raise ValueError("no complete training panels")
    columns = sorted(set().union(*(s.keys() for s in samples)))
    raw = np.asarray([[s.get(k, 0) for k in columns] for s in samples], dtype=float)
    scale = StandardScaler().fit(raw)
    keep = scale.var_ > 1e-12
    if not keep.any():
        raise ValueError("no varying text features")
    x = np.clip(scale.transform(raw)[:, keep], -CLIP, CLIP).astype(np.float32)
    model = ExtraTreesClassifier(n_estimators=_TREES, random_state=42).fit(x, y)
    return {
        "version": VERSION,
        "classes": len(labels),
        "columns": [k for k, use in zip(columns, keep, strict=True) if use],
        "mean": scale.mean_[keep].tolist(),
        "scale": scale.scale_[keep].tolist(),
        "trees": [_export_tree(estimator.tree_) for estimator in model.estimators_],
    }


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def predict_forest(forest, features):
    """Return uncalibrated class shares in training label order, or None if unusable."""
    from .reply_style import CLIP, _geometry

    try:
        if (
            forest["version"] != VERSION
            or not _geometry(features)
            or features["language"] not in ("en", "zh", "mixed")
        ):
            return None
        n, trees = forest["classes"], forest["trees"]
        if type(n) is not int or not 2 <= n <= 4096 or len(trees) != _TREES:
            return None
        # sklearn casts inputs to float32 before comparing with float64 thresholds.
        x = array("f")
        for key, mean, scale in zip(
            forest["columns"], forest["mean"], forest["scale"], strict=True
        ):
            sparse = _SPARSE.fullmatch(key)
            if not sparse and key not in _DENSE:
                return None
            value = features["behavior"].get(key, 0 if sparse else None)
            if not all(map(_number, (value, mean, scale))) or scale <= 0:
                return None
            x.append(max(-CLIP, min(CLIP, (value - mean) / scale)))
        if not x:
            return None
        votes = [0.0] * n
        for tree in trees:
            pos = 0
            while True:
                node = tree[pos]
                if type(node) is int:
                    if not 0 <= node < n:
                        return None
                    votes[node] += 1
                    break
                if isinstance(node, dict):
                    p = node["p"]
                    if (
                        len(p) != n
                        or not all(_number(v) and 0 <= v <= 1 for v in p)
                        or not math.isclose(math.fsum(p), 1)
                    ):
                        return None
                    for j, v in enumerate(p):
                        votes[j] += v
                    break
                col, threshold, right = node
                # Both children must be strictly ahead of this node. This also
                # prevents loops when reading a damaged snapshot.
                if (
                    type(col) is not int
                    or not 0 <= col < len(x)
                    or not _number(threshold)
                    or type(right) is not int
                    or not pos + 1 < right < len(tree)
                ):
                    return None
                pos = pos + 1 if x[col] <= threshold else right
        return [v / _TREES for v in votes]
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        return None
