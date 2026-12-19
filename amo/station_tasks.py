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
from .reply_pair import LABELS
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
    "pair": (
        (
            "虚构故障：预约系统在用户双击提交后偶发两份相同预约，日志显示两次请求只差 40 毫秒。"
            "请用 160 字左右向开发同事解释原因、最小修复和回归测试。不要写代码。"
        ),
        (
            "虚构故障：通知系统在超时后偶发两份相同通知，日志显示原请求稍后也成功了。"
            "请用 160 字左右向开发同事解释原因、最小修复和回归测试。不要写代码。"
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
        return None
    try:
        text = reply_body(answer)
        features = extract(text)
        if features["usable_tokens"] < 32:
            return None
        attach_term_scores(features, text, artifact)
        signal = multiturn.signal(artifact, features.get("catalog_evidence"))
        if signal:
            return signal["scores"]
        return catalog_ranking(artifact, features, None)
    except (OSError, *_BAD_DATA):
        return None


def _paired(scores):
    if not scores or not all(label in scores for label in LABELS):
        return None
    total = math.fsum(scores[label] for label in LABELS)
    return {label: scores[label] / total for label in LABELS} if total else None


def _divergence(rows):
    """Mean pairwise Jensen-Shannon divergence (bits). No routing proportion."""

    def js(a, b):
        def term(x, y):
            return x * math.log2(2 * x / (x + y)) if x else 0

        return math.fsum(term(a[k], b[k]) + term(b[k], a[k]) for k in a) / 2

    values = [js(a, b) for a, b in combinations(rows, 2)]
    return round(min(1.0, max(0.0, math.fsum(values) / len(values))), 6)


def _summarize(kind, model, rows, reports, events, responses):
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
        if kind == "pair":
            result["comparison"] = {k: round(v, 6) for k, v in means.items()}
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
    result["status"] = "ok" if complete else "insufficient"
    return result


async def _execute(kind, model, artifact, before, after, cancelled):
    rows, reports, events = [], [], []
    responses = 0
    async with session() as actor:
        for i, prompt in enumerate(_TASKS[kind]):
            if cancelled():
                raise ProbeError("cancelled")
            async with asyncio.timeout(150):
                if i == 0 or kind in {"route", "pair"}:
                    await actor.start(model, kind == "tools")
                answer, receipt, tools, inp, out, steps = await actor.turn(
                    prompt, _FIXTURES[i] if kind == "tools" else None, before, cancelled
                )
            after(inp, out)
            if cancelled():
                raise ProbeError("cancelled")
            scores = _score(artifact, answer)
            del answer
            rows.append(_paired(scores) if kind == "pair" else scores)
            if receipt:
                reports.append(receipt)
            events.extend(tools)
            responses += steps
    return _summarize(kind, model, rows, reports, events, responses)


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
    if (
        kind not in _TASKS
        or not model_id(model)
        or (kind == "pair" and model not in LABELS)
    ):
        return {"status": "unsupported"}
    if cancelled():
        raise ProbeError("cancelled")
    reference = _reference(root)
    if kind == "pair" and (
        not reference
        or not set(LABELS).issubset(reference["ensemble"]["catalog"]["labels"])
    ):
        return {"status": "insufficient"}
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
