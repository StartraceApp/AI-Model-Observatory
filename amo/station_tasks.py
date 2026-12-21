"""Manual station probes. Only the fixed synthetic tasks below can reach Codex."""

from __future__ import annotations

import asyncio
import math
from itertools import combinations, pairwise
from pathlib import Path

from . import multiturn
from .ml.features import extract
from .model_inventory import catalog_ranking
from .probe_queue import model_id
from .probe_transport import ProbeError
from .reply_similarity import _load_snapshot
from .reply_terms import attach_term_scores
from .schema import reply_body
from .station_session import session

_REPEAT = (
    "虚构的排班系统每天 9 时导出一次值班表。导出成功后，有时仍能看到昨天的值班人。"
    "已知浏览器和服务端都可能有缓存。给刚接手的同事写一段 150 字左右的排查建议，"
    "说明怎样用一次对照区分这两种情况。"
)
_TASKS = {
    "conversation": (
        (
            "一家社区书屋有四十本书和两名志愿者，想用一张纸记录借还，不能登记姓名和联系方式。"
            "写一份明天就能试行的简短流程，约 150 字。"
        ),
        (
            "补充一下，借书人可能一次借多本，分几次归还。请沿用刚才的限制，"
            "解释原方案哪里容易出错，怎样改，举一个例子，约 150 字。"
        ),
        (
            "试行时有张凭条丢了。请结合前面两轮，给接班同事写一份可直接照做的交接说明，"
            "包括这次如何处理，以及以后如何减少同类问题。约 180 字。"
        ),
    ),
    "tools": (
        (
            "请只调用一次 read_fixture 读取 gate.txt，给值班同事写一段约 120 字的处置建议。"
            "如果读取失败，不要重试，说明哪些判断还缺信息和现在能安全做什么。"
        ),
        (
            "材料现已恢复。请只调用一次 read_fixture 读取 gate.txt，"
            "基于取到的内容更新刚才的建议，解释理由和下一步，约 150 字。"
        ),
        (
            "这份材料又有更新。请只调用一次 read_fixture 读取 gate.txt，"
            "与前一次对照，给下一班写一份约 150 字的交接说明。"
        ),
    ),
    "route": (_REPEAT,) * 3,
}
# The first failure is deliberate. Each new turn exposes a single in-memory
# snapshot. A later read is initiated by a new task turn, never by an auto-retry.
_FIXTURES = (
    {"gate.txt": None},
    {"gate.txt": "虚构展馆，10:00。东门读卡机断线，西门正常，东门有 20 人排队。"},
    {
        "gate.txt": "虚构展馆，10:20。东门已恢复，连续验票 12 次成功。西门还有 8 人排队。"
    },
)
_BAD_DATA = (
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    ArithmeticError,
    AttributeError,
    RecursionError,
)


def _reference(root):
    try:
        _, artifact = _load_snapshot(
            Path(root) / "references" / "reply-controls-v1.json"
        )
        if artifact and artifact["ensemble"]["catalog"]["labels"]:
            return artifact
    except (OSError, *_BAD_DATA):
        pass
    return None


def _score(artifact, answer):
    """Never pass model, receipt, tool outcomes or conversation metadata into scoring."""
    if not artifact:
        return None, True
    try:
        text = reply_body(answer)
        features = extract(text)
        if features["usable_tokens"] < 32:
            return None, True
        attach_term_scores(features, text, artifact)
        from .live_audit import unsure

        scores = catalog_ranking(artifact, features, None)
        if not scores:
            return None, True
        return scores, unsure(artifact, features.get("catalog_evidence"), scores)
    except (OSError, *_BAD_DATA):
        return None, True


def _divergence(rows):
    """Mean pairwise Jensen-Shannon divergence (bits). No routing proportion."""

    def js(a, b):
        def term(x, y):
            return x * math.log2(2 * x / (x + y)) if x else 0

        return math.fsum(term(a[k], b[k]) + term(b[k], a[k]) for k in a) / 2

    values = [js(a, b) for a, b in combinations(rows, 2)]
    return round(min(1.0, max(0.0, math.fsum(values) / len(values))), 6)


