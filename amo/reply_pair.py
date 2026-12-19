"""Optional sibling comparison. The total score of the two siblings is invariant."""

import math

LABELS = ["gpt-6.2-sol", "gpt-6.2-astra"]
_DENSE = [
    "log_chars",
    "type_ratio",
    "hapax",
    "entropy",
    "newlines",
    "space",
    "caps",
    "digits",
    "han",
    "unique_sentence_ratio",
    "sentence_chars_mean",
    "sentence_chars_sd",
    "sentence_chars_max",
    "paragraph_chars_mean",
    "paragraph_chars_sd",
    "paragraph_chars_max",
    "word_chars_mean",
    "word_chars_sd",
    "word_chars_max",
    "heading",
    "list",
    "numbered",
    "quote",
    "table",
    "bold",
    "inline_code",
    "hesitation",
    "connection",
    "planning",
    "correction",
    "subordinate",
    "example",
    "repeat_2",
    "repeat_3",
    "code_blocks",
    "code_lines",
    "code_comments",
    "code_indent",
]
_KEYS = (
    _DENSE
    + [f"punct_{i}" for i in range(24)]
    + [f"function_{i}" for i in range(18)]
    + [
        "shape_" + k
        for k in [
            "hh",
            "hs",
            "sh",
            "hp",
            "ph",
            "pp",
            "sp",
            "hhh",
            "hhs",
            "hsh",
            "shh",
            "hhp",
            "hph",
            "phh",
            "hpp",
            "ppp",
            "pph",
            "hsp",
            "spp",
        ]
    ]
)


def shape_margin(model, features):
    raw = [float(features["behavior"].get(k, 0)) for k in _KEYS]
    raw.extend(
        (math.log1p(features["usable_tokens"]), float(features["language"] == "en"))
    )
    if model["version"] != 1 or not all(map(math.isfinite, raw)):
        raise ValueError("invalid structure input")
    values = [math.copysign(math.sqrt(abs(v)), v) for v in raw]
    return (
        math.fsum(
            max(-3.0, min(3.0, (v - centre) / scale)) * weight
            for v, centre, scale, weight in zip(
                values, model["center"], model["scale"], model["weight"], strict=True
            )
        )
        - model["threshold"]
    )


def lexical_margin(model, counts):
    """Input counts are ephemeral. The stored scalar has no recoverable vocabulary."""
    result = 0.0
    for head in model["heads"]:
        square = total = 0.0
        for key, count in counts.items():
            row = head["weights"].get(key)
            if not row:
                continue
            mode = head["mode"]
            if mode == "binary":
                freq = 1.0
            elif mode == "sqrt":
                freq = math.sqrt(count)
            elif mode == "rate":
                freq = min(6, count)
            elif mode == "tf":
                freq = 1 + math.log(count)
            else:
                raise ValueError("unknown frequency transform")
            v = freq * row[0]
            square += v * v
            total += v * row[1]
        if square:
            result += head["weight"] * (head["bias"] + total / math.sqrt(square))
    return result


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def _tree_input(model, features, counts):
    columns = model["columns"]
    if {"question_coverage", "json_valid"}.intersection(columns):
        raise ValueError("non-text column")
    values = [features["behavior"].get(key, 0) for key in columns]
    values.extend((features["usable_tokens"], int(features["language"] == "en")))
    values.extend(counts.get(key, 0) for key in model["terms"])
    if not all(map(_finite, values)):
        raise ValueError("invalid tree input")
    return values


def _tree_sum(values, bias, trees):
    """Sum regression-tree leaves. Child indices must advance in preorder."""
    if not _finite(bias):
        raise ValueError("invalid tree bias")
    total = bias
    for tree in trees:
        index = 0
        while len(tree[index]) == 4:
            column, threshold, left, right = tree[index]
            if (
                type(column) is not int
                or not 0 <= column < len(values)
                or not _finite(threshold)
                or type(left) is not int
                or type(right) is not int
                or not index < left < right < len(tree)
            ):
                raise ValueError("invalid tree split")
            index = left if values[column] <= threshold else right
        (leaf,) = tree[index]
        if not _finite(leaf):
            raise ValueError("invalid tree leaf")
        total += leaf
    return total


def boosted_scores(model, features, counts):
    """Evaluate a separate set of trees for each column of the full catalog."""
    values = _tree_input(model, features, counts)
    return [
        _tree_sum(values, bias, trees)
        for bias, trees in zip(model["bias"], model["trees"], strict=True)
    ]


def _boosted_margin(model, features, counts):
    return _tree_sum(
        _tree_input(model, features, counts), model["bias"], model["trees"]
    )


def catalog_margin(pair, features, counts):
    """Only a scalar goes into the reply record. A broken head is optional."""
    try:
        if pair["version"] != 1 or pair["labels"] != LABELS:
            return None
        value = lexical_margin(pair, counts)
        for model in pair["boosters"]:
            value += model["weight"] * _boosted_margin(model, features, counts)
        if _finite(value):
            return value
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        ArithmeticError,
    ):
        pass
    return None


def refine_catalog(shares, pair, evidence):
    """Split the same combined mass after the specialist blend, in label order."""
    sol, astra = LABELS
    try:
        if pair["version"] != 1 or pair["labels"] != LABELS:
            return
        weight, score = pair["base_weight"], evidence["pair"]
        if not _finite(weight) or not 0 <= weight <= 1 or not _finite(score):
            return
        a, b = shares[sol], shares[astra]
        margin = weight * (math.log(a) - math.log(b)) + score
        if not math.isfinite(margin):
            return
        ratio = math.exp(-abs(margin))
        high = (a + b) / (1 + ratio)
        low = high * ratio
        shares[sol], shares[astra] = (high, low) if margin >= 0 else (low, high)
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return


def replace_margin(logits, indices, margin):
    i, j = indices
    if (
        i == j
        or not all(type(k) is int and 0 <= k < len(logits) for k in (i, j))
        or not math.isfinite(margin)
    ):
        raise ValueError("invalid pair")
    z = logits.copy()
    total = max(z[i], z[j]) + math.log1p(math.exp(-abs(z[i] - z[j])))
    remainder = total - math.log1p(math.exp(-abs(margin)))
    z[i] = remainder + min(0.0, margin)
    z[j] = remainder - max(0.0, margin)
    return z


def apply_pair(model, features, combined, structure, wording):
    """Same conditional split for inference, structure-only and wording-only views."""
    try:
        value = features["style_evidence"]["pair"]
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError("missing pair evidence")
        indices = model["indices"]
        i, j = indices
        word = model["lexical_weight"] * value + model["base_weight"] * (
            combined[i] - combined[j]
        )
        shape = model["shape_weight"] * shape_margin(model["shape"], features)
        return (
            replace_margin(combined, indices, word + shape),
            replace_margin(structure, indices, shape),
            replace_margin(wording, indices, word),
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        ArithmeticError,
    ):
        return combined, structure, wording
