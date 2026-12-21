"""Local, versioned knowledge probes. No model calls, retrieval, or reply storage."""

import json
import re
import unicodedata
from datetime import date as Date
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

PACK_DIR = Path(__file__).with_name("gray_packs")
GROUPS = ("control", "recent", "sanity")
UNKNOWN = {"不知道", "未知", "不确定", "unknown", "i don't know", "?", "idk"}
INTRO = (
    "本次是闭卷测试。只根据自身已有知识回答，全程禁止搜索、联网查资料、"
    "调用工具、查看文件或引用其他对话。不要猜测。不知道写“不知道”，"
    "确认题目前提不成立才写“前提错误”。"
    "只返回一个 JSON 对象，键为题号，值为一个简短字符串。每题一个答案，不解释。"
)
Text = Annotated[str, Field(min_length=1, max_length=256)]


def _fold(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(value.strip(" \t\r\n。.!！‘’“”《》\"'").split())


class _Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^Q[1-9][0-9]?$")
    group: Literal["control", "recent", "sanity"]
    date: Date
    question: Text
    answers: list[Text] = Field(min_length=1, max_length=32)
    source_title: Text
    source_url: str = Field(max_length=512)

    @model_validator(mode="after")
    def check(self):
        url = urlsplit(self.source_url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.netloc != url.hostname
            or not re.fullmatch(r"[a-z0-9.-]+", url.hostname)
        ):
            raise ValueError("题目需要公开的 HTTPS 来源")
        if any(not _fold(a) or _fold(a) in UNKNOWN for a in self.answers):
            raise ValueError("答案不可为空或未知")
        return self


class _Pack(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,78}-v[1-9][0-9]*$")
    version: str = Field(pattern=r"^[0-9]{4}\.(0[1-9]|1[012])\.[1-9][0-9]*$")
    title: Text
    target_model: str | None = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
    published: Date
    questions: list[_Question] = Field(min_length=8, max_length=40)

    @model_validator(mode="after")
    def check(self):
        for i, q in enumerate(self.questions, 1):
            if q.id != f"Q{i}" or q.date > self.published:
                raise ValueError("请核对题号和日期")
        counts = {g: sum(q.group == g for q in self.questions) for g in GROUPS}
        if counts["control"] < 3 or counts["recent"] < 3 or counts["sanity"] < 2:
            raise ValueError("各组的题数不足")
        if max(q.date for q in self.questions if q.group == "control") >= min(
            q.date for q in self.questions if q.group == "recent"
        ):
            raise ValueError("对照题必须早于近期知识题")
        if not self.id.endswith("-v" + self.version.rsplit(".", 1)[1]):
            raise ValueError("版本号与题包编号不一致")
        return self


def _packs(store=None, pack_id=None):
    # Never interpolate a client-supplied pack id into a path.
    packs = []
    for path in PACK_DIR.glob("*.json"):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
            raise ValueError("题包文件无效")
        try:
            pack = _Pack.model_validate_json(path.read_bytes())
        except (ValidationError, OSError):
            raise ValueError("题包校验失败，请检查安装版本") from None
        if path.stem != pack.id:
            raise ValueError("题包编号与文件名不一致")
        packs.append(pack)
    if not packs:
        raise ValueError("未安装灰测题包")
    if store is not None:
        from .gray_weekly import installed

        packs.extend(installed(store, pack_id))
    return sorted(
        packs,
        key=lambda p: (p.published, int(p.version.split(".")[-1]), p.id),
        reverse=True,
    )


def catalog(store=None, *, pack_id=None) -> dict:
    """Include only the student copy. References can encode answers in URLs."""
    public = []
    for p in _packs(store, pack_id):
        data = p.model_dump(mode="json", exclude={"questions"})
        data["questions"] = [
            q.model_dump(include={"id", "group", "question"}) for q in p.questions
        ]
        data["prompt"] = (
            INTRO + "\n\n" + "\n".join(f"{q.id} {q.question}" for q in p.questions)
        )
        public.append(data)
    return {"packs": public}


def marked_models():
    from . import monitor_catalog

    return {
        key
        for key, marker in (monitor_catalog.snapshot() or {}).items()
        if marker[0] == monitor_catalog.ADDED
    }


def contrast(store, model, result):
    """Compare only same-pack CLI attempts. Never label a model from a quiz."""
    from .reply_display import _GRAY_MARKER

    if result["verdict"] not in ("mixed", "strong") or not result["offline"]:
        return
    pack_id = result["pack_id"]
    pack = next(p for p in _packs(store, pack_id) if p.id == pack_id)
    hits = {
        q.id: item["status"] == "correct"
        for q, item in zip(pack.questions, result["items"], strict=True)
        if q.group == "recent"
    }
    gray = bool(model in marked_models() or _GRAY_MARKER.search(model))
    result.update(recent_hits=hits, gray_marker=gray)
    # Compare with the most recent different target across the two manual
    # entry points. The marker must have been present at measurement time.
    with store.db() as db:
        rows = db.execute(
            """SELECT json_extract(state,'$.model'),
                      coalesce(json_extract(state,'$.results.gray.data.recent_hits'),
                               json_extract(state,'$.score.recent_hits'))
                 FROM cursors WHERE id GLOB 'probe:job:*'
                  AND json_extract(state,'$.status') IN ('complete','partial')
                  AND json_extract(state,'$.model') != ?
                  AND coalesce(json_extract(state,'$.results.gray.data.pack_id'),
                               json_extract(state,'$.score.pack_id')) = ?
                  AND coalesce(json_extract(state,'$.results.gray.data.gray_marker'),
                               json_extract(state,'$.score.gray_marker')) = ?
                 ORDER BY json_extract(state,'$.created_at') DESC""",
            (model, pack_id, not gray),
        )
        for other, raw in rows:
            prev = json.loads(raw) if raw else None
            if not isinstance(prev, dict) or prev.keys() != hits.keys():
                continue
            result["contrast"] = {
                "model": other,
                "only_here": [i for i in hits if hits[i] and not prev[i]],
                "only_there": [i for i in hits if prev[i] and not hits[i]],
            }
            break


def student_prompt(pack_id: str, *, store=None) -> str:
    """One fixed, local student copy. Never take prompt text from an API request."""
    for item in catalog(store, pack_id=pack_id)["packs"]:
        if item["id"] == pack_id:
            return item["prompt"]
    raise ValueError("unknown question pack")


def _unique(pairs):
    values = {}
    for key, answer in pairs:
        if key in values:
            raise ValueError("题号重复")
        values[key] = answer
    return values


def _parse(text):
    if len(text) > 16384:
        raise ValueError("作答过长，请只粘贴本次测试的简短答案")
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3].strip()
    if text.startswith("{"):
        try:
            return json.loads(text, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise ValueError("请检查 JSON 格式和重复题号") from None
    pairs = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(
            r"\s*(?:[-*]\s+)?([Qq]?[1-9][0-9]?)(?:\s*[:：.)、=]\s*|\s+)(.*)", line
        )
        if not match:
            raise ValueError("请粘贴完整 JSON 或每行填写题号和答案，如 Q1 不知道")
        pairs.append(match.groups())
    return _unique(pairs)


def _answers(raw, pack):
    values = _parse(raw) if isinstance(raw, str) else raw
    if not isinstance(values, dict) or len(values) > len(pack.questions):
        raise ValueError("请按当前题包的题号作答")
    ids = {q.id for q in pack.questions}
    answers = {}
    for key, answer in values.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("题号必须为非空字符串")
        qid = "Q" + key.upper().strip().removeprefix("Q")
        if qid not in ids or qid in answers:
            raise ValueError("题号不存在或重复")
        if type(answer) is int and abs(answer) < 10**32:
            answer = str(answer)
        if not isinstance(answer, str) or len(answer) > 256:
            raise ValueError("每题请只填写一个简短答案")
        if answer.strip():
            answers[qid] = _fold(answer)
    if not answers:
        raise ValueError("请先填写答案")
    return answers


def _verdict(groups, offline):
    if not offline:
        return (
            "invalid",
            "未确认全程闭卷，仅供核对答案，请在禁用搜索和工具的新会话中重测。",
        )
    if any(g["attempted"] < g["total"] for g in groups.values()):
        return "incomplete", "还有漏题。请补齐答案，确实不知道的题可填“不知道”。"
    control, recent, sanity = (groups[name] for name in GROUPS)
    if control["correct"] * 3 < control["total"] * 2:
        return (
            "limited",
            "早期对照题答对不足三分之二，暂时无法区分知识时效和一般答题能力。",
        )
    if sanity["correct"] < sanity["total"]:
        return "limited", "未识别全部错误前提，回答可能包含猜测，暂不解读近期得分。"
    if recent["correct"] * 4 >= recent["total"] * 3:
        return (
            "strong",
            "掌握了较多近期知识，建议与同条件下的稳定版对照。得分不能确认型号。",
        )
    return "mixed", "近期知识题答对不足四分之三，不能据此排除灰测型号。"


def score(pack_id: str, answers: str | dict, *, offline: bool, store=None) -> dict:
    """Grade locally, without consulting the selected model or using identity tags."""
    if offline is not True and offline is not False:
        raise ValueError("请确认是否为闭卷测试")
    p = next((p for p in _packs(store, pack_id) if p.id == pack_id), None)
    if not p:
        raise ValueError("找不到该版本题包，请重新选择")
    values = _answers(answers, p)
    groups = {g: {"correct": 0, "attempted": 0, "total": 0} for g in GROUPS}
    items = []
    for q in p.questions:
        value = values.get(q.id)
        if value is None:
            status = "missing"
        elif value in UNKNOWN:
            status = "unknown"
        elif value in {_fold(a) for a in q.answers}:
            status = "correct"
        else:
            status = "wrong"
        group = groups[q.group]
        group["total"] += 1
        group["attempted"] += status != "missing"
        group["correct"] += status == "correct"
        items.append(
            {
                "id": q.id,
                "status": status,
                "expected": q.answers[0] if value is not None else "",
                "source_title": q.source_title if value is not None else "",
                "source_url": q.source_url if value is not None else "",
                "date": q.date.isoformat(),
            }
        )
    verdict, summary = _verdict(groups, offline)
    return {
        "pack_id": p.id,
        "offline": offline,
        "verdict": verdict,
        "summary": summary,
        "groups": groups,
        "items": items,
    }
