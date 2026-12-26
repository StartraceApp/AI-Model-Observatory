"""Manual attribution guardrails. No model or subscriber data is used."""

import copy
import json
from pathlib import Path

import pytest

from amo import dubias, traceone
from amo import station_verdict as station


def _item(**data):
    return {"status": "ok", "data": {"status": "ok", **data}}


def _numeric(name="alpha", share=0.95):
    return _item(valid=3, ranking=[{"model": name, "share": share}])


def _trace(label="alpha", evidence="typical"):
    return _item(label=label, evidence=evidence, partial=False)


def _check(**items):
    before = copy.deepcopy(items)
    result = station.verdict(items)
    assert items == before
    assert result["summary"] and result["summary_en"]
    return result["status"], result["model"]


def test_static_class_conditional_rank_and_ties():
    # 1/20 lies on the exclusion boundary. Tied values count in full.
    rows = [("a", "x")] * 19
    assert not station._compatible(("b", "y"), rows)
    assert station._compatible(("a", "x"), rows)
    assert station._compatible(("b", "y"), rows[:-1])
    assert station._compatible(("b", "y"), [*rows, ("c", "z")])
    refs = {"a": rows, "b": [("b", "y")] * 19}
    assert station._check(("a", "x"), "a", refs) == "typical"
    assert station._check(("a", "x"), "not_in_bank", refs) == "atypical"
    assert station._check(("a", "x"), "b", refs) == "atypical"
    assert station._check(("a", "x"), "a", {**refs, "c": rows}) == "ambiguous"


def test_original_trace_fields_are_preserved_and_answers_not_added():
    raw = Path(__file__).with_name("traceone-public-astra63-v1.jsonl").read_bytes()
    for text in (json.loads(raw.splitlines()[0])["response"], "invalid"):
        upstream = traceone.analyze(text)
        result = station.analyze_trace(text)
        assert result.pop("evidence") in {
            "typical",
            "ambiguous",
            "atypical",
            "incomplete",
        }
        assert result == upstream
    assert station.analyze_trace("invalid")["evidence"] == "incomplete"


def test_open_set_checks_never_change_a_public_traceone_closed_set_prediction():
    raw = Path(__file__).with_name("traceone-public-astra63-v1.jsonl").read_bytes()
    for line in raw.splitlines():
        row = json.loads(line)
        result = station.analyze_trace(row["response"])
        decision = station.verdict({"traceone": _item(**result)})
        assert decision["candidate"] == result["label"] == row["label"]
        assert decision["candidate_source"] == "traceone"
        if decision["model"] is None:
            assert decision["caution"] == "unverified"


def test_closed_set_lead_remains_visible_on_conflict_or_unlisted_run():
    numeric = _numeric("x", 0.99)
    trace = _trace("y")
    conflict = station.verdict({"digital": numeric, "traceone": trace})
    assert conflict["model"] is None and conflict["caution"] == "disagree"
    assert conflict["candidate"] == "y" and conflict["candidate_source"] == "traceone"
    unlisted = station.verdict({"digital": numeric, "traceone": {"unlisted": True}})
    assert unlisted["model"] is None and unlisted["caution"] == "unlisted"
    assert unlisted["candidate"] == "x" and unlisted["candidate_source"] == "digital"
    numeric["data"]["valid"] = 2
    assert station.verdict({"digital": numeric})["candidate"] is None


def test_new_score_is_a_closed_set_lead_only_and_never_promotes_overlap():
    new = _numeric("alpha", 1.0)
    new["data"]["revision"] = dubias.info()["revision"]
    new["data"]["stable_lead"] = True
    assert _check(digital=new) == ("single", "alpha")
    assert _check(digital=new, traceone=_trace()) == ("supported", "alpha")
    for trace in (_trace(evidence="ambiguous"), _item(label="alpha", partial=False)):
        assert _check(digital=new, traceone=trace) == ("single", "alpha")
    for share in (0.5, 0.01, float("nan"), True):
        new["data"]["ranking"][0]["share"] = share
        decision = station.verdict({"digital": new})
        assert decision["model"] is None and decision["candidate"] == "alpha"
        assert decision["caution"] == "weak"
        assert _check(digital=new, traceone=_trace()) == ("single", "alpha")


def test_numeric_revision_isolation_does_not_rewrite_saved_ranks():
    data = _numeric("alpha", 0.7)
    assert _check(digital=data) == ("insufficient", None)
    data["data"]["revision"] = station._LEGACY_REVISION
    assert _check(digital=data) == ("insufficient", None)
    data["data"]["revision"] = station._PREVIOUS_SEQUENCE_REVISION
    assert _check(digital=data) == ("single", "alpha")
    data["data"]["revision"] = station._SEQUENCE_REVISION
    assert _check(digital=data) == ("insufficient", None)
    data["data"]["stable_lead"] = True
    assert _check(digital=data) == ("single", "alpha")
    data["data"]["revision"] = "unknown-version"
    v = station.verdict({"digital": data, "traceone": _trace()})
    assert v["model"] is None and v["caution"] == "revision"
    assert v["candidate"] == "alpha"


