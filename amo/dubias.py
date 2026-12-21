"""Local Dubias scoring. No SDK transport, network, credentials or user-data cache."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "third_party" / "dubias"
if not DATA.exists():
    DATA = ROOT / "models" / "dubias"
MANIFEST_SHA256 = "a98bbf94db6287dc48fcce1e61f1e843bde431ca6eefcb7cc4610fd78aa51da6"


def _read(path, expected):
    limit = 12_459_328 if path.name == "shared_detector.bin" else 8_000_000
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Dubias 组件不可用")
    data = path.read_bytes()
    if path.suffix != ".bin":
        data = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Dubias 组件校验失败")
    return data


@lru_cache(maxsize=1)
def _bank():
    try:
        manifest = json.loads(_read(DATA / "manifest.json", MANIFEST_SHA256))
        folder = "third_party/dubias/"
        contents = {}
        for name, expected in manifest["files"].items():
            path = (
                DATA / name.removeprefix(folder)
                if name.startswith(folder)
                else ROOT / name
            )
            contents[name] = _read(path, expected)
        import numpy as np

        from .dubias_tokenizer import TokenizerBank
        from .dubias_vendor._analysis import Scorer
        from .dubias_vendor._codec import decode_detector

        metadata = json.loads(contents[folder + "bank.json"])
        raw = contents[folder + "shared_detector.bin"]
        detector = decode_detector(raw)
        models = metadata["models"]
        names = [m["id"] for m in models]
        counts = [m["response_count"] for m in models]
        if (
            detector["schema"] != "shared-detector-v2"
            or detector.get("rerank_version") != 2
            or detector["bank_built_at"] != metadata["built_at"]
            or names != detector["model_ids"]
            or len(set(names)) != len(names)
            or not np.array_equal(counts, detector["response_counts"])
        ):
            raise ValueError("Inconsistent bank")
        scorer = Scorer(metadata, detector)
        if scorer.calibration is None or scorer.ranker.shortlist is None:
            raise ValueError("Uncalibrated ranker")
        tokens = TokenizerBank(json.loads(contents[folder + "tokenizer_bank.json"]))
        details = {
            "version": manifest["sdk"],
            "revision": manifest["revision"],
            "built_at": metadata["built_at"],
            "models": names,
            "reference_count": sum(counts),
            "tokenizer_classes": len(tokens.classes),
            "tokenizer_probes": len(tokens.probes),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        return scorer, tokens, details
    except (OSError, KeyError, TypeError, ImportError, ValueError, IndexError):
        raise ValueError(
            "请检查星鉴安装目录中的 Dubias 组件、校验和及参考库版本"
        ) from None


def info():
    """A copy of metadata from the verified offline bank."""
    details = _bank()[2]
    return {**details, "models": list(details["models"])}


def challenges():
    """Generate reference-compatible multilingual prompts with independent random lengths."""
    _bank()
    from .dubias_vendor._challenge import generate_challenges

    return [
        {"id": q["id"], "prompt": q["prompt"], "count": q["expected_count"]}
        for q in generate_challenges()
    ]


def analyze(questions, answers):
    """Strict three-answer scoring. Shares are relative to known references only."""
    if (
        not isinstance(questions, (list, tuple))
        or len(questions) != 3
        or not isinstance(answers, (list, tuple))
        or len(answers) != 3
    ):
        raise ValueError("需提供三道挑战题及对应的三份回答")
    outputs = []
    for question, answer in zip(questions, answers, strict=True):
        count = question.get("count") if isinstance(question, dict) else None
        if (
            type(count) is not int
            or not 218 <= count <= 333
            or not isinstance(answer, str)
            or len(answer) > 65536
        ):
            raise ValueError("数字指纹挑战或回答格式有误")
        outputs.append({"text": answer, "expected_count": count})
    scorer = _bank()[0]
    from .dubias_vendor._features import _has_letter

    try:
        result = scorer.score(outputs, strict=True)
    except (OverflowError, ValueError, FloatingPointError):
        raise ValueError("数字序列评分失败") from None
    finally:
        # Upstream caches separators, which can include arbitrary reply text.
        _has_letter.cache_clear()
    statuses = {"scored": "ok", "unscorable": "insufficient", "not_model": "atypical"}
    status = statuses[result["decision"]]
    ranking = [
        {
            "model": row["model"],
            "family": row["family"],
            "score": row["score"],
            "share": row["probability"],
        }
        for row in result["results"]
    ]
    return {
        "status": status,
        "revision": _bank()[2]["revision"],
        "ranking": ranking,
        "valid": result["used_outputs"],
        "counts": [d["parsed_numbers"] for d in result["diagnostics"]],
        "scope": "reference-closed-set" if status == "ok" else None,
    }


def probe_tokenizer(count_tokens, model, *, max_calls=12):
    """Pass only generated prompts to the supplied input-usage counter, never retry."""
    return _bank()[1].probe(count_tokens, model, max_calls=max_calls)
