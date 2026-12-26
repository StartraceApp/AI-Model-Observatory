"""Merge observations without replacing missing evidence with inferred labels."""

import json
import os
import re
from datetime import UTC, datetime, timedelta

from .catalog_scope import CAPTIONS
from .schema import Event, reply_body, scrub
from .storage import Store, dump

EMPTY = {"status": "insufficient", "label": None, "probabilities": {}}
# A model name can contain a middle dot, but never span the caption separator.
_MODEL_PART = (
    r"(?:(?! · )[\w .:/+()@#$%·-]){1,128}"
    r"（(?:\d{1,3}(?:\.\d)?%|服务端|配置|请求|推测|参考)）(?:【灰测】)?"
)
_ID_PART = r"[\w.:/-]{1,128}(?:【灰测】)?"
_SCOPE_PART = "|".join(map(re.escape, CAPTIONS.values()))
_COMPARISON_PART = re.compile(
    rf"(?:{_SCOPE_PART})|库内最像 {_MODEL_PART}|"
    rf"(?:(?:近期双测|近期数字|近期TraceOne|综合参考) {_ID_PART}|近期专测分歧)|"
    rf"(?:(?:选择|配置|请求|回报|本轮回报|步骤回报|响应体) {_ID_PART}(?:、{_ID_PART})*|"
    rf"(?:指纹 )?{_MODEL_PART}|难以区分|弱倾向|回报未捕获|重启 Codex 接收回执|回执已关闭|回执未接入|回执入口异常|待终稿回执|后台离线|"
    r"⚠ (?:回报冲突|多个回报|回报不符|响应标识不符|配置不符|请求不符|指纹连续偏离)|"
    r"⚠ 上条(?:回报不符|发生改道|响应标识不符|回报切换|疑似改道|指纹连续偏离|数字复测不符)|"
    r"提示 (?:上轮检测到)?多轮指纹偏离，建议核对|"
    r"提示 上轮回报与多轮指纹有差异，建议核对|"
    r"提示 上条后端指纹变化|"
    rf"(?:新灰测|转正式) {_ID_PART}|上条首次出现灰测)"
)


def _comparison_footer(line):
    if not line.startswith("[") or not line.endswith("]") or len(line) > 4096:
        return False
    parts = line[1:-1].split(" · ")
    # Unprefixed model percentages may follow the fingerprint lead, but
    # must not turn arbitrary link text into an apparent comparison line.
    nearest = any(p.startswith("库内最像 ") for p in parts)
    if nearest and not any(p in CAPTIONS.values() for p in parts):
        return False
    if any("（" in p for p in parts) and not any(
        p.startswith(("指纹 ", "库内最像 ")) for p in parts
    ):
        return False
    return any(
        p.startswith(
            (
                "回报",
                "本轮回报 ",
                "步骤回报 ",
                "响应体 ",
                "重启 Codex 接收回执",
                "回执",
                "待终稿回执",
            )
        )
        for p in parts
    ) and all(_COMPARISON_PART.fullmatch(part) for part in parts)


_MONITOR_CAPTION = re.compile(
    rf"\[(?:模型未知|{_MODEL_PART}(?: · {_MODEL_PART})*(?: · (?:难以区分|弱倾向))?|"
    r"本条回复的监测结果(?: · 配置模型 [\w.-]+)?|"
    r"(?:模型未知|(?:本轮模型|模型|推测|配置|请求|参考) |配置模型 |实际模型未确认|"
    r"本轮服务端报告(?:过的)?模型 |(?:草稿)?行为推测[ ：（]|风格推测(?:并列)?首选 )"
    r"(?:[^\[\]\\\r\n]|\\[\[\]\\])* · (?:耗时暂不可用|"
    r"(?:(?:(?:截至)?发送前)?已用|总?耗时) (?:\d+ 小时 )?(?:\d+ 分 )?\d+(?:\.\d+)? 秒))\]"
)


_MEMORY_CITATION = re.compile(
    r"<oai-mem-citation>\r?\n<citation_entries>\r?\n"
    r"(?:[^<>\r\n]+:\d+-\d+\|note=\[[^\r\n]*\]\r?\n)+"
    r"</citation_entries>\r?\n<rollout_ids>\r?\n"
    r"(?:[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\r?\n)*"
    r"</rollout_ids>\r?\n</oai-mem-citation>"
)