def test_duplicate_sequence_cannot_confirm_or_overrule_a_trace():
    numeric = _numeric("alpha", 0.99)
    numeric["data"].update(
        revision=station._SEQUENCE_REVISION, stable_lead=False, repeated_sequence=True
    )
    assert _check(digital=numeric, traceone=_trace(evidence="ambiguous")) == (
        "insufficient",
        None,
    )
    for name in ("alpha", "other"):
        v = station.verdict({"digital": numeric, "traceone": _trace(name)})
        assert v["model"] == name and v["sources"] == ["traceone"]
        assert v["reason"] == "trace_only"


@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_unstable_lead_is_visible_but_cannot_confirm_a_model(value):
    numeric = _numeric("alpha", 0.99)
    numeric["data"].update(revision=station._SEQUENCE_REVISION, stable_lead=value)
    decision = station.verdict({"digital": numeric})
    assert decision["model"] is None and decision["candidate"] == "alpha"
    assert decision["caution"] == "unstable"
    assert _check(digital=numeric, traceone=_trace(evidence="ambiguous")) == (
        "insufficient",
        None,
    )
    with_trace = station.verdict({"digital": numeric, "traceone": _trace()})
    assert with_trace["reason"] == "trace_only"
    assert with_trace["sources"] == ["traceone"]
    assert _check(digital=numeric, traceone=_trace("other")) == ("conflict", None)


@pytest.mark.parametrize("name", ["alpha", "beta"])
def test_best_case_requires_agreement_and_ignores_nonprobe_evidence(name):
    extra = _item(reported=["another"], leader="another", support=3, share=1)
    items = {
        "conversation": extra,
        "tools": extra,
        "route": extra,
        "gray": _item(verdict="strong"),
    }
    assert _check(**items) == ("insufficient", None)
    assert _check(**items, traceone=_trace(name), digital=_numeric(name, 0.75)) == (
        "supported",
        name,
    )
    assert _check(**items, traceone=_trace(name), digital=_numeric("other", 0.75)) == (
        "conflict",
        None,
    )


def test_single_lead_never_upgraded_by_weak_or_incomplete_numeric_result():
    assert _check(digital=_numeric()) == ("single", "alpha")
    assert _check(digital=_numeric(share=0.89)) == ("insufficient", None)
    assert _check(traceone=_trace()) == ("single", "alpha")
    numeric = _numeric()
    numeric["data"]["valid"] = 2
    for row in (
        numeric,
        _numeric(share=0.74),
        _numeric(share=float("nan")),
        _numeric(share=True),
    ):
        assert _check(traceone=_trace(), digital=row) == ("single", "alpha")
        assert _check(digital=row) == ("insufficient", None)


def test_overlap_or_historical_record_needs_stronger_corroboration():
    for trace in (_trace(evidence="ambiguous"), _item(label="alpha", partial=False)):
        assert _check(traceone=trace) == ("single", "alpha")
        assert station.verdict({"traceone": trace})["reason"] == "overlap"
        assert _check(traceone=trace, digital=_numeric(share=0.89)) == (
            "single",
            "alpha",
        )
        assert _check(traceone=trace, digital=_numeric(share=0.9)) == (
            "supported",
            "alpha",
        )


def test_unknown_or_unavailable_probe_cannot_be_overridden_by_closed_ranking():
    for row in (
        _trace(evidence="atypical"),
        _trace(evidence="incomplete"),
        _trace(evidence="invalid"),
        _item(label="alpha", partial=True),
        {"status": "insufficient", "data": {"status": "unknown"}},
        {"status": "unsupported"},
        {"status": "failed"},
    ):
        assert _check(traceone=row, digital=_numeric(share=1)) == ("insufficient", None)


def test_merged_numeric_profile_cannot_confirm_or_contradict_its_members(monkeypatch):
    from types import SimpleNamespace

    fake = SimpleNamespace(models=[("a-v1", "a-v1/v2/a-v3", "a", "A")])
    monkeypatch.setattr(dubias, "_bank", lambda: (fake,))
    numeric = _numeric("a-v1", 1)
    assert _check(digital=numeric) == ("insufficient", None)
    for member in ("a-v1", "a-v2", "a-v3"):
        assert _check(digital=numeric, traceone=_trace(member)) == ("single", member)
    assert _check(digital=numeric, traceone=_trace("b-v1")) == ("conflict", None)


def test_tokenizer_can_veto_only_a_reliable_contradiction_to_candidate():
    name = traceone.info()["models"][0]
    pair = {"traceone": _trace(name), "digital": _numeric(name)}
    token = {
        "kind": "exact",
        "family": "o200k",
        "share": 0.95,
        "baseline_delta": 0,
        "match": False,
    }
    assert _check(**pair, tokenizer=_item(**token)) == ("supported", name)
    other = next(item for item in dubias._bank()[1].ids if item != "o200k")
    token.update(family=other, match=True)
    assert _check(**pair, tokenizer=_item(**token)) == ("conflict", None)
    for change in ({"baseline_delta": 1}, {"share": 0.8}, {"kind": "related"}):
        assert _check(**pair, tokenizer=_item(**(token | change))) == (
            "supported",
            name,
        )
