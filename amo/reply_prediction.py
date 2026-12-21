"""Read the independent text attribution for one monitored Codex reply."""

import json
import math
import sqlite3

from .storage import home


def _unavailable(reason):
    return {"status": "insufficient", "label": None, "reason": reason}


def _ranked_scores(score):
    probabilities = score.get("probabilities")
    scope = "conditional_on_registered_classes"
    if (
        not isinstance(probabilities, dict)
        or len(probabilities) < 2
        or score.get("probability_scope", scope) != scope
    ):
        return {}
    from .schema import safe_name

    for name, value in probabilities.items():
        if (
            not isinstance(name, str)
            or safe_name(name) != name
            or type(value) not in (float, int)
            or not 0 <= value <= 1
        ):
            return {}
    if not math.isclose(math.fsum(probabilities.values()), 1.0, abs_tol=1e-6):
        return {}
    peak = max(probabilities.values())
    labels = sorted(
        name
        for name, value in probabilities.items()
        if math.isclose(value, peak, rel_tol=1e-12, abs_tol=1e-15)
    )
    return {
        "top_labels": labels,
        "top_score": peak,
        "score_scope": scope,
        "candidate_shares": probabilities,
    }


def _text_decision(inference, *, draft=False):
    """Use AMO scheme A only. Scheme C includes the configured/reported model."""
    if not isinstance(inference, dict):
        return None
    schemes = inference.get("schemes")
    score = schemes.get("A") if isinstance(schemes, dict) else None
    if score is None and inference.get("scheme") == "A":
        score = inference
    if not isinstance(score, dict) or score.get("scheme") != "A":
        return None
    if score.get("uses_metadata") is not False:
        return None
    status, reason = score.get("status"), score.get("reason")
    scope = score.get("calibration_scope")
    valid_scope = (
        scope in ("matching_prefix", "full_response_transfer")
        if draft
        else scope == "full_response"
    )
    ranking = _ranked_scores(score) if valid_scope else {}
    if status in ("unknown", "insufficient"):
        result = {"status": status, "label": None, "reason": reason}
        if ranking:
            result.update(**ranking, draft=draft, scope=scope)
        return result
    name = score.get("label")
    if (
        status == "known"
        and reason == "unique_supported_candidate"
        and valid_scope
        and isinstance(name, str)
        and score.get("candidates") == [name]
    ):
        from .schema import safe_name

        if safe_name(name) == name:
            return {
                "status": "known",
                "label": name,
                "reason": reason,
                "scope": scope,
                "draft": draft,
                **ranking,
            }
    return _unavailable("unverified_candidate")


def reply_prediction(index, thread, turn, snapshot, *, draft=None, record_id=None):
    if (
        not snapshot
        or snapshot.get("reported_model")
        or snapshot.get("reported_models")
        or snapshot.get("state") not in ("active", "final")
    ):
        return None
    if (
        not index.settings["inference_enabled"]
        or not index.settings["features_enabled"]
    ):
        return _unavailable("disabled")
    try:
        return _from_sample(index, thread, turn, snapshot, draft, record_id)
    except (sqlite3.Error, ValueError, OSError, RecursionError):
        # The optional classifier cannot suppress independently measured reply timing.
        return _unavailable("sample_unavailable")


def _from_sample(index, thread, turn, snapshot, draft, record_id):
    conversation = index.key("codex", "live", index.key(str(thread)))
    record_id = record_id or index.key(conversation, str(turn))
    row = index.db.execute(
        """SELECT json_extract(record,'$.reported_model'), json_extract(record,'$.inference'),
                  json_extract(record,'$.features')
           FROM replies WHERE id=? AND conversation_id=? AND client='codex' AND source='live'
             AND phase='final' AND json_extract(record,'$.metadata.background_main')=1""",
        (record_id, conversation),
    ).fetchone()
    if row is not None:
        if row[0]:
            return None
        cached = _text_decision(json.loads(row[1]) if row[1] else {})
        if cached is not None:
            return cached
    directory = home() / "models"
    if not (directory / "codex" / "active.json").is_file():
        return _unavailable("untrained")
    from .ml import extract, predict

    if row is not None:
        features = json.loads(row[2]) if row[2] else {}
        if not isinstance(features, dict) or not features.get("behavior"):
            return _unavailable("no_features")
        partial = False
    elif snapshot["state"] == "active" and draft and draft.strip():
        if len(draft) > 500_000:  # Same text limit as the AMO event schema.
            return _unavailable("draft_too_long")
        from .schema import reply_body

        features = extract(reply_body(draft))
        partial = True
    else:
        return _unavailable(
            "awaiting_sample" if snapshot["state"] == "active" else "awaiting_capture"
        )
    inference = predict(features, "codex", directory, partial=partial)
    reason = inference.get("reason") or "no_text_decision"
    if reason == "untrained":
        # The active pointer exists, but a version directory or model file is missing.
        reason = "model_unavailable"
    return _text_decision(inference, draft=partial) or _unavailable(reason)


_REASONS = {
    "disabled": "本机已关闭行为推测",
    "untrained": "本机尚无已启用的 Codex 分类器",
    "awaiting_sample": "尚无本条回复的正文样本",
    "awaiting_capture": "正在等待本条回复的采集记录",
    "no_features": "本条回复没有可用的文本特征",
    "short_response": "回复过短",
    "ambiguous_candidates": "多个候选无法区分",
    "unsupported_language_or_task": "该语言或任务不在校准范围",
    "too_few_calibration_groups": "独立校准样本不足",
    "encoder_mismatch": "编码器与分类器不匹配",
    "draft_too_long": "草稿超出分类器输入上限",
    "sample_unavailable": "暂时无法读取本条回复的特征",
}


def prediction_text(result):
    if not result:
        return ""
    if result.get("top_labels"):
        leaders = result["top_labels"]
        names = "、".join(leaders[:3])
        if len(leaders) > 3:
            names += f"等{len(leaders)}个模型"
        rank = "并列最高" if len(leaders) > 1 else "最高"
        prefix = "草稿行为推测 " if result.get("draft") else "行为推测："
        explanation = (
            f"{prefix}{names}（登记模型内{rank}分 {100 * result['top_score']:.1f}/100）"
        )
        if result["status"] == "known":
            if leaders != [result["label"]]:
                explanation += "，校准通过的候选为 " + result["label"]
        elif result["status"] == "unknown":
            explanation += "，与登记模型特征不匹配，分类器拒识"
        else:
            explanation += "，" + _REASONS.get(result.get("reason"), "证据不足")
        if result.get("scope") == "full_response_transfer":
            explanation += "（沿用完整回复校准）"
        return explanation
    if result["status"] == "known":
        if result.get("scope") == "full_response_transfer":
            return "草稿行为推测（沿用完整回复校准） " + result["label"]
        prefix = "草稿行为推测 " if result.get("draft") else "行为推测 "
        return prefix + result["label"]
    if result["status"] == "unknown":
        return "行为推测：与已登记模型的特征不匹配"
    reason = result.get("reason") or ""
    if reason.startswith("model_unavailable") or reason in (
        "incompatible_features",
        "invalid_version",
    ):
        return "行为推测：本机分类器不可用"
    return "行为推测：" + _REASONS.get(reason, "证据不足")