def monitor_footer_candidate(text):
    """Look past a terminal Codex citation only to find a candidate AMO link."""
    text = text.rstrip("\r\n")
    if text.endswith("</oai-mem-citation>"):
        marker = text.rfind("\n<oai-mem-citation>")
        if marker != -1 and _MEMORY_CITATION.fullmatch(text, marker + 1):
            return text[:marker].rstrip("\r\n")
    return text


# Windows consoles may pad the last column before wrapping a wide glyph.
# Fix only component boundaries inside a verified, reply-bound local link.
# Do not normalize the reply, URL, arbitrary model IDs or whitespace in prose.
_CONSOLE_PADDING = re.compile(
    r"(?<=[\u3400-\u9fff【 ])[ \t\u00a0\u3000]+(?=[\u3400-\u9fff】])"
    r"|[ \t\u00a0\u3000]+(?=[（【）])"
)


def _split_monitor_footer(text, reply):
    body, _, last = monitor_footer_candidate(text).rpartition("\n")
    port = os.environ.get("AMO_PORT", "18765")
    target = f"(http://127.0.0.1:{port}/#reply/{reply})"
    if last.endswith(target) and len(last) <= 4096 + len(target):
        original = last[: -len(target)]
        line = _CONSOLE_PADDING.sub("", original)
        # "提示 " intentionally separates a Chinese prefix from Chinese text.
        # Preserve it even if the terminal also split an adjacent marker.
        line = re.sub(r"(?<= · 提示)(?=多轮指纹|上轮|上条后端指纹变化)", " ", line)
        if _MONITOR_CAPTION.fullmatch(line) or _comparison_footer(line):
            return body.rstrip("\r\n"), line[1:-1]
    return text, None


def without_monitor_footer(text, reply):
    return _split_monitor_footer(text, reply)[0]


_PREVIEW_SCORE = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._:/+-]{0,127})（(\d{1,3}(?:\.\d)?)%）(【灰测】)?"
)


def _caption_models(caption, labels):
    """Only the displayed, catalog-bound scores. Never a label for training or alerts."""
    if not caption or not labels:
        return None
    from .reply_display import CAPTION_LIMIT

    parts = caption.split(" · ")
    start = next(
        (i for i, part in enumerate(parts) if part.startswith(("指纹 ", "库内最像 "))),
        None,
    )
    if start is None:
        return None
    shown = []
    for item in parts[start:]:
        match = _PREVIEW_SCORE.fullmatch(
            item.removeprefix("指纹 ").removeprefix("库内最像 ") if not shown else item
        )
        if not match:
            break
        name, value, gray = match.groups()
        score = float(value)
        if (
            name not in labels
            or len(shown) >= CAPTION_LIMIT
            or any(m["name"] == name for m in shown)
            or score > (shown[-1]["percent"] if shown else 100)
        ):
            return None
        shown.append({"name": name, "percent": score, "gray": bool(gray)})
    if shown and sum(m["percent"] for m in shown) <= 100 + len(shown) * 0.05:
        return shown
    return None


def evidence(meta):
    reported = meta.get("resolved_model_slug") or meta.get("model_slug")
    selected = meta.get("selected_model")
    dom = meta.get("dom_model_slug")
    comparison = "unavailable"
    if selected and reported:
        comparison = (
            "same_identifier" if selected == reported else "different_identifiers"
        )
    conflicts = []
    if reported and meta.get("history_report") and reported != meta["history_report"]:
        conflicts.append("history_stream_difference")
    if dom and reported and dom != reported:
        conflicts.append("dom_report_difference")
    if (
        meta.get("resolved_model_slug")
        and meta.get("model_slug")
        and meta["model_slug"] != reported
    ):
        conflicts.append("report_fields_differ")
    return reported, comparison, conflicts


def summary(row):
    record = json.loads(row["record"])
    record["review"] = row["review"]
    return record


def separate_history(meta):
    """Historical resolution must never outrank a report observed on the live stream."""
    result = dict(meta)
    historical = result.pop("resolved_model_slug", None)
    model = result.pop("model_slug", None)
    if historical or model:
        result["history_report"] = historical or model
    return result


def change(db, r, kind, detail):
    db.execute(
        "INSERT INTO changes(reply_id,observed_at,kind,evidence) VALUES(?,?,?,?)",
        (r["id"], r["updated_at"], kind, dump(detail)),
    )


