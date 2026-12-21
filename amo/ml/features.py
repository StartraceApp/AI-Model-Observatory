"""Local, bounded feature extraction. Only aggregate statistics leave this module."""

from __future__ import annotations

import ast
import json
import math
import os
import re
from collections import Counter
from collections.abc import Iterator
from itertools import islice
from statistics import fmean, pstdev

VERSION = "behavior-1"
PREFIXES = (64, 128, 256, 512, 1024)
STRUCTURE = (
    "newlines",
    "space",
    "sentence_chars_mean",
    "sentence_chars_sd",
    "paragraph_chars_mean",
    "word_chars_mean",
    "list",
    "heading",
    "code_blocks",
    "code_indent",
)
_HAN_RANGE = r"\u3400-\u9fff"
CJK = f"[{_HAN_RANGE}]"
_HAN_TEXT = re.compile(CJK + "+")
# A Latin word must end before the following Han character, even without spaces.
WORDS = re.compile(CJK + rf"|[^\W\d_{_HAN_RANGE}]+|\d+|[^\w\s]|_", re.UNICODE)
PRIVATE = re.compile(
    r"(?i)https?://\S+|[\w.+-]+@[\w.-]+\.\w+|(?:bearer\s+|sk-|gh[pousr]_|AIza|eyJ)[\w.=+/\-]{6,}"
    r"|(?:password|token|api[_ -]?key|secret|授权码|密钥|密码|口令)\s*[:：=]\s*\S+"
    r"|(?P<opaque>[\w+/=-]{32,})"
)
IDENTITY = re.compile(
    r"(?i)\b(?:i (?:am|was|run on)|i['’]m|as (?:an? )?|my (?:model|name) is |"
    r"(?:model|assistant|provider|engine)(?:_slug| name| id| version)?\s*[:=])"
    r"[^.!?\n]{0,160}(?:language model|AI assistant|model|chatbot|developed by|trained by)\b"
    r"|(?:我是|我叫|我的模型|我由|作为(?:一个|一款)?(?:AI|人工智能|语言模型)|模型(?:名称|版本)?[：:])[^\n。！？]{0,180}"
    r"|(?a:(?<!\w)(?:gpt|chatgpt|openai|codex|claude|anthropic|gemini|deepseek|(?:meta[- ])?llama|mistral|mixtral|qwen|"
    r"gemma|vicuna|alpaca|copilot|o[134])(?:[-_. ]?\d[\w.-]*)?(?:[-_][\w.-]+)*\b)"
    r"|\b(?:i am|i['’]m|my name is|my model is|as an AI|powered by|developed by|trained by)\b[^.!?\n]{0,160}"
    r"|\b(?:[\w-]*model(?:_slug| name| id| version)?|provider|assistant|engine)\s*[:=]\s*\S+"
)
STRUCTURES = {
    "heading": r"(?m)^ {0,3}#{1,6}\s",
    "list": r"(?m)^\s*[-+*]\s",
    "numbered": r"(?m)^\s*\d+[.)、]\s*",
    "quote": r"(?m)^\s*>",
    "table": r"(?m)^\s*\|.*\|",
    "bold": r"\*\*[^*\n]+\*\*",
    "inline_code": r"(?<!\x60)\x60[^\x60\n]+\x60(?!\x60)",
    "hesitation": r"\b(?:possibly|likely|might|uncertain|depends|estimate|perhaps)\b|可能|或许|不确定|取决于|推测",
    "connection": r"\b(?:however|although|therefore|because|thus|also|instead)\b|然而|因为|所以|因此|此外|但是|同时",
    "planning": r"\b(?:first|then|next|finally|step)\b|首先|其次|然后|最后|步骤",
    "correction": r"\b(?:correction|mistake|incorrect|revised|misunderstood)\b|纠正|更正|有误|错误|重新",
    "subordinate": r"\b(?:if|unless|when|which|while|that|since|whereas)\b|如果|除非|当.{1,80}?时|尽管|虽然",
    "example": r"\b(?:example|instance|e\.g\.)\b|例如|比如|举例",
}
TASKS = {
    "code": r"\x60\x60\x60|\b(?:python|javascript|debug|compile|algorithm|function|sql|code)\b|编程|代码|函数",
    "math": r"\d\s*[-+*/=^]\s*\d|\b(?:calculate|equation|prove|probability|integral)\b|计算|方程|证明|概率",
    "translation": r"\btranslate|翻译",
    "planning": r"\b(?:plan|schedule|itinerary)\b|计划|规划",
    "logic": r"\b(?:logic|constraint|deduce)\b|逻辑|推断|约束",
    "summary": r"\bsummari[zs]|摘要|总结",
    "format": r"\b(?:json|csv|xml)\b|格式",
}
TOOL_TYPES = {
    "search": r"search|browse|web",
    "test": r"test|check|lint",
    "edit": r"patch|write|edit",
    "read": r"read|open|view",
    "run": r"exec|shell|python|run",
    "image": r"image",
}
PUNCT = ",.?!:;-()[]*/\"'，。？！：；、（）"
FUNCTIONS = (
    "the",
    "a",
    "to",
    "and",
    "of",
    "in",
    "you",
    "we",
    "it",
    "is",
    "的",
    "了",
    "是",
    "和",
    "在",
    "也",
    "你",
    "我",
)


