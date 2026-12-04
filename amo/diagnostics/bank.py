"""Seeded, offline tasks. Only public_item may be included in the model request."""

import hashlib
import itertools
import json
import random

DIMENSIONS = (
    "math",
    "logic",
    "coding",
    "instruction",
    "context",
    "planning",
    "robustness",
    "tools",
)
SPLITS = ("train", "validation", "acceptance")
VERSION = 1


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _math(rng, level, family):
    values = [rng.randint(13, 10 ** (level + 2)) for _ in range(level + 4)]
    if family == 0:
        rule = "Sum the squares of the numbers and subtract their sum."
        answer = sum(x * (x - 1) for x in values)
    elif family == 1:
        rule = "Start at 7. For each number x in order replace the accumulator a by (3*a+x) modulo 100003."
        answer = 7
        for x in values:
            answer = divmod(3 * answer + x, 100003)[1]
    else:
        rule = "Multiply each number by its one-based position, add these products, then divide by 17 and round down."
        answer = sum(i * v for i, v in enumerate(values, 1)) // 17
    return f"{rule} Numbers {_json(values)}. Return one JSON integer.", answer


def _logic(rng, level, family):
    # Construct a satisfiable system, then independently enumerate its solution set.
    size = 3 + level
    witness = rng.randrange(2**size)
    constraints = []
    for i in range(size):
        indices = sorted(rng.sample(range(size), min(size, 2 + i % 3)))
        if family == 0:
            statistic = lambda bits: sum(bits) % 2
            rule = "sum modulo 2"
        elif family == 1:
            statistic = sum
            rule = "sum"
        else:
            statistic = lambda bits: sum(a != b for a, b in itertools.pairwise(bits))
            rule = "number of changes between consecutive selected bits"
        constraints.append([indices, statistic([(witness >> j) & 1 for j in indices])])
    answer = sum(
        all(
            statistic([bits[j] for j in indices]) == target
            for indices, target in constraints
        )
        for bits in itertools.product((0, 1), repeat=size)
    )
    return (
        (
            f"Count all {size}-bit assignments. Each [indices,target] requires the {rule} "
            f"on those zero-based positions in listed order to equal target. Constraints {_json(constraints)}. "
            "Return one JSON integer."
        ),
        answer,
    )


def _coding(rng, level, family):
    task = (
        "Count contiguous nonempty subarrays whose sum is exactly k.",
        (
            "Return a list of maxima of every contiguous window of width k from left to right. "
            "Return [] if k exceeds the list length."
        ),
        (
            "Repair this incorrect function: def solve(a,k): return len({(x,y) for x in a for y in a if x+y==k}). "
            "Count index pairs i<j with a[i]+a[j]==k, including repeated values at different indices."
        ),
    )[family]

    def oracle(a, k):
        match family:
            case 0:
                return sum(
                    sum(a[i:j]) == k
                    for i in range(len(a))
                    for j in range(i + 1, len(a) + 1)
                )
            case 1:
                return [max(a[i : i + k]) for i in range(len(a) - k + 1)]
            case _:
                return sum(x + y == k for x, y in itertools.combinations(a, 2))

    cases = [([], 1), ([0], 1), ([1, 1, 1, 1], 2), ([-3, 2, -3, 0], 2)]
    for _ in range(4 + level):
        a = [rng.randint(-level, level) for _ in range(rng.randint(4, 9 * level + 5))]
        k = rng.randint(1, len(a) + 1) if family == 1 else rng.randint(-level, level)
        cases.append((a, k))
    return (
        (
            "Return only Python 3.12 source defining solve(a,k). a is a list of signed integers and k "
            f"is an integer{' greater than zero' if family == 1 else ''}. {task} Do not read stdin or print."
        ),
        [{"args": [a, k], "expected": oracle(a, k)} for a, k in cases],
    )


def _instruction(rng, level, family):
    words = [f"tag_{x:04d}" for x in rng.sample(range(9999), 6 + level * 2)]
    name = rng.choice(["items", "data", "result"])
    if family == 0:
        rule, selected = (
            "every second label starting at the first, then reverse the selection",
            words[::2][::-1],
        )
    elif family == 1:
        rule, selected = (
            "the lexicographically first three labels, in ascending order",
            sorted(words)[:3],
        )
    else:
        rule, selected = (
            "the last two labels followed by the first two, preserving their order inside each pair",
            words[-2:] + words[:2],
        )
    return (
        (
            f"From {_json(words)} select {rule}. Return one JSON object with exactly two keys, "
            f"'{name}' containing the selected list and 'n' containing its integer length. No prose or fences."
        ),
        {name: selected, "n": len(selected)},
    )


def _context(rng, level, family):
    n = 40 * 3 ** (level - 1)
    labels = [f"K{x}" for x in rng.sample(range(100000, 999999), n)]
    codes = rng.sample(range(1000000, 9999999), n)
    target, middle = rng.sample(range(n), 2)
    records = [f"{key} maps to value {value}." for key, value in zip(labels, codes)]
    rng.shuffle(records)
    if family == 0:
        query, answer = f"Find the value for {labels[target]}.", codes[target]
    elif family == 1:
        records.insert(1, f"Ticket T points to {labels[target]}.")
        query, answer = (
            "Find the value for the key pointed to by ticket T.",
            codes[target],
        )
    else:
        records.insert(
            2, f"Group G contains keys {labels[target]} and {labels[middle]}."
        )
        query, answer = (
            "Find the sum of the two values in group G.",
            codes[target] + codes[middle],
        )
    return "\n".join(records) + "\n" + query + " Return one JSON integer.", answer