def refresh_thread(db, conversation, pivot=None):
    """Re-evaluate adjacent, chronologically supported transitions only."""
    clause = """conversation_id=? AND reported IS NOT NULL
        AND COALESCE(json_extract(record,'$.metadata.historical_dom'),0)=0
        AND COALESCE(json_extract(record,'$.metadata.branched_history'),0)=0"""
    fields = "id,reported,observed_at,updated_at"
    previous = None
    if pivot is None:
        db.execute(
            "DELETE FROM changes WHERE kind='reported_switch' AND reply_id IN (SELECT id FROM replies WHERE conversation_id=?)",
            (conversation,),
        )
        rows = db.execute(
            f"SELECT {fields} FROM replies WHERE {clause} ORDER BY observed_at,id",
            (conversation,),
        )
    else:
        previous = db.execute(
            f"SELECT {fields} FROM replies WHERE {clause} AND observed_at<? ORDER BY observed_at DESC,id DESC LIMIT 1",
            (conversation, pivot),
        ).fetchone()
        successor = db.execute(
            f"SELECT min(observed_at) FROM replies WHERE {clause} AND observed_at>?",
            (conversation, pivot),
        ).fetchone()[0]
        rows = db.execute(
            f"SELECT {fields} FROM replies WHERE {clause} AND observed_at BETWEEN ? AND ? ORDER BY observed_at,id",
            (conversation, pivot, successor or pivot),
        )
    for row in rows:
        db.execute(
            "DELETE FROM changes WHERE reply_id=? AND kind='reported_switch'",
            (row["id"],),
        )
        tied = db.execute(
            f"SELECT 1 FROM replies WHERE {clause} AND observed_at=? AND id<>? LIMIT 1",
            (conversation, row["observed_at"], row["id"]),
        ).fetchone()
        if tied:
            previous = None
            continue
        if previous and previous["reported"] != row["reported"]:
            ambiguous = db.execute(
                f"SELECT 1 FROM replies WHERE {clause} AND observed_at=? AND id<>? LIMIT 1",
                (conversation, previous["observed_at"], previous["id"]),
            ).fetchone()
            if not ambiguous:
                change(
                    db,
                    row,
                    "reported_switch",
                    {"from": previous["reported"], "to": row["reported"]},
                )
        previous = row


def profile_key(store, event, meta, reported, features):
    context = meta.get("context_length")
    context_band = context.bit_length() if context else None
    return store.key(
        event.client,
        event.source,
        reported or meta.get("configured_model"),
        meta.get("model_version"),
        meta.get("reasoning_effort"),
        features.get("language"),
        features.get("task"),
        features.get("version"),
        context_band,
        meta.get("tool_environment"),
        meta.get("task_difficulty"),
        meta.get("client_version"),
        features.get("encoder"),
        *(
            [
                meta.get("service_tier"),
                bool(meta.get("assisted")),
                bool(meta.get("mixed_configuration")),
            ]
            if event.client == "codex"
            else []
        ),
    )


def drift_sample(r):
    return {
        "profile": r["profile"],
        "inference": r["inference"],
        "id": r["id"],
        "time": r["observed_at"],
        "features": r["features"].get("behavior", {}),
        "latency_ms": r["timing"].get("ttft_ms"),
        "effort": r["metadata"].get("reasoning_effort"),
        "reported_model": r.get("reported_model"),
        "unknown": r["inference"]["status"] == "unknown",
        "reasoning_tokens": r["metadata"].get("reasoning_output_tokens"),
        "approved": False,
        "stream": r["conversation_id"],
    }


def route_condition(store, r):
    m = r["metadata"]
    if (
        r["conflicts"]
        or m.get("error_code")
        or m.get("historical_dom")
        or m.get("branched_history")
        or m.get("mixed_configuration")
        or m.get("assisted")
        or m.get("reroute_count")
        or m.get("web_capture") == "sse_fallback"
        or m.get("sse_reported") is False
    ):
        return None
    # Keep selection, requested configuration and prompt size comparable.
    # Never feed these fields into the independent text classifier.
    return store.key(
        m.get("selected_model"),
        m.get("requested_model_slug"),
        m.get("configured_model"),
        m.get("tool_environment"),
        (r["features"].get("input_chars") or 0).bit_length(),
        m.get("web_capture"),
    )


