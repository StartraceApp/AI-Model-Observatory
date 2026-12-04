"""Offline generation and grading, with an explicitly enabled local scheduler."""

import json
import math
import re
from collections import defaultdict
from urllib.parse import urlsplit

import httpx

from amo.schema import safe_name
from amo.storage import Store

from .bank import DIMENSIONS, SPLITS, generate, public_item
from .sandbox import run_case

__all__ = [
    "DIMENSIONS",
    "SPLITS",
    "estimate",
    "generate",
    "grade",
    "next_difficulty",
    "profile",
    "public_item",
    "run_local",
    "select_item",
]


def _result(status, score=None, **details):
    return {"status": status, "score": score, "details": details}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _equal(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(right, list):
        return len(left) == len(right) and all(
            _equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _equal(left[k], v) for k, v in right.items()
        )
    return left == right


def grade(item, answer, *, sandbox=False):
    if not isinstance(answer, str) or len(answer) > 32768:
        return _result("invalid_output", 0.0)
    key = item["_key"]
    if item["dimension"] != "coding":
        try:
            value = json.loads(answer, object_pairs_hook=_unique)
            passed = _equal(value, key)
        except (ValueError, RecursionError):
            return _result("invalid_output", 0.0)
        return _result(
            "graded",
            float(passed),
            passed=passed,
            simulated_tools=item["dimension"] == "tools",
        )
    if not sandbox:
        return _result("sandbox_required")
    fenced = re.fullmatch(
        r"\s*\x60\x60\x60(?:python|py)?\s*\n(.*?)\n\x60\x60\x60\s*", answer, re.DOTALL
    )
    source = fenced[1] if fenced else answer
    passed = 0
    for case in key:
        try:
            status, actual = run_case(source, case["args"])
        except OSError:
            return _result("sandbox_unavailable")
        if status == "sandbox_unavailable":
            return _result(status)
        if status == "timeout":
            return _result(status)
        passed += int(status == "ok" and _equal(actual, case["expected"]))
    return _result("graded", passed / len(key), passed=passed, total=len(key))


def next_difficulty(history, initial=2):
    """A bounded staircase. Ignore missing grades and react to recent evidence."""
    completed = [r for r in history if r.get("score") is not None]
    if not completed:
        return min(5, max(1, initial))
    level = completed[-1]["difficulty"]
    recent = [r["score"] for r in completed if r["difficulty"] == level][-3:]
    rate = sum(recent) / len(recent)
    return min(5, max(1, level + int(rate >= 0.8) - int(rate < 0.4)))


def select_item(candidates, history):
    """Rank untried groups by expected Bernoulli information per input byte.

    Only training outcomes are eligible for adaptive item selection.
    """
    train = [
        r for r in history if r.get("split") == "train" and r.get("score") is not None
    ]
    used = {r.get("group") for r in history}

    def value(item):
        rows = [r for r in train if r["dimension"] == item["dimension"]]
        level = next_difficulty(rows)
        matched = [r["score"] for r in rows if r["difficulty"] == item["difficulty"]]
        p = (1 + sum(matched)) / (2 + len(matched))
        cost = max(1, len(item["prompt"].encode()))
        return (-abs(level - item["difficulty"]), p * (1 - p) / cost)

    eligible = [
        x for x in candidates if x["split"] == "train" and x["group"] not in used
    ]
    return max(eligible, key=value, default=None)


def profile(rows):
    groups = defaultdict(list)
    for row in rows:
        group = (row["dimension"], row["difficulty"], row["split"])
        groups[group].append(row.get("score"))
    return [
        {
            "dimension": d,
            "difficulty": k,
            "split": s,
            "attempts": len(scores),
            "graded": len(valid),
            "mean": sum(valid) / len(valid) if valid else None,
        }
        for (d, k, s), scores in sorted(groups.items())
        for valid in [[v for v in scores if v is not None]]
    ]


def estimate(
    items, max_output_tokens=512, input_per_million=None, output_per_million=None
):
    if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 32768:
        raise ValueError("invalid per-request output limit")
    for price in (input_per_million, output_per_million):
        if price is not None and (not math.isfinite(price) or price < 0):
            raise ValueError("invalid price")
    prompts = [len(x["prompt"].encode()) for x in items]
    approx = sum(math.ceil(n / 3) + 12 for n in prompts)
    output = len(prompts) * max_output_tokens
    cost = None
    if input_per_million is not None and output_per_million is not None:
        cost = (approx * input_per_million + output * output_per_million) / 1_000_000
    return {
        "requests": len(prompts),
        "estimated_input_tokens": approx,
        "max_output_tokens": output,
        "estimated_cost": cost,
        "input_estimator": "UTF-8 bytes / 3 + 12 per message; excludes hidden overhead",
    }


def _local_url(endpoint):
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is None
        or parsed.port == 0
        or parsed.path != "/v1/chat/completions"
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("use an explicit loopback HTTP chat completions URL and port")
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{parsed.port}/v1/chat/completions"


def require_active(store):
    with store.db() as db:
        if store.settings(db)["active_enabled"] is not True:
            raise PermissionError(
                "Enable active diagnostics in the local dashboard first."
            )


def _metadata(item):
    return {
        k: item[k]
        for k in (
            "id",
            "dimension",
            "difficulty",
            "split",
            "variant",
            "group",
            "family",
            "seed",
            "version",
        )
    }


def save_result(store, client, target, item, result):
    name = safe_name(target)
    if client not in {"local", "chatgpt", "codex"} or not name:
        raise ValueError("invalid client or target label")
    entry = _metadata(item)
    entry.update(
        client=client,
        target=name,
        item_id=entry.pop("id"),
        score=result["score"],
        status=result["status"],
    )
    entry["details"] = {
        k: v
        for k, v in result["details"].items()
        if k in {"passed", "total", "simulated_tools"} and type(v) in {int, float, bool}
    }
    with store.db(True) as db:
        if store.settings(db)["active_enabled"] is not True:
            raise PermissionError("Active diagnostics disabled. Result was not saved.")
        from amo.capability import append_score

        append_score(store, db, entry)
    return entry


def run_local(
    items,
    endpoint,
    model,
    *,
    confirmed=False,
    max_requests,
    max_output_tokens=512,
    transport=None,
    sandbox=False,
    adaptive=False,
    save=False,
    target=None,
):
    items = list(items)
    if confirmed is not True:
        raise PermissionError("explicit confirmation required")
    if (
        type(max_requests) is not int
        or max_requests < 1
        or not items
        or (len(items) > max_requests and not adaptive)
    ):
        raise ValueError("request budget exceeded or empty")
    if adaptive and any(x["split"] != "train" for x in items):
        raise ValueError("adaptive selection is limited to training items")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model required")
    url = _local_url(endpoint)
    estimate(items, max_output_tokens)
    if any(item["dimension"] == "coding" for item in items) and not sandbox:
        raise ValueError("coding requires explicit isolated grading")
    if save and not safe_name(target or model):
        raise ValueError("provide a non-sensitive target label")
    store = Store()
    results = []
    with httpx.Client(
        transport=transport, trust_env=False, follow_redirects=False, timeout=90
    ) as client:
        for index in range(min(max_requests, len(items))):
            item = select_item(items, results) if adaptive else items[index]
            if item is None:
                break
            require_active(store)
            meta = _metadata(item)
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": item["prompt"]}],
                "max_tokens": max_output_tokens,
                "stream": False,
            }
            try:
                # Do not retain server cookies across requests.
                client.cookies.clear()
                with client.stream("POST", url, json=payload) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes(chunk_size=16384):
                        data.extend(chunk)
                        if len(data) > 1_048_576:
                            raise ValueError("response too large")
                answer = json.loads(data)["choices"][0]["message"]["content"]
                if not isinstance(answer, str):
                    raise TypeError("missing answer")
                result = grade(item, answer, sandbox=sandbox)
            except (
                httpx.HTTPError,
                ValueError,
                TypeError,
                KeyError,
                IndexError,
                RecursionError,
            ):
                result = _result("request_failed")
            if save:
                save_result(store, "local", target or model, item, result)
            results.append(meta | result)
            if result["score"] is None:
                break
    return results