def _redact(match: re.Match) -> str:
    # Python's \w includes Han prose. Only the generic long-ID rule can
    # exempt all-Han text. Explicit credentials and mixed IDs stay redacted.
    if match.lastgroup == "opaque" and _HAN_TEXT.fullmatch(match[0]):
        return match[0]
    return " "


def sanitize(value: str) -> str:
    value = PRIVATE.sub(_redact, value)
    aliases = [
        a.strip() for a in os.getenv("AMO_MODEL_ALIASES", "").split(",") if a.strip()
    ]
    value = IDENTITY.sub(" ", value)
    for alias in sorted(aliases, key=len, reverse=True):
        value = re.sub(re.escape(alias), " ", value, flags=re.IGNORECASE)
    return value.strip()


def token_ends(text: str) -> Iterator[int]:
    """Stable local length proxy: four Latin characters, one Han character or one symbol."""
    for match in WORDS.finditer(text):
        yield from range(match.start() + 4, match.end(), 4)
        yield match.end()


def prefixes(text: str) -> Iterator[tuple[int, str]]:
    for count, end in enumerate(token_ends(text), 1):
        if count in PREFIXES:
            yield count, text[:end]
        if count >= PREFIXES[-1]:
            break


def _language(value: str) -> str:
    han = len(re.findall(CJK, value))
    latin = len(re.findall("[a-zA-Z]", value))
    if han + latin == 0:
        return "other"
    if han and latin and 0.1 < han / (han + latin) < 0.9:
        return "mixed"
    return "zh" if han > latin else "en"


def _category(value: str, patterns: dict[str, str]) -> str:
    return next(
        (
            name
            for name, pattern in patterns.items()
            if re.search(pattern, value, re.IGNORECASE)
        ),
        "other",
    )


def _stats(name: str, values: list[float], out: dict) -> None:
    if values:
        out[name + "_mean"] = fmean(values)
        out[name + "_sd"] = pstdev(values)
        out[name + "_max"] = max(values)


def _code(text: str) -> dict:
    blocks = re.findall(r"\x60{3}([^\n\x60]*)\n(.*?)(?:\x60{3}|\Z)", text, re.DOTALL)
    lines = [line for _, block in blocks for line in block.splitlines() if line.strip()]
    result = {
        "code_blocks": len(blocks),
        "code_lines": len(lines),
        "code_comments": sum(
            line.lstrip().startswith(("#", "//", "/*", "--")) for line in lines
        ),
        "code_indent": fmean(len(x) - len(x.lstrip()) for x in lines) if lines else 0,
    }
    for lang, block in blocks:
        if lang.strip().lower() not in ("python", "py") or len(block) > 32_768:
            continue
        try:
            tree = ast.parse(block)
        except (ValueError, SyntaxError, RecursionError, MemoryError):
            result["python_invalid"] = 1
            continue
        result["python_parsed"] = 1
        for node in ast.walk(tree):
            if isinstance(
                node,
                (ast.FunctionDef, ast.ClassDef, ast.For, ast.If, ast.Try, ast.ListComp),
            ):
                key = "python_" + type(node).__name__
                result[key] = result.get(key, 0) + 1
    return result


def _shape(unit: str) -> str:
    if unit.isdigit():
        return "d"
    if "\u3400" <= unit[0] <= "\u9fff":
        return "h"
    if unit.isalpha():
        return "w"
    return "s" if unit in ".!?。！？" else "p"


