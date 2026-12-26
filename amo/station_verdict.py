"""Conservative, per-run attribution for manual checks. No calls or stored answers."""

import math
from collections import Counter
from functools import lru_cache

from . import traceone

# The two probes both use number preference. Don't count them as independent
# votes or multiply their scores. Numeric shares depend on the exact bank and
# calibration. Keep the previous thresholds only for historical reports.
_LEGACY_REVISION = "63661b98e1581599a4b3483aa328bba97e4483e9"
_PREVIOUS_SEQUENCE_REVISION = "a948d008d14359abe101cb0945b7f27c524a62ba"
_SEQUENCE_REVISION = "fec1f13a4a747eddbe6b787dd07d4d70a6eb5c08"
_LEGACY_CORROBORATING = 0.75
_LEGACY_STRONG = 0.90
_TOKEN_STRONG = 0.90


@lru_cache(maxsize=1)
def _profiles():
    """Cache only frozen public reference rows. Never cache a probe answer."""
    bank, extra, _ = traceone._bank()
    rank = bank["expanded"]["rank"]
    refs = {
        name: tuple(tuple(rank["refs"][i][1]) for i in ids)
        for name, ids in zip(rank["routes"], rank["groups"], strict=True)
    }
    refs[extra["route"]] = tuple(tuple(row) for row in extra["refs"])
    return refs


def _compatible(brands, refs):
    """Full class-conditional conformal rank, fixed 5% lower tail, ties included.

    Append the query to one class. For each row, the Laplace-smoothed count of
    its answer at each slot in the *other* rows equals the inclusive count.
    Normalizers cancel within the class. Integer products avoid round-off ties.
    No guarantee of exchangeability across prompt, date or effort changes.
    """
    counts = [Counter(column) for column in zip(*refs, brands, strict=True)]

    def support(row):
        return math.prod(c[b] for c, b in zip(counts, row, strict=True))

    observed = support(brands)
    rank = 1 + sum(support(row) <= observed for row in refs)
    return 20 * rank > len(refs) + 1


def _check(brands, label, profiles):
    if label not in profiles or not _compatible(brands, profiles[label]):
        return "atypical"
    if any(
        _compatible(brands, refs) for name, refs in profiles.items() if name != label
    ):
        return "ambiguous"
    return "typical"


def analyze_trace(text):
    """Preserve the upstream decision. Add only a coarse check before disposal."""
    result = traceone.analyze(text)
    if result.get("status") != "ok" or result.get("partial") is not False:
        return {**result, "evidence": "incomplete"}
    bank, _, _ = traceone._bank()
    points, partial = traceone._parse(text, bank)
    evidence = "incomplete"
    if not partial and len(points) == 1:
        evidence = _check(points[0][1], result["label"], _profiles())
    return {**result, "evidence": evidence}


def _share(value):
    return value if type(value) in (int, float) and 0 <= value <= 1 else 0


def _group(name):
    """A slash in Dubias display metadata denotes one shared reference class."""
    from . import dubias

    try:
        models = dubias._bank()[0].models
    except ValueError:
        return None
    for key, title, family, _ in models:
        if key == name and "/" in title:
            # Some members omit a repeated family prefix.
            members = {part.strip().lower() for part in title.split("/")}
            return {key} | {
                part if part.startswith(f"{family}-") else f"{family}-{part}"
                for part in members
            }
    return set()


def _token_conflict(model, data):
    # 'match' tests the requested model. Compare against our candidate instead.
    if (
        data.get("kind") != "exact"
        or _share(data.get("share")) < _TOKEN_STRONG
        or data.get("baseline_delta") != 0
        or not data.get("family")
    ):
        return False
    from . import dubias

    try:
        tokens = dubias._bank()[1]
    except ValueError:
        return False
    if data["family"] not in tokens.ids:
        return False
    for rx, expected in tokens.patterns:
        if rx.search(model):
            return bool(expected and expected != data["family"])
    return False