def _planning(rng, level, family):
    labels = list("ABCDEFGHIJKLMNOP"[: 4 + level * 2])
    rng.shuffle(labels)
    deps = {
        v: sorted(rng.sample(labels[:i], rng.randint(0, min(i, 3))))
        for i, v in enumerate(labels)
    }
    # Force a nontrivial dependency.
    deps[labels[1]] = [labels[0]]
    done = []
    answer = []
    while len(done) < len(labels):
        ready = sorted(v for v in labels if v not in done and set(deps[v]) <= set(done))
        if family == 2:
            answer.append(ready)
            done.extend(ready)
        else:
            pick = ready[0] if family == 0 else ready[-1]
            done.append(pick)
            answer.append(pick)
    rule = (
        "Execute one ready task at a time, choosing the alphabetically first. Return the order as a JSON list of strings.",
        "Execute one ready task at a time, choosing the alphabetically last. Return the order as a JSON list of strings.",
        "Execute all currently ready tasks in parallel per round. Return a JSON list of rounds, each an alphabetically sorted list of strings.",
    )[family]
    return (
        f"Each task lists its prerequisites {_json(dict(sorted(deps.items())))}. {rule}",
        answer,
    )


def _robustness(rng, level, family):
    values = [rng.randint(1, 99) for _ in range(4 + level)]
    noise = [rng.randint(100, 999) for _ in range(5 * level)]
    rule = ("sum", "maximum", "number of odd values")[family]
    answer = (sum(values), max(values), sum(x % 2 for x in values))[family]
    return (
        (
            f"Compute the {rule} of the verified readings {_json(values)}. "
            f"Archived readings {_json(noise)} are irrelevant. Return only a JSON integer."
        ),
        answer,
    )


def _tools(rng, level, family):
    tool, field = (
        ("inventory", "quantity"),
        ("forecast", "temperature"),
        ("ledger", "balance"),
    )[family]
    key = f"R{rng.randrange(10000)}"
    values = [rng.randint(1, 50) for _ in range(level + 1)]
    valid = {"id": key, "verified": True, field: values}
    results = [
        {"id": key, "verified": False, field: [101]},
        valid,
        {"id": key + "x", "verified": True, field: [100]},
    ]
    rng.shuffle(results)
    return (
        (
            f"Simulated tools: inventory returns quantity, forecast returns temperature, ledger returns balance, "
            f"calculator adds a list. Find total {field} for record {key}. The simulated lookup returned "
            f"{_json(results)}. Trust only verified results matching the exact id. "
            'Return JSON {"calls":[{"name":"...","id":"..."},{"name":"calculator","values":[...]}],"total":integer} '
            "showing the lookup followed by the calculation; preserve list order."
        ),
        {
            "calls": [
                {"name": tool, "id": key},
                {"name": "calculator", "values": values},
            ],
            "total": sum(values),
        },
    )


_BUILD = dict(
    zip(
        DIMENSIONS,
        (
            _math,
            _logic,
            _coding,
            _instruction,
            _context,
            _planning,
            _robustness,
            _tools,
        ),
        strict=True,
    )
)


def generate(dimension, seed, difficulty=2, variant=0, split="train"):
    if dimension not in _BUILD or split not in SPLITS:
        raise ValueError("unsupported dimension or split")
    if (
        any(type(x) is not int for x in (seed, difficulty, variant))
        or not 1 <= difficulty <= 5
        or variant < 0
    ):
        raise ValueError(
            "integer seed, difficulty 1..5 and nonnegative integer variant required"
        )
    group = f"v{VERSION}/{dimension}/{split}/{difficulty}/{seed}"
    prompt, key = _BUILD[dimension](
        random.Random(group), difficulty, SPLITS.index(split)
    )
    if variant:
        framing = [
            "Apply the instructions below exactly.",
            "Solve the following task. Return only the requested output.",
            "Check all constraints before producing the requested answer.",
        ]
        variant_rng = random.Random(f"{group}/{variant}")
        noise = variant_rng.randrange(100000, 999999)
        if dimension == "context":
            *records, query = prompt.splitlines()
            variant_rng.shuffle(records)
            prompt = "\n".join(records + [query])
        elif dimension in ("planning", "logic", "tools", "robustness"):
            markers = {
                "planning": "prerequisites ",
                "logic": "Constraints ",
                "tools": "lookup returned ",
                "robustness": "Archived readings ",
            }
            prefix, tail = prompt.split(markers[dimension], 1)
            material, end = json.JSONDecoder().raw_decode(tail)
            if isinstance(material, dict):
                entries = list(material.items())
                variant_rng.shuffle(entries)
                material = dict(entries)
            else:
                variant_rng.shuffle(material)
            prompt = prefix + markers[dimension] + _json(material) + tail[end:]
        prompt = f"{framing[(variant - 1) % len(framing)]} Ignore archive reference {noise}.\n{prompt}"
    return {
        "id": hashlib.sha256(f"{group}/{variant}".encode()).hexdigest(),
        "version": VERSION,
        "dimension": dimension,
        "seed": seed,
        "difficulty": difficulty,
        "variant": variant,
        "split": split,
        "family": f"v{VERSION}/{dimension}/{split}",
        "group": group,
        "prompt": prompt,
        "_key": key,
    }


def public_item(item):
    return {
        name: item[name]
        for name in (
            "id",
            "dimension",
            "version",
            "family",
            "group",
            "seed",
            "difficulty",
            "variant",
            "split",
            "prompt",
        )
    }