def _behavior(text: str, prompt: str) -> dict:
    units = WORDS.findall(text.lower())
    words = [w for w in units if w.isalnum()]
    counts = Counter(words)
    n = max(len(words), 1)
    chars = max(len(text), 1)
    sentences = [s.strip() for s in re.split(r"[.!?。！？\n]+", text) if s.strip()]
    paragraphs = [s for s in re.split(r"\n\s*\n", text) if s.strip()]
    result = {
        "log_chars": math.log1p(len(text)),
        "type_ratio": len(counts) / n,
        "hapax": sum(v == 1 for v in counts.values()) / n,
        "entropy": -sum((v / n) * math.log2(v / n) for v in counts.values()),
        "newlines": text.count("\n") / chars,
        "space": text.count(" ") / chars,
        "caps": sum(c.isupper() for c in text) / chars,
        "digits": sum(c.isdigit() for c in text) / chars,
        "han": len(re.findall(CJK, text)) / chars,
        "unique_sentence_ratio": len(set(sentences)) / max(len(sentences), 1),
    }
    _stats("sentence_chars", list(map(len, sentences)), result)
    _stats("paragraph_chars", list(map(len, paragraphs)), result)
    _stats("word_chars", list(map(len, words)), result)
    for i, symbol in enumerate(PUNCT):
        result[f"punct_{i}"] = text.count(symbol) / chars
    for i, word in enumerate(FUNCTIONS):
        result[f"function_{i}"] = counts[word] / n
    for name, pattern in STRUCTURES.items():
        result[name] = len(re.findall(pattern, text, re.IGNORECASE)) / n
    for k in (2, 3):
        count = len(words) - k + 1
        grams = zip(*(islice(words, i, None) for i in range(k)), strict=False)
        result[f"repeat_{k}"] = 1 - len(set(grams)) / count if count > 0 else 0
    # N-grams over five shape classes avoid retaining vocabulary or reversible text hashes.
    shape = "".join(map(_shape, units))
    for k in (2, 3):
        counts_shape = Counter(shape[i : i + k] for i in range(len(shape) - k + 1))
        for pattern, count in counts_shape.items():
            result["shape_" + pattern] = count / max(1, len(shape) - k + 1)
    if prompt:
        prompt_words = {w for w in WORDS.findall(prompt.lower()) if w.isalnum()}
        result["question_coverage"] = len(prompt_words.intersection(counts)) / max(
            1, len(prompt_words)
        )
        if re.search(r"(?i)\bjson\b", prompt):
            try:
                json.loads(text)
                result["json_valid"] = 1
            except (ValueError, RecursionError):
                result["json_valid"] = 0
    result.update(_code(text))
    return result


def _finite(value: object) -> bool:
    return (
        isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value < 1e12
    )


def _timing(timing: dict, chars: int) -> dict:
    out = {
        k: float(timing[k])
        for k in ("ttft_ms", "total_ms", "reasoning_ms", "network_ms")
        if _finite(timing.get(k))
    }
    gaps = [float(x) for x in (timing.get("intervals_ms") or []) if _finite(x)]
    if gaps:
        _stats("gap_ms", gaps, out)
        out["gap_p95_ms"] = sorted(gaps)[math.ceil(len(gaps) * 0.95) - 1]
        out["pause_fraction_2s"] = sum(x >= 2000 for x in gaps) / len(gaps)
    if "ttft_ms" in out and "total_ms" in out:
        duration = out["total_ms"] - out["ttft_ms"]
        if duration > 0:
            out["chars_per_second"] = chars * 1000 / duration
    return out


def _tools(events: list[dict]) -> dict:
    if not events:
        return {}
    result = Counter(tool_count=len(events))
    durations = []
    previous = None
    failed = False
    for event in events:
        kind = _category(str(event.get("name", "")), TOOL_TYPES)
        result["tool_" + kind] += 1
        if previous:
            result["sequence_" + previous + "_" + kind] += 1
            if previous == kind and failed:
                result["tool_retries"] += 1
        previous = kind
        failed = str(event.get("status", "")).lower() in {
            "error",
            "failed",
            "failure",
            "timeout",
        }
        result["tool_failures"] += int(failed)
        if _finite(event.get("duration_ms")):
            durations.append(float(event["duration_ms"]))
    _stats("tool_ms", durations, result)
    return dict(result)


def extract(
    text: str,
    prompt: str = "",
    timing: dict | None = None,
    tools: list[dict] | None = None,
) -> dict:
    clean = sanitize(text)
    question = sanitize(prompt)
    result = {
        "version": VERSION,
        "length_chars": len(text),
        "input_chars": len(prompt),
        "estimated_tokens": sum(1 for _ in token_ends(text)),
        "usable_tokens": sum(1 for _ in token_ends(clean)),
        "language": _language(clean),
        "task": _category(question or clean, TASKS),
        "behavior": _behavior(clean, question),
        "timing": _timing(timing or {}, len(clean)),
        "tools": _tools(tools or []),
        "encoder": None,
        "semantic": [],
        "semantic_status": "disabled",
    }
    if os.getenv("AMO_ENCODER_DIR") and clean:
        try:
            from .semantic import encode

            result.update(encode(clean, question))
        except Exception as error:  # noqa: BLE001 -- ONNX and tokenizer extensions expose backend-specific errors
            # Third-party errors can include paths, token strings or input snippets.
            result["semantic_status"] = "unavailable:" + type(error).__name__
    return result