def thread_evidence(store, db, r):
    """Descriptive only. Stop at gaps, ties or a change of comparison conditions."""
    condition = route_condition(store, r)
    version = r["inference"].get("model_version")
    anchor = r.get("reported_model")
    if not condition or not version or not anchor or r["phase"] != "final":
        return []
    points = []
    recent = db.execute(
        """SELECT record,count(*) OVER (PARTITION BY observed_at) AS ties
        FROM replies WHERE conversation_id=? AND observed_at<=?
        ORDER BY observed_at DESC LIMIT 12""",
        (r["conversation_id"], r["observed_at"]),
    )
    for row in recent:
        item = json.loads(row["record"])
        prediction = item["inference"]
        score = prediction.get("schemes", {}).get("A", {})
        probs = score.get("probabilities", {})
        if (
            row["ties"] != 1
            or item["phase"] != "final"
            or item["profile"] != r["profile"]
            or item.get("reported_model") != anchor
            or route_condition(store, item) != condition
            or prediction.get("model_version") != version
            or prediction.get("provisional")
            or score.get("uses_metadata") is not False
            or score.get("calibration_scope") != "full_response"
            or anchor not in probs
            or score.get("status") == "unknown"
        ):
            break
        points.append(
            {
                "time": item["observed_at"],
                "reported_probability": probs[anchor],
                "candidate": score.get("label")
                if score.get("status") == "known"
                else None,
            }
        )
    return points[::-1]


def monitor(store, db, r):
    from .drift import observe

    row = db.execute(
        "SELECT state FROM profiles WHERE id=?", (r["profile"],)
    ).fetchone()
    sample = drift_sample(r)
    sample["condition"] = route_condition(store, r)
    sample["explicit_switch"] = bool(
        db.execute(
            "SELECT 1 FROM changes WHERE reply_id=? AND kind IN ('reported_switch','report_revision','configuration_change')",
            (r["id"],),
        ).fetchone()
    )
    result = observe(json.loads(row[0]) if row else None, sample)
    state = result.pop("state")
    db.execute(
        "INSERT INTO profiles VALUES (?,?,0) ON CONFLICT(id) DO UPDATE SET state=excluded.state",
        (r["profile"], dump(state)),
    )
    r["drift"] = result
    for alert in result.get("events", []):
        change(db, r, "drift", alert)
    return result.get("quarantine", False)


