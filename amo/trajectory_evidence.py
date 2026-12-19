"""Descriptive tool evidence. Never contribute a model vote or trigger a probe."""

from collections import Counter
from itertools import pairwise
from math import fsum, log2, sqrt

# Explicit names only. In particular, write_stdin may supply input or poll a
# process. A wrapper does not establish which (if any) inner tool was invoked.
_NAMES = {
    "run": (
        "run",
        "exec_command",
        "shell",
        "shell_command",
        "command",
        "command_execution",
    ),
    "wait": ("wait", "wait_agent"),
    "continue": ("write_stdin", "continue"),
    "edit": ("edit", "apply_patch", "file_change", "write_file"),
    "test": ("test", "pytest", "lint"),
    "read": ("read", "read_file", "list_files"),
    "image": ("image", "view_image"),
    "search": ("search", "web_search"),
    "plan": ("plan", "update_plan"),
    "wrapper": ("exec", "mcp", "mcp_tool_call", "code_mode"),
    "other": ("other",),
}
_KIND = {name: kind for kind, names in _NAMES.items() for name in names}
_COARSE = {"unknown", "wrapper", "other"}
_LIMIT = 2048  # Tool cap in the Codex parser and Event schema.


def _key(s):
    return s.lower() if isinstance(s, str) and len(s) <= 128 else ""


def _event(item):
    if isinstance(item, str):
        name, status = item, ""
    elif isinstance(item, dict):
        name = item.get("kind") or item.get("name")
        status = _key(item.get("status"))
    else:
        return "unknown", None
    kind = _KIND.get(_key(name).removeprefix("functions."), "unknown")
    if status in {"error", "failed", "failure", "timeout"}:
        return kind, False
    if status in {"ok", "completed", "success", "succeeded"}:
        return kind, True
    return kind, None


def _count(value, cap=10**9):
    return type(value) is int and 0 <= value <= cap


def _meta(record):
    meta = record.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _input(record):
    if not isinstance(record, dict):
        return record
    if isinstance(record.get("tools"), (list, tuple)):
        return record["tools"]
    if "tool_sequence" in record:
        return record["tool_sequence"]
    if "tools" in record:
        return record["tools"]
    if "tool_count" in record:
        return record
    features = record.get("features")
    return features.get("tools") if isinstance(features, dict) else None


def _aggregate(tools, result):
    # The ml.features counters have coarser categories, including a broad
    # "edit" bucket. Never infer edit outcomes or test order from them.
    n = tools.get("tool_count")
    if not _count(n, _LIMIT) or n == 0:
        return
    counts = {k: tools.get("tool_" + k, 0) for k in _NAMES}
    result.update(source="summary", calls=n)
    if not all(_count(v, n) for v in counts.values()) or sum(counts.values()) != n:
        result["reason"] = "invalid_summary"
        return
    counts = {k: v for k, v in counts.items() if v}
    result["counts"] = counts
    transitions = [
        (a != b, tools.get(f"sequence_{a}_{b}", 0)) for a in counts for b in counts
    ]
    if (
        all(_count(v, n - 1) for _, v in transitions)
        and sum(v for _, v in transitions) == n - 1
    ):
        result["switches"] = sum(v for changed, v in transitions if changed)
    failures = tools.get("tool_failures")
    if _count(failures, n):
        result["failures"] = failures
        retries = tools.get("tool_retries")
        if _count(retries, min(n - 1, failures)):
            result["retries"] = retries


def _sequence(tools, result):
    events = [_event(t) for t in tools[:_LIMIT]]
    counts = Counter(k for k, _ in events)
    known = sum(ok is not None for _, ok in events)
    result.update(
        calls=len(events),
        counts=dict(counts),
        known_outcomes=known,
        switches=sum(a[0] != b[0] for a, b in pairwise(events)),
    )
    if known:
        result["failures"] = sum(ok is False for _, ok in events)
        # These are adjacent, same-category events in invocation order.
        # Causality and command identity are deliberately not inferred.
        following = [
            ok
            for (previous, last), (kind, ok) in pairwise(events)
            if last is False and previous == kind and kind not in _COARSE
        ]
        result["retries"] = len(following)
        if not following or any(ok is not None for ok in following):
            result["recoveries"] = sum(ok is True for ok in following)


def trajectory_evidence(record):
    """Summarize a record, feature dictionary or anonymous sequence; no I/O.

    Only a recognized post-change test summary proves a test was observed.
    Missing outcome fields stay unknown. No tool names or arguments leave here.
    """
    row = record if isinstance(record, dict) else {}
    meta = _meta(row)
    result = {
        "status": "insufficient",
        "reason": "no_tools",
        "source": "sequence",
        "calls": 0,
        "counts": {},
        "switches": None,
        "known_outcomes": None,
        "failures": None,
        "retries": None,
        "recoveries": None,
        "tests_after_change": None,
    }
    tools = _input(record)
    if isinstance(tools, dict):
        _aggregate(tools, result)
    elif isinstance(tools, (list, tuple)) and tools:
        _sequence(tools, result)
    tests = {k: meta.get("tests_after_change_" + k) for k in ("passed", "failed")}
    if all(_count(v) for v in tests.values()):
        result["tests_after_change"] = tests
    if row.get("phase", "final") != "final" or meta.get("error_code"):
        result["reason"] = "unfinished"
    elif any(
        meta.get(k)
        for k in ("assisted", "branched_history", "rollout_tool_context_mixed")
    ):
        result["reason"] = "mixed_context"
    elif result["calls"] >= _LIMIT:
        result["reason"] = "possibly_truncated"
    elif result["counts"]:
        if set(result["counts"]) <= _COARSE:
            result["reason"] = "unclassified_tools"
        else:
            result.update(status="observed", reason=None)
    return result


def _context(row):
    if not isinstance(row, dict):
        row = {}
    meta = _meta(row)
    # Boundary checks only. No identity, contents or duration enter the distance.
    return (
        row.get("conversation_id"),
        row.get("source"),
        meta.get("tool_environment"),
        meta.get("rollout_tool_context"),
    )


def trajectory_stability(records):
    """Compare the latest turn to equally weighted preceding turns, oldest first.

    The caller supplies consecutive turns. Refuse to bridge missing observations
    or mix capture conventions. Distance is descriptive, not a probability.
    """
    turns = list(records)
    result = {
        "status": "insufficient",
        "reason": "too_few_turns",
        "turns": len(turns),
        "distance": None,
    }
    if len(turns) < 3:
        return result
    baseline = _context(turns[0])
    history = []
    for row in turns:
        s = trajectory_evidence(row)
        if s["status"] != "observed":
            return result | {"reason": s["reason"]}
        if _context(row) != baseline or (
            history and s["source"] != history[0]["source"]
        ):
            return result | {"reason": "mixed_context"}
        if sum(n for k, n in s["counts"].items() if k not in _COARSE) < 2:
            return result | {"reason": "short_trace"}
        history.append(s)
    latest = history.pop()
    keys = set(latest["counts"]).union(*(s["counts"] for s in history))
    # Jensen-Shannon distance with base-2 logarithms. One long task cannot
    # dominate shorter ones merely by making more calls.
    terms = []
    for key in keys:
        p = fsum(s["counts"].get(key, 0) / s["calls"] for s in history) / len(history)
        q = latest["counts"].get(key, 0) / latest["calls"]
        middle = (p + q) / 2
        terms.extend(v * log2(v / middle) / 2 for v in (p, q) if v)
    distance = sqrt(max(0.0, min(1.0, fsum(terms))))
    return result | {"status": "observed", "reason": None, "distance": distance}