def _data(results, item):
    row = results.get(item) or {}
    data = row.get("data") or {}
    return data if row.get("status") == data.get("status") == "ok" else {}


def _result(status, reason, zh, en, sources=(), model=None):
    return {
        "status": status,
        "reason": reason,
        "model": model,
        "sources": list(sources),
        "summary": zh,
        "summary_en": en,
    }


def verdict(results):
    """Preserve the closed-set lead separately from the cross-check verdict.

    A named TraceOne preference is more specific than a pooled numeric class.
    Keep the original single-probe order even if an open-set check abstains.
    Settings, receipts and ordinary conversation scores never break a tie.
    """
    digital = _data(results, "digital")
    trace = _data(results, "traceone")
    rows = digital.get("ranking") or []
    top = rows[0] if rows and digital.get("valid") == 3 else {}
    name, label = top.get("model"), trace.get("label")
    out = _assessment(results, digital, trace, top)
    out["candidate"] = label or name or None
    out["candidate_source"] = "traceone" if label else "digital" if name else None
    out["caution"] = None if out["reason"] in ("agree", "trace_only") else out["reason"]
    return out


def _assessment(results, digital, trace, top):
    if (results.get("traceone") or {}).get("unlisted"):
        return _result(
            "insufficient",
            "unlisted",
            "灰测型号尚未入库，以下结果仅供比较与已知型号的相似度。",
            "This rollout is unlisted. The results only show similarity to known models.",
        )
    name, share = top.get("model"), _share(top.get("share"))
    label = trace.get("label")
    evidence = trace.get("evidence", "legacy")
    revision = digital.get("revision")
    legacy = revision in (None, _LEGACY_REVISION)
    # New shares are calibrated against different references. A majority is
    # only a descriptive lead against all other *known* classes combined. It
    # cannot promote an ambiguous TraceOne result or certify a model alone.
    majority = share > 0.5
    compare = share >= _LEGACY_CORROBORATING if legacy else majority
    strong = legacy and share >= _LEGACY_STRONG
    both = ("digital", "traceone")
    if "traceone" in results and not label:
        return _result(
            "insufficient",
            "unrecognized",
            "TraceOne 缺少可用的比对结果，数字排名无法排除库外型号。",
            "No usable TraceOne match. The numeric ranking cannot rule out an unlisted model.",
        )
    if label and (
        trace.get("partial") or evidence not in ("typical", "ambiguous", "legacy")
    ):
        return _result(
            "insufficient",
            "unverified",
            "答卷不完整或超出候选的常见范围，暂不判断型号。",
            "The response is incomplete or atypical for this candidate. No verdict.",
            ("traceone",),
        )
    # The 89-class bank retains all 84 previous descriptors, including shared
    # groups. Display their saved verdicts under the original majority rule.
    # Only the current revision can supply a new cross-check or history link.
    known = revision in (_SEQUENCE_REVISION, _PREVIOUS_SEQUENCE_REVISION)
    if name and not legacy and not known:
        return _result(
            "insufficient",
            "revision",
            "这份报告使用了其他版本的数字指纹库，仅保留当时的排名。",
            "A different numeric reference bank was used. Only the original ranking is shown.",
            ("digital",),
        )
    group = _group(name) if name and compare else set()
    if group is None:
        # Cannot check whether this historical rank denotes a shared class.
        name = None
    if group and not label:
        return _result(
            "insufficient",
            "shared_group",
            "多个型号共用这一组数字指纹，无法单独确认具体型号。",
            "Several models share this numeric profile. It cannot identify a single model.",
            ("digital",),
        )
    if digital.get("repeated_sequence") is True:
        if not label or evidence != "typical":
            return _result(
                "insufficient",
                "repeated_sequence",
                "检测到重复数字序列，无法用三份独立答卷确认。仅保留原始排名。",
                "Repeated number sequences prevent an independent three-answer check. Only the original ranking is shown.",
                ("digital",),
            )
        out = _result(
            "single",
            "trace_only",
            "检测到重复数字序列，目前只有 TraceOne 提供线索。",
            "Number sequences repeat. Only TraceOne provides a lead.",
            ("traceone",),
            label,
        )
    elif label and group and label in group:
        out = _result(
            "single",
            "shared_group",
            "多个型号共用这一组数字指纹，具体型号只有 TraceOne 提供线索。",
            "Several models share this numeric profile. Only TraceOne suggests a specific model.",
            ("traceone",),
            label,
        )
    elif label and name and compare and label != name:
        return _result(
            "conflict",
            "disagree",
            "两项专用指纹指向不同型号，建议在相同条件下复测。",
            "The two probes disagree. Repeat under the same conditions.",
            both,
        )
    elif (
        name
        and compare
        and revision == _SEQUENCE_REVISION
        and digital.get("stable_lead") is not True
    ):
        # A fragile majority cannot confirm another result, settle an
        # ambiguous TraceOne decision, or establish a numeric baseline.
        if not label or evidence != "typical":
            return _result(
                "insufficient",
                "unstable",
                "数字首选未通过逐题剔除复核，仅保留原始排名。",
                "The numeric leader failed the leave-one-out check. Only the original ranking is shown.",
                ("digital",),
            )
        out = _result(
            "single",
            "trace_only",
            "数字首选未通过逐题剔除复核，目前只有 TraceOne 提供线索。",
            "The numeric leader failed the leave-one-out check. Only TraceOne provides a lead.",
            ("traceone",),
            label,
        )
    elif label and label == name and (compare if evidence == "typical" else strong):
        out = _result(
            "supported",
            "agree",
            "两项专用指纹指向同一型号，仍有可能是未收录的近似型号。",
            "Both probes agree. A similar unlisted model remains possible.",
            both,
            label,
        )
    elif label and name and compare:
        # Same lead, but the TraceOne profile also fits other candidates.
        out = _result(
            "single",
            "overlap",
            "两项首选相同，但 TraceOne 也符合其他型号的特征，仍难区分。",
            "Both probes agree on the leader, but other models fit the TraceOne response too.",
            ("traceone",),
            label,
        )
    elif label and "digital" in results:
        out = _result(
            "single",
            "trace_only" if evidence == "typical" else "overlap",
            "数字指纹没有明确指向某一型号，当前只有 TraceOne 提供线索。",
            "The numeric test has no clear lead. Only TraceOne suggests a model.",
            ("traceone",),
            label,
        )
    elif label and evidence == "typical":
        out = _result(
            "single",
            "trace_only",
            "只有 TraceOne 给出清晰线索，建议用数字指纹复核。",
            "Only TraceOne gives a clear lead. Check with the numeric probe.",
            ("traceone",),
            label,
        )
    elif label:
        out = _result(
            "single",
            "overlap",
            "这条线索较弱，无法排除其他近似型号。建议加测数字指纹。",
            "Weak lead. Similar models remain possible. Repeat with the numeric probe.",
            ("traceone",),
            label,
        )
    elif name and (strong if legacy else majority):
        out = _result(
            "single",
            "digital_only",
            "仅供库内参考，数字指纹会把未知型号排到相近候选中。",
            "Numeric lead only. An unlisted model can resemble a known one.",
            ("digital",),
            name,
        )
    else:
        return _result(
            "insufficient",
            "weak",
            "专用指纹证据不足，暂不判断型号。",
            "Not enough probe evidence to identify a model.",
        )
    if _token_conflict(out["model"], _data(results, "tokenizer")):
        return _result(
            "conflict",
            "tokenizer",
            "分词器与指纹候选不符，建议复测。",
            "The tokenizer disagrees with the fingerprint candidate. Repeat the check.",
            (*out["sources"], "tokenizer"),
        )
    return out
