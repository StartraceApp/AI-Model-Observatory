"""One model summary for the Codex footer and the linked record."""

import json
import math
import re
from functools import lru_cache

from .monitor_policy import session_root

NEAR_LEADER = 0.10
CATALOG_NEAR_RATIO = 0.80
CAPTION_LIMIT = 3
_GRAY_STAGE = r"(?:灰测|灰度测试|gr[ae]y[-_ ]?test|canary)"
_GRAY_MARKER = re.compile(rf"(?:^|[-_./:]){_GRAY_STAGE}(?=$|[-_./:])", re.IGNORECASE)
_GRAY_TITLE = re.compile(rf"[\[（(【]\s*{_GRAY_STAGE}\s*[\]）)】]", re.IGNORECASE)


@lru_cache(maxsize=1)
def _catalog_gray_models(path, modified, size):
    if size > 16 * 1024 * 1024:
        return frozenset()
    catalog = json.loads(path.read_bytes())
    if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
        return frozenset()
    # Model-specific evidence only. Tool experiments, account programs and
    # thread-level product experiments do not establish a model test.
    return frozenset(
        item["slug"]
        for item in catalog["models"]
        if isinstance(item, dict)
        and isinstance(item.get("slug"), str)
        and (
            item.get("is_gray_test") is True
            or re.fullmatch(
                _GRAY_STAGE, str(item.get("release_stage", "")), re.IGNORECASE
            )
            or _GRAY_TITLE.search(str(item.get("display_name", "")))
        )
    )


def _gray_models():
    path = session_root().parent / "models_cache.json"
    try:
        info = path.stat()
        return _catalog_gray_models(path, info.st_mtime_ns, info.st_size)
    except (OSError, ValueError, RecursionError):
        return frozenset()


def _candidates(result):
    reports = result.get("reported_models")
    if reports:
        return "reported", [(name, None) for name in reports]
    if report := result.get("reported_model"):
        return "reported", [(report, None)]
    match = result.get("historical_match") or result.get("prediction") or {}
    if shares := match.get("catalog_shares"):
        # A fixed ten-point gap alone can include the entire wide catalog.
        ranked = sorted(shares.items(), key=lambda pair: (-pair[1], pair[0]))
        best = ranked[0][1]
        threshold = max(best - NEAR_LEADER, best * CATALOG_NEAR_RATIO)
        return "inferred", [
            (name, score)
            for name, score in ranked[:CAPTION_LIMIT]
            if score >= threshold or math.isclose(score, threshold, abs_tol=1e-12)
        ]
    labels = match.get("labels") or match.get("top_labels")
    if not labels and match.get("label"):
        labels = [match["label"]]
    if labels and match.get("status") != "unknown":
        if match.get("config_count") == 1:
            return "reference", [(labels[0], None)]
        scores = match.get("candidate_shares") or match.get("candidate_similarities")
        if scores:
            ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
            threshold = ranked[0][1] - NEAR_LEADER
            return "inferred", [
                (name, score)
                for name, score in ranked
                if score >= threshold or math.isclose(score, threshold, abs_tol=1e-12)
            ]
        score = match.get("top_score")
        if not match.get("method") or match.get("method") == "canberra_10":
            score = match.get("score", score)
        return "inferred", [(name, score) for name in labels]
    if requested := result.get("requested_models"):
        return "requested", [(name, None) for name in requested]
    if configured := result.get("configured_model"):
        return "configured", [(configured, None)]
    return "unknown", []


def gray_names(names):
    catalog = _gray_models()
    return sorted({n for n in names if n and (n in catalog or _GRAY_MARKER.search(n))})


def model_summary(result, *, rollouts_enabled=True):
    source, candidates = _candidates(result)
    gray = _gray_models() if rollouts_enabled else frozenset()
    models = []
    for name, score in candidates:
        models.append(
            {
                "name": name,
                "percent": round(score * 100, 1) if score is not None else None,
                "gray": rollouts_enabled
                and (name in gray or bool(_GRAY_MARKER.search(name))),
            }
        )
    summary = {"source": source, "models": models}
    catalog = (result.get("historical_match") or {}).get("catalog_shares")
    if source == "inferred" and catalog:
        summary["candidate_count"] = len(catalog)
        if result["historical_match"].get("weak"):
            summary["weak"] = True
            if result["historical_match"].get("tentative"):
                summary["tentative"] = True
    if source == "reported" and len(models) > 1:
        summary["multiple_reports"] = True
    return summary


def model_caption(summary):
    tags = {
        "reported": "服务端",
        "requested": "请求",
        "configured": "配置",
        "inferred": "推测",
        "reference": "参考",
    }
    parts = []
    for model in summary["models"]:
        value = model["percent"]
        suffix = f"{value:g}%" if value is not None else tags[summary["source"]]
        flag = "【灰测】" if model["gray"] else ""
        parts.append(f"{model['name']}（{suffix}）{flag}")
    if parts and summary["source"] == "inferred" and summary.get("weak"):
        parts.append("弱倾向" if summary.get("tentative") else "难以区分")
    return " · ".join(parts) or "模型未知"