def _summarize(kind, model, rows, reports, events, responses, weak_turns):
    turns = len(rows)
    reported = list(dict.fromkeys(reports))
    scored = sum(bool(r) for r in rows)
    full = scored == turns and all(row.keys() == rows[0].keys() for row in rows)
    complete = full and len(reports) == turns
    result = {
        "turns": turns,
        "responses": responses,
        "receipts": len(reports),
        "reported": reported,
        "scored": scored,
        "weak_turns": weak_turns,
        "mismatches": sum(v.casefold() != model.casefold() for v in reports),
        "leader": None,
        "share": None,
    }
    # Each turn contributes the same weight to this descriptive distribution.
    # Repeated answers are legitimate for repeatability, not independent proof.
    if full:
        means = {k: math.fsum(row[k] for row in rows) / turns for k in rows[0]}
        top = multiturn.winner(means)
        if sum(math.isclose(v, means[top]) for v in means.values()) == 1:
            result.update(leader=top, share=round(means[top], 6))
        else:
            complete = False
        result["support"] = sum(multiturn.winner(row) == top for row in rows)
        # A majority can still depend on one decisive response. Require the
        # same unambiguous leader after dropping any one turn. The full
        # 34-way average remains visible, including on unstable runs.
        if turns >= 3 and result["leader"]:
            result["unstable"] = any(
                math.fsum(r[top] - r[name] for r in subset) <= 1e-12
                for subset in combinations(rows, turns - 1)
                for name in means
                if name != top
            )
    if kind == "tools":
        failures = events.count("failed")
        recoveries = sum(
            a == "failed" and b == "completed" for a, b in pairwise(events)
        )
        result.update(
            reads=len(events),
            failures=failures,
            recoveries=recoveries,
            recovered=bool(recoveries) if failures and len(events) == turns else None,
        )
        complete = complete and len(events) == turns and failures > 0
    if kind == "route":
        changed = len({v.casefold() for v in reports}) > 1
        result.update(
            changed=changed if changed or len(reports) == turns else None,
            divergence=_divergence(rows) if full else None,
        )
    # A repeated weak prediction is still one shared text classifier.
    result["weak"] = bool(
        weak_turns
        or not full
        or result.get("support", 0) <= turns / 2
        or result.get("unstable")
    )
    result["status"] = "ok" if complete else "insufficient"
    return result


async def _execute(kind, model, artifact, before, after, cancelled):
    rows, reports, events = [], [], []
    responses = 0
    weak_turns = 0
    async with session() as actor:
        for i, prompt in enumerate(_TASKS[kind]):
            if cancelled():
                raise ProbeError("cancelled")
            async with asyncio.timeout(150):
                if i == 0 or kind == "route":
                    await actor.start(model, kind == "tools")
                answer, receipt, tools, inp, out, steps = await actor.turn(
                    prompt, _FIXTURES[i] if kind == "tools" else None, before, cancelled
                )
            after(inp, out)
            if cancelled():
                raise ProbeError("cancelled")
            scores, weak = _score(artifact, answer)
            weak_turns += int(weak)
            del answer
            rows.append(scores)
            if receipt:
                reports.append(receipt)
            events.extend(tools)
            responses += steps
    return _summarize(kind, model, rows, reports, events, responses, weak_turns)


async def _watch(coro, cancelled):
    task = asyncio.create_task(coro)
    try:
        while not task.done():
            await asyncio.wait((task,), timeout=0.5)
            if cancelled():
                raise ProbeError("cancelled")
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def run_task(kind, model, root, before, after, cancelled):
    """Called synchronously by the queue worker; no raw responses leave this module."""
    if kind not in _TASKS or not model_id(model):
        return {"status": "unsupported"}
    if cancelled():
        raise ProbeError("cancelled")
    reference = _reference(root)
    try:
        return asyncio.run(
            _watch(
                _execute(kind, model, reference, before, after, cancelled), cancelled
            )
        )
    except TimeoutError:
        raise ProbeError("timeout") from None
    except OSError:
        raise ProbeError("cli_failed") from None
    except _BAD_DATA:
        raise ProbeError("invalid_response") from None
