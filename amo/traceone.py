"""Local Python port of TraceOne identifyCodex, frozen Codex Low profile.

TraceOne contributors (MIT), derived in part from ModelTrace. See
models/traceone/{LICENSE,ModelTrace-LICENSE} and docs/probes.md.
Inputs are isolated challenge answers. Never read conversation text or model IDs.
"""

import hashlib
import json
import math
import unicodedata
from collections import Counter
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "models" / "traceone"
REVISION = "codex-astra63-v1"
_HASHES = {
    "identity-pairs48-v1.txt": "81dbf47a9fe19db4e8d13457992c150b8c667322fa82d076f4d82ef2d2e09dab",
    "pairs48-v1.json": "d9bfe53e0b70fb0da7567c06d4f226144e066d980c3cfc0a3dd61f0f36543d84",
    "astra63-v1.json": "c15938e8fb7461b0344561ec3e671f8f1e8c2c7c2896b44831c9c20aaf62610a",
}
_SIZE = 48


def _asset(name):
    path = ROOT / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError("TraceOne asset unavailable")
    data = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != _HASHES[name]:
        raise ValueError("TraceOne asset checksum mismatch")
    return data.decode("utf-8")


def _point(numbers, brands):
    positive = [n for n in numbers if n]
    n = len(positive)
    hist = {k: math.sqrt(v / n) for k, v in Counter(positive).items()}
    blocks = [0] * 40
    for i, x in enumerate(numbers):
        if x:
            blocks[10 * (i // 12) + x % 10] += 1
    return numbers, brands, hist, [math.sqrt(k / n) for k in blocks]


def _mean(xs):
    return sum(xs) / len(xs)


def _top(xs, k):
    return _mean(sorted(xs, reverse=True)[:k])


def _normalize(xs):
    mean = _mean(xs)
    sd = max(math.sqrt(_mean([(v - mean) ** 2 for v in xs])), 1e-9)
    return [(v - mean) / sd for v in xs]


def _book(rank):
    refs = [
        _point(p["number"], p["brand"]) for p in (rank.get("refs") or rank["points"])
    ]
    groups = [
        [i for i, label in enumerate(rank["labels"]) if label == r]
        for r in rank["routes"]
    ]
    totals = [Counter(p[1][j] for p in refs) for j in range(_SIZE)]
    all_nums = Counter(n for r in refs for n in r[0] if n)
    prior = [0] + [(all_nums[n] + 1) / (all_nums.total() + 355) for n in range(1, 356)]
    by_brand, mode, num_log = [], [], []
    for ids in groups:
        columns = [Counter(refs[i][1][j] for i in ids) for j in range(_SIZE)]
        by_brand.append(columns)
        mode.append(_mean([max(c.values()) / len(ids) for c in columns]))
        counts = Counter(n for i in ids for n in refs[i][0] if n)
        denom = counts.total() + 200
        num_log.append(
            [0]
            + [
                math.log((counts[n] + 200 * p) / (denom * p))
                for n, p in enumerate(prior)
                if n
            ]
        )
    rank.update(
        refs=refs,
        groups=groups,
        totals=totals,
        by_brand=by_brand,
        mode=mode,
        num_log=num_log,
    )


@lru_cache(maxsize=1)
def _bank():
    data = json.loads(_asset("pairs48-v1.json"))
    ext = json.loads(_asset("astra63-v1.json"))
    prompt = _asset("identity-pairs48-v1.txt")
    if data["schema"] != "traceone-pairs48-v1" or len(data["ranges"]) != _SIZE:
        raise ValueError("Invalid TraceOne asset")
    for part in ("legacy", "expanded"):
        _book(data[part]["rank"])
    rank = data["expanded"]["rank"]
    rank["idx"] = {name: i for i, name in enumerate(rank["keys"])}
    for pair in data["legacy"]["pairs"]:
        pair["kind"] = pair["params"][0]
        pair["coef"] = dict(zip(pair["keys"], pair["coef"], strict=True))
    data.pop("strict", None)  # Research-only holdout branch, never production.
    return data, ext, prompt


def info():
    data, ext, _ = _bank()
    return {
        "revision": REVISION,
        "models": [*data["legacy"]["rank"]["routes"], ext["route"]],
    }


def prompt():
    return _bank()[2]


def _clean(pair, data):
    if not isinstance(pair, list) or len(pair) != 2:
        return None
    n, name = pair
    if type(n) is not int or abs(n) >= 2**53 or not isinstance(name, str):
        return None
    if not 1 <= len(name.strip()) <= 80 or any(c in name for c in "\r\n|;"):
        return None
    norm = "".join(
        data["casefold"].get(c, c.lower()) for c in unicodedata.normalize("NFKD", name)
    )
    brand = "".join(c for c in norm if c.isalnum())
    return (n, brand) if any(c.isalpha() for c in brand) else None


def _align(pairs, data, limit):
    numbers = [
        n if lo <= n <= hi else 0
        for (n, _), (lo, hi) in zip(pairs, data["ranges"], strict=True)
    ]
    if numbers.count(0) <= limit:
        return _point(numbers, [b for _, b in pairs])


def _parse(text, data):
    """Return aligned candidate(s) and whether one missing field was inferred."""
    text = text.strip()
    fenced = text.startswith("```") and text.endswith("```")
    if fenced:
        text = text[:-3].partition("\n")[2].strip()
    try:
        grid = json.loads(text)
    except json.JSONDecodeError:
        lines = [line.strip() for line in text.split("\n")]
        if fenced or len(lines) != 50 or lines[0] != "[" or lines[-1] != "]":
            return [], False
        pairs = []
        invalid = 0
        for i, line in enumerate(lines[1:-1]):
            if i < 47:
                if not line.endswith(","):
                    return [], False
                line = line[:-1].rstrip()
            if not line.startswith("[") or not line.endswith("]"):
                return [], False
            try:
                pair = _clean(json.loads(line), data)
            except json.JSONDecodeError:
                invalid += 1
                pair = (0, "")
            if not pair:
                return [], False
            pairs.append(pair)
        if invalid == 1 and (point := _align(pairs, data, 7)):
            return [point], True
        return [], False
    if not isinstance(grid, list) or len(grid) not in (47, 48):
        return [], False
    pairs = [_clean(p, data) for p in grid]
    if not all(pairs):
        return [], False
    if len(pairs) == 48:
        point = _align(pairs, data, 6)
        return ([point] if point else []), False
    options = []
    if not fenced:
        for i in range(_SIZE):
            point = _align([*pairs[:i], (0, ""), *pairs[i:]], data, 7)
            if point:
                val = sum(
                    math.log(
                        (c.get(b, 0) + 0.5) / (sum(c.values()) + 0.5 * (len(c) + 1))
                    )
                    - (0 if n else 2)
                    for c, b, n in zip(
                        data["legacy"]["profiles"], point[1], point[0], strict=True
                    )
                    if b
                )
                options.append((val, point))
    best = max((val for val, _ in options), default=0)
    return [p for val, p in options if val >= best - 2], True


def _similarity(a, b):
    pairs = [(x, y) for x, y in zip(a[0][:12], b[0][:12]) if x and y]
    n = max(1, len(pairs))
    hits = sum(x == y for x, y in pairs)
    digits = sum(x // u % 10 == y // u % 10 for x, y in pairs for u in (1, 10, 100))
    hist = sum(q * b[2].get(k, 0) for k, q in a[2].items())
    blocks = sum(x * y for x, y in zip(a[3], b[3]))
    return 0.15 * hits / n + 0.25 * digits / (3 * n) + 0.45 * hist + 0.15 * blocks


def _features(point, kind, scale):
    numbers, brands = point[:2]
    for i, brand in enumerate(brands):
        if brand:
            yield f"brand{i}={brand}", 1
    if kind == "brand":
        return
    for i, n in enumerate(numbers):
        yield f"x{i}={n}", scale
        for u in (1, 10, 100):
            yield f"d{i}-{u}={n // u % 10}", scale * 0.7
        yield f"band{i}={n // 30}", scale * 0.6
    for i, (x, y) in enumerate(pairwise(numbers)):
        yield f"jump{i}={(y - x) // 40}", scale * 0.6
    for n, count in Counter(numbers).items():
        yield f"n={n}", scale * count


def _logit(pair, p):
    return pair["intercept"] + sum(
        v * pair["coef"].get(k, 0) for k, v in _features(p, pair["kind"], 1)
    )


def _classify(p, model, partial=False):
    m = model["rank"]
    nums, brands = p[:2]
    expanded = "alpha" in model
    mix = m["mix"] if expanded else m["params"][0]
    raw = [0.0] * len(m["routes"])
    b, n = [], []
    for ref, dual in zip(m["refs"], m["dual"], strict=True):
        b.append(sum(v == w for v, w in zip(brands, ref[1])) / (_SIZE - int(partial)))
        n.append(_similarity(p, ref))
        sim = math.exp(mix * b[-1] + (1 - mix) * n[-1] - 1)
        for j, coef in enumerate(dual):
            raw[j] += sim * coef
    prior = [
        (c[name] + 0.25) / (len(b) + 0.25 * (len(c) + 1))
        for name, c in zip(brands, m["totals"])
    ]
    ll, ratio, num, near = [], [], [], []
    for j, ids in enumerate(m["groups"]):
        scores = [
            ((c[name] + 2 * w) / (len(ids) + 2), w)
            for name, w, c in zip(brands, prior, m["by_brand"][j])
            if name
        ]
        ll.append(sum(math.log(v) for v, _ in scores) / _SIZE)
        ratio.append(sum(math.log(v / w) for v, w in scores) / _SIZE)
        num.append(sum(m["num_log"][j][x] for x in nums) / (_SIZE - nums.count(0)))
        near.append(_top([b[i] for i in ids], 5 if expanded else 3))
    zz, rz = _normalize(raw), _normalize(ratio)
    if expanded:
        x = [
            (m["idx"][k], v) for k, v in _features(p, m["kind"], 0.35) if k in m["idx"]
        ]
        lr = [
            offset + sum(coef[i] * v for i, v in x)
            for offset, coef in zip(m["intercept"], m["coef"])
        ]
        a = model["alpha"]
        rank = [
            a * x + (1 - a) * y + 0.20 * z for x, y, z in zip(_normalize(lr), zz, rz)
        ]
    else:
        rank = [x + m["params"][2] * y for x, y in zip(zz, rz)]
    j = rank.index(max(rank))
    closed = m["routes"][j]

    def gap(xs):
        return xs[j] - max(xs[:j] + xs[j + 1 :])

    values = [raw[j], gap(raw), gap(rank), ll[j], ratio[j], gap(ratio), near[j]]
    if expanded:
        values = [lr[j], gap(lr), *values, gap(near), num[j]]
    else:
        closest = _top([n[i] for i in m["groups"][j]], 3)
        values.extend(
            [
                near[j] - m["mode"][j],
                near[j] - max(b),
                num[j],
                gap(num),
                closest,
                closest - max(n),
            ]
        )
    guard = model["guard"]
    total = guard["coefficients"][-1]
    for val, mu, sd, coef in zip(
        values, guard["center"], guard["scale"], guard["coefficients"][:-1], strict=True
    ):
        total += (val - mu) / sd * coef
    probability = 1 / (1 + math.exp(-max(-700, total)))
    return (closed if probability >= guard["threshold"] else None), closed


def _extension(p, model):
    nums, brands = p[:2]
    if _SIZE - nums.count(0) < model["minimumNumbers"]:
        return False
    weights = model["weights"]
    margin = model["intercept"]
    for i, (n, brand) in enumerate(zip(nums, brands)):
        margin += weights.get(f"b{i}:{brand}", 0)
        if n:
            margin += 0.45 * weights.get(f"n{n}", 0)
            margin += 0.32 * weights.get(f"d{i}:{n % 10}", 0)
            margin += 0.48 * weights.get(f"x{i}:{n}", 0)
            margin += 0.28 * weights.get(f"t{i}:{n // 30}", 0)
    if margin < model["margin"]:
        return False
    hits = [sum(a == b for a, b in zip(brands, ref)) for ref in model["refs"]]
    return _top(hits, 3) >= model["minimumBrands"]


def _identify(points, partial, data, ext):
    if not points:
        return None
    if partial:
        labels = {_classify(p, data["legacy"], True)[0] for p in points}
        return labels.pop() if len(labels) == 1 else None
    p = points[0]
    if _extension(p, ext):
        return ext["route"]
    label, closed = _classify(p, data["legacy"])
    for pair in data["legacy"]["pairs"]:
        if label in pair["pair"]:
            score = _logit(pair, p)
            if score >= pair["cut"] + 0.20:
                label = pair["pair"][1]
            elif score <= pair["cut"] - 0.20:
                label = pair["pair"][0]
    if label is None and _classify(p, data["expanded"])[0] == closed:
        label = closed
    if label in ("gpt-6-astra", "gpt-6.1-sol"):
        family = data["family"]
        shift = _logit(family, p) - family["center"]
        if abs(shift) >= family["margin"]:
            label = "gpt-6.1-sol" if shift > 0 else "gpt-6-astra"
    return label


def analyze(text):
    """A frozen accept/unknown decision. Never turn classifier support into confidence."""
    data, ext, _ = _bank()
    if not isinstance(text, str) or len(text) > 32000:
        raise ValueError("invalid challenge answer")
    try:
        points, partial = _parse(text, data)
    except (RecursionError, ValueError):
        points, partial = [], False
    label = _identify(points, partial, data, ext)
    return {
        "revision": REVISION,
        "status": ("ok" if label else "unknown") if points else "invalid",
        "label": label,
        "used": _SIZE - points[0][0].count(0) if points else 0,
        "partial": partial,
    }