def ingest(
    store: Store,
    event: Event,
    *,
    private_only=False,
    background_epoch=None,
    background_reports=(),
    background_requests=(),
    response_receipt=None,
    receipt_audited=False,
):
    stamp = event.observed_at.astimezone(UTC).isoformat()
    thread = store.key(event.client, event.source, event.conversation_id)
    message = store.key(thread, event.message_id)
    receipt = store.key(event.client, event.source, event.event_id)
    training_thread = (
        thread
        if event.source == "live"
        else store.key(event.client, "live", event.conversation_id)
    )
    training_message = (
        message
        if event.source == "live"
        else store.key(training_thread, event.message_id)
    )
    # Identify our per-reply URL before scrub redacts all URLs.
    caption = caption_models = None
    if event.client == "codex":
        body, caption = _split_monitor_footer(event.text, training_message)
        text = reply_body(body) if background_epoch is not None else scrub(body)
    else:
        text = scrub(event.text)
    prompt = scrub(event.prompt)
    with store.db() as db:
        settings = store.settings(db)
    if (
        not settings["capture_enabled"]
        or event.client == "codex"
        and not settings["codex_enabled"]
    ):
        raise PermissionError("采集已暂停")
    timing = event.timing.model_dump(mode="json", exclude_none=True)
    tools = [t.model_dump(exclude_none=True) for t in event.tools]
    features = {}
    prefix_features = {}
    if settings["features_enabled"] and event.phase == "final" and text:
        from .ml import extract, prefixes

        # Reconstructed text prefixes have no verified intermediate timing or tool history.
        for size, prefix in prefixes(text):
            part = extract(prefix, prompt, {}, [])
            if not settings["store_vectors"]:
                part.pop("semantic", None)
            prefix_features[str(size)] = part
    with store.db(True) as db:
        settings = store.settings(db)
        if background_epoch is not None:
            from .monitor_capture import epoch_from

            if (
                event.client != "codex"
                or event.source != "live"
                or not private_only
                or not settings["monitor_enabled"]
                or not settings["features_enabled"]
                or epoch_from(db) != background_epoch
            ):
                raise PermissionError("后台采集已暂停")
            if db.execute(
                "SELECT 1 FROM cursors WHERE id=?", ("bg:deleted:" + message,)
            ).fetchone():
                return {"accepted": False, "record": {}}
        if private_only and (settings["save_raw"] or settings["store_vectors"]):
            raise PermissionError("请先关闭原文和向量保存")
        if (
            not settings["capture_enabled"]
            or event.client == "codex"
            and not settings["codex_enabled"]
        ):
            raise PermissionError("采集已暂停")
        previous = db.execute("SELECT * FROM replies WHERE id=?", (message,)).fetchone()
        duplicate = db.execute(
            "SELECT reply_id FROM receipts WHERE id=?", (receipt,)
        ).fetchone()
        if duplicate and duplicate[0] != message:
            raise ValueError("事件标识冲突")
        old = summary(previous) if previous else {}
        was_history = bool(old.get("metadata", {}).get("historical_dom"))
        promoted = was_history and event.metadata.historical_dom is False
        if previous and (duplicate or event.sequence <= previous["sequence"]):
            return {"accepted": False, "record": old}
        incoming = event.metadata.model_dump(exclude_none=True)
        if background_epoch is not None:
            # Internal provenance. The public Event schema does not accept this key.
            incoming["background_main"] = True
            if not settings["receipts_enabled"]:
                # Honor a concurrent opt-out between log lookup and commit.
                incoming.pop("model_slug", None)
                background_reports = ()
                response_receipt = None
            elif receipt_audited:
                # Authorized branch records stay out of main-session triggers.
                incoming["receipt_audited"] = True
        elif old.get("metadata", {}).get("background_main"):
            # Only the authenticated local collector may revise one of its observations.
            return {"accepted": False, "record": old}
        reparsed = event.client == "codex" and incoming.get(
            "parser_version", 0
        ) > old.get("metadata", {}).get("parser_version", 0)
        if previous and event.metadata.historical_dom and not was_history:
            # A page revisit may supply missing evidence. Preserve the live observation.
            if old["metadata"].get("web_capture") in ("sse", "sse_fallback"):
                incoming = separate_history(incoming)
            merged = incoming | old["metadata"] | {"historical_dom": False}
            if incoming.get("dom_model_slug"):
                merged["dom_model_slug"] = incoming["dom_model_slug"]
            reported, comparison, conflicts = evidence(merged)
            for kind in set(conflicts) - set(old["conflicts"]):
                change(db, dict(old, updated_at=stamp), kind, merged)
            revised = profile_key(store, event, merged, reported, old["features"])
            if revised != old["profile"]:
                change(
                    db,
                    dict(old, updated_at=stamp),
                    "profile_revision",
                    {"from": old["profile"], "to": revised},
                )
                old.update(
                    profile=revised, drift=None, review="quarantined", status="anomaly"
                )
            if conflicts or reported != old["reported_model"]:
                old.update(review="quarantined", status="anomaly")
            old.update(
                metadata=merged,
                reported_model=reported,
                comparison=comparison,
                conflicts=conflicts,
                sequence=event.sequence,
            )
            db.execute(
                "UPDATE replies SET record=?,review=?,sequence=?,profile=? WHERE id=?",
                (dump(old), old["review"], event.sequence, revised, message),
            )
            db.execute("INSERT INTO receipts VALUES (?,?)", (receipt, message))
            refresh_thread(db, thread, old["observed_at"])
            return {"accepted": True, "record": old}
        if (
            previous
            and not promoted
            and (
                previous["phase"] in ("cancelled", "error")
                and event.phase == "final"
                or previous["phase"] != "partial"
                and event.phase == "partial"
            )
        ):
            return {"accepted": False, "record": old}
        meta = incoming if reparsed else old.get("metadata", {}) | incoming
        if event.client == "codex" and (
            not settings["rollouts_enabled"] or incoming.get("rollout_audited") is False
        ):
            from .rollout_fields import METADATA_FIELDS

            for key in METADATA_FIELDS:
                meta.pop(key, None)
            if old.get("phase") == "final":
                meta.update(
                    {k: v for k, v in old["metadata"].items() if k in METADATA_FIELDS}
                )
        if promoted:
            if incoming.get("web_capture") in ("sse", "sse_fallback"):
                meta = separate_history(old["metadata"]) | incoming
            old.update(observed_at=stamp, phase="partial", drift=None, review="pending")
        if "intervals_ms" not in event.timing.model_fields_set:
            timing.pop("intervals_ms", None)
        timing = old.get("timing", {}) | timing
        if "tools" not in event.model_fields_set:
            tools = old.get("tools", [])
        if "text" not in event.model_fields_set:
            features = old.get("features", {})
            prefix_features = old.get("prefix_features", {})
        elif settings["features_enabled"] and text:
            from .ml import extract

            features = extract(text, prompt, timing, tools)
            if (
                background_epoch is not None
                and settings["inference_enabled"]
                and event.phase == "final"
            ):
                from .reply_similarity import add_text_evidence

                labels = add_text_evidence(store.root, features, text)
                caption_models = _caption_models(caption, labels)
        reported, comparison, conflicts = evidence(meta)
        if background_epoch is not None and len(background_reports) > 1:
            # A reroute identifies one request, not necessarily the final answer.
            # Preserve its original metadata but never train on a disputed label.
            reported, comparison = None, "unavailable"
            conflicts.append("multiple_reports")
        inference = EMPTY.copy()
        if (
            settings["inference_enabled"]
            and features
            and event.phase in ("partial", "final")
        ):
            from .ml import predict

            inference = predict(
                features,
                event.client,
                store.root / "models",
                metadata=dict(meta, reported_model=reported),
                partial=event.phase == "partial",
            )
        milestones = old.get("milestones", {})
        if (
            settings["features_enabled"]
            and settings["inference_enabled"]
            and text
            and event.phase == "partial"
        ):
            from .ml import extract, predict, prefixes

            for size, prefix in prefixes(text):
                if str(size) in milestones:
                    continue
                partial = predict(
                    extract(prefix, prompt, {}, []),
                    event.client,
                    store.root / "models",
                    partial=True,
                )
                milestones[str(size)] = {
                    k: partial.get(k)
                    for k in (
                        "status",
                        "label",
                        "probabilities",
                        "calibration_scope",
                        "reason",
                        "model_version",
                    )
                }
        if not settings["store_vectors"]:
            features.pop("semantic", None)
            for part in prefix_features.values():
                part.pop("semantic", None)
        profile = profile_key(store, event, meta, reported, features)
        family = (
            store.key("family", event.family_id or prompt.casefold().strip())
            if event.family_id or prompt
            else old.get("family_id", thread)
        )
        r = {
            "id": message,
            # Preserve separate observation histories while linking the same
            # platform message across live capture and later offline import.
            "training_thread": training_thread,
            "training_message": training_message,
            "client": event.client,
            "source": event.source,
            "conversation_id": thread,
            "message_id": message,
            "observed_at": old.get("observed_at", stamp),
            "updated_at": stamp,
            "sequence": event.sequence,
            "phase": event.phase,
            "profile": profile,
            "family_id": family,
            "reported_model": reported,
            "comparison": comparison,
            "conflicts": conflicts,
            "metadata": meta,
            "timing": timing,
            "tools": tools,
            "features": features,
            "prefix_features": prefix_features,
            "milestones": milestones,
            "inference": inference,
            "drift": old.get("drift"),
        }
        if background_epoch is not None:
            # A valid reply-bound link can carry a receipt without a ranking.
            # Preserve only its presence, independently of inference and trust.
            if event.phase == "final" and event.client == "codex":
                if "text" in event.model_fields_set:
                    r["footer_present"] = caption is not None
                elif "footer_present" in old:
                    r["footer_present"] = old["footer_present"]
            if caption_models:
                r["caption_models"] = caption_models
                parts = caption.split(" · ")
                r["caption_weak"] = "难以区分" in parts or "弱倾向" in parts
                if "弱倾向" in parts:
                    r["caption_tentative"] = True
            elif "text" not in event.model_fields_set and old.get("caption_models"):
                r["caption_models"] = old["caption_models"]
                if "caption_weak" in old:
                    r["caption_weak"] = old["caption_weak"]
                if old.get("caption_tentative"):
                    r["caption_tentative"] = True
            # Score once, before attaching the terminal response. Late receipts
            # can supply the comparison label, never a different prediction.
            if old.get("phase") == "final":
                if old.get("text_check"):
                    r["text_check"] = old["text_check"]
            elif event.phase == "final" and settings["inference_enabled"]:
                from .live_audit import freeze

                check = freeze(
                    store.root,
                    db,
                    features,
                    thread,
                    message,
                    timing.get("started_at"),
                    meta,
                    family,
                    background_epoch,
                    probe_scope=None
                    if conflicts
                    else (
                        settings,
                        background_requests,
                        {
                            k: (response_receipt or {}).get(k)
                            for k in (
                                "system_fingerprint",
                                "routing_conflict",
                                "fingerprint_conflict",
                            )
                        },
                    ),
                    text=text
                    if settings["features_enabled"] and "text" in event.model_fields_set
                    else None,
                    rank_body=body
                    if event.client == "codex"
                    and settings["features_enabled"]
                    and "text" in event.model_fields_set
                    else None,
                )
                if check:
                    r["text_check"] = check
            if len(background_reports) > 1:
                r["reported_models"] = background_reports
            if background_requests:
                r["requested_models"] = background_requests
            if response_receipt:
                from .reply_transport import system_fingerprint

                for key in (
                    "response_model",
                    "response_header_model",
                    "routing_conflict",
                    "fingerprint_conflict",
                ):
                    if response_receipt.get(key):
                        r[key] = response_receipt[key]
                if (
                    event.phase == "final"
                    and settings["receipts_enabled"]
                    and not r.get("routing_conflict")
                    and not r.get("fingerprint_conflict")
                    and (
                        fp := system_fingerprint(
                            response_receipt.get("system_fingerprint")
                        )
                    )
                ):
                    r["system_fingerprint"] = fp
        raw = None
        if settings["save_raw"]:
            saved = json.loads(previous["raw"]) if previous and previous["raw"] else {}
            raw = dump(
                {
                    "text": scrub(event.text)
                    if "text" in event.model_fields_set
                    else saved.get("text", ""),
                    "prompt": prompt
                    if "prompt" in event.model_fields_set
                    else saved.get("prompt", ""),
                }
            )
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                   observed_at=excluded.observed_at,updated_at=excluded.updated_at,sequence=excluded.sequence,phase=excluded.phase,profile=excluded.profile,
                   record=excluded.record,raw=excluded.raw""",
            (
                message,
                event.client,
                event.source,
                thread,
                message,
                r["observed_at"],
                stamp,
                event.sequence,
                event.phase,
                profile,
                dump(r),
                raw,
            ),
        )
        db.execute("INSERT INTO receipts VALUES (?,?)", (receipt, message))
        if event.client == "codex" and meta.get("configured_model"):
            before = db.execute(
                """SELECT json_extract(record,'$.metadata.configured_model'),
                json_extract(record,'$.metadata.reasoning_effort') FROM replies
                WHERE conversation_id=? AND observed_at<? ORDER BY observed_at DESC LIMIT 1""",
                (thread, r["observed_at"]),
            ).fetchone()
            current = (meta["configured_model"], meta.get("reasoning_effort"))
            db.execute(
                "DELETE FROM changes WHERE reply_id=? AND kind='configuration_change'",
                (message,),
            )
            if before and before[0] and tuple(before) != current:
                change(
                    db,
                    r,
                    "configuration_change",
                    {
                        "previous_model": before[0],
                        "previous_effort": before[1],
                        "model": current[0],
                        "effort": current[1],
                    },
                )
        if (
            old.get("metadata", {}).get("historical_dom")
            and not meta.get("historical_dom")
            and reported == old.get("reported_model")
        ):
            refresh_thread(db, thread, r["observed_at"])
        if reported and reported != old.get("reported_model"):
            seen = db.execute(
                """SELECT 1 FROM replies WHERE client=? AND source=? AND id<>?
                AND reported=? LIMIT 1""",
                (event.client, event.source, message, reported),
            ).fetchone()
            if not seen:
                change(db, r, "new_identifier", {"model": reported})
            if old.get("reported_model"):
                change(
                    db,
                    r,
                    "report_revision",
                    {"from": old["reported_model"], "to": reported},
                )
            refresh_thread(db, thread, r["observed_at"])
        for conflict in set(conflicts) - set(old.get("conflicts", [])):
            change(db, r, conflict, meta)
        if comparison == "different_identifiers" and comparison != old.get(
            "comparison"
        ):
            change(
                db,
                r,
                comparison,
                {"selected": meta["selected_model"], "reported": reported},
            )
        # Only the text-only estimate can independently contradict a registered report.
        # A time or tool shift alone is a separate observation.
        independent = inference.get("schemes", {}).get("A", {})
        mismatch = bool(
            event.phase == "final"
            and independent.get("status") == "known"
            and reported in independent.get("probabilities", {})
            and independent.get("label") != reported
        )
        if mismatch and not old.get("behavior_mismatch"):
            change(
                db,
                r,
                "behavior_mismatch",
                {
                    "reported": reported,
                    "text_candidate": independent["label"],
                    "model_version": inference.get("model_version"),
                },
            )
        r["behavior_mismatch"] = mismatch
        quarantine = bool(conflicts) or inference["status"] == "unknown" or mismatch
        if (
            event.phase == "final"
            and old.get("phase") != "final"
            and settings["drift_enabled"]
            and not meta.get("historical_dom")
            and features
        ):
            quarantine = monitor(store, db, r) or quarantine
        if old.get("phase") == "final" and profile != old.get("profile"):
            r["drift"] = None
            quarantine = (
                quarantine
                or not reparsed
                or bool((old.get("drift") or {}).get("calibrated_channels"))
            )
        review = "quarantined" if quarantine else old.get("review", "pending")
        if review == "approved" and (
            old.get("features") != features or old.get("profile") != profile
        ):
            review = "pending"
        r["status"] = "anomaly" if review == "quarantined" else inference["status"]
        db.execute(
            "UPDATE replies SET record=?,review=? WHERE id=?",
            (dump(r), review, message),
        )
        return {"accepted": True, "record": dict(r, review=review)}


def purge(store):
    with store.db(True) as db:
        days = store.settings(db)["retention_days"]
        if days:
            cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
            threads = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT conversation_id FROM replies WHERE updated_at<?",
                    (cutoff,),
                )
            ]
            db.execute("DELETE FROM replies WHERE updated_at<?", (cutoff,))
            db.execute(
                """DELETE FROM cursors WHERE id GLOB 'probe:job:*'
                AND (json_extract(state,'$.created_at')<? OR
                (json_extract(state,'$.reply_id') IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM replies WHERE replies.id=json_extract(cursors.state,'$.reply_id'))))""",
                (cutoff,),
            )
            for thread in threads:
                refresh_thread(db, thread)
            db.execute(
                "DELETE FROM profiles WHERE version=0 AND id NOT IN (SELECT DISTINCT profile FROM replies)"
            )
            db.execute("DELETE FROM diagnostics WHERE created<?", (cutoff,))
            db.execute("DELETE FROM monitor_week_checks WHERE week_end<?", (cutoff,))
            db.execute("DELETE FROM monitor_alerts WHERE time<?", (cutoff,))
            db.execute(
                "DELETE FROM cursors WHERE id LIKE 'bg:%' AND json_extract(state,'$.updated')<?",
                (cutoff,),
            )
            db.execute(
                "DELETE FROM rollout_notifications WHERE imported_at<?", (cutoff,)
            )
            from .rollout_monitor import remove_orphans

            remove_orphans(db)
        db.execute("DELETE FROM sessions WHERE expires<=unixepoch()")
        db.execute("DELETE FROM pairing WHERE expires<=unixepoch()")


def training_rows(db, client):
    for row in db.execute(
        """WITH linked AS (
            SELECT *,coalesce(json_extract(record,'$.training_message'),id) AS canonical
            FROM replies WHERE client=? AND phase='final' AND source!='replay'
        ), eligible AS (
            SELECT canonical FROM linked GROUP BY canonical
            HAVING count(distinct reported)=1 AND sum(review='quarantined')=0
        ), ranked AS (
            SELECT linked.*,row_number() OVER (
                PARTITION BY canonical ORDER BY (source='live') DESC,observed_at,id
            ) AS rank FROM linked JOIN eligible USING(canonical)
            WHERE review='approved' AND reported IS NOT NULL
              AND json_extract(record,'$.features.version') IS NOT NULL
        ) SELECT * FROM ranked WHERE rank=1 ORDER BY observed_at,id""",
        (client,),
    ):
        r = summary(row)
        if (
            not r["reported_model"]
            or not r["features"]
            or any(
                r["metadata"].get(k)
                for k in ("mixed_configuration", "assisted", "reroute_count")
            )
        ):
            continue
        yield {
            "client": client,
            "features": r["features"],
            "label": r["reported_model"],
            "label_source": "reported",
            "conversation_id": r.get("training_thread", r["conversation_id"]),
            "family_id": r["family_id"],
            "timestamp": r["observed_at"],
            "environment": r["metadata"].get("client_version") or client,
            "sample_id": r.get("training_message", r["id"]),
            "prefix_features": r.get("prefix_features", {}),
            "metadata": dict(r["metadata"], reported_model=r["reported_model"]),
        }
