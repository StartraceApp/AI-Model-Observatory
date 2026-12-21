"""Offline cross-checks using public, versioned Dubias data. No live calls."""

import json
import shutil
from unittest.mock import Mock

import pytest
from test_dubias_fixture import SAMPLES

from amo import dubias

QUESTIONS = [{"count": n} for n in (322, 303, 312)]


def test_verified_bank_and_multilingual_challenges():
    info = dubias.info()
    assert info["version"] == "0.4.0"
    assert info["revision"] == "a948d008d14359abe101cb0945b7f27c524a62ba"
    assert len(info["models"]) == 84
    assert info["reference_count"] == 4069
    assert (info["tokenizer_classes"], info["tokenizer_probes"]) == (62, 72)
    questions = dubias.challenges()
    assert (
        len({x["id"] for x in questions}) == len({x["count"] for x in questions}) == 3
    )
    assert all(
        292 <= x["count"] <= 332 and str(x["count"]) in x["prompt"] for x in questions
    )
    info["models"].clear()
    assert len(dubias.info()["models"]) == 84


def test_public_holdout_ranking_and_probability():
    # Ikaleio/dubias holdout/report/latest.json at the pinned revision.
    result = dubias.analyze(QUESTIONS, SAMPLES)
    assert result["valid"] == 3 and result["counts"] == [322, 303, 312]
    assert result["scope"] == "reference-closed-set"
    assert result["revision"] == dubias.info()["revision"]
    assert result["status"] == "ok"
    ranked = result["ranking"]
    assert [r["model"] for r in ranked[:3]] == [
        "gpt-6.3-astra",
        "gpt-6.2-astra",
        "gpt-6-astra",
    ]
    assert ranked[0]["share"] == pytest.approx(0.9989179025257026, abs=1e-9)
    assert sum(r["share"] for r in ranked) == pytest.approx(1)
    assert len(ranked) == 84


def test_no_false_ranking_with_missing_or_abnormal_answers():
    short = dubias.analyze(QUESTIONS, [*SAMPLES[:2], "partial"])
    assert short["status"] == "insufficient" and short["valid"] == 2
    assert short["ranking"] == []
    constant = dubias.analyze(QUESTIONS, ["1 " * 300] * 3)
    assert constant["status"] == "atypical" and constant["ranking"] == []
    with pytest.raises(ValueError):
        dubias.analyze(QUESTIONS, SAMPLES[:2])
    with pytest.raises(ValueError):
        dubias.analyze([{"count": True}] * 3, SAMPLES)


def test_installed_path_and_corruption(monkeypatch, tmp_path):
    path = tmp_path / "models" / "dubias"
    shutil.copytree(dubias.DATA, path)
    monkeypatch.setattr(dubias, "DATA", path)
    # Invoke the undecorated loader so simulated installation state never
    # affects the process-wide bank used by other tests.
    load = dubias._bank.__wrapped__
    assert load()[2] == dubias.info()
    source = path / "bank.json"
    source.write_bytes(source.read_bytes() + b" ")
    with pytest.raises(ValueError, match="校验和"):
        load()
    manifest = path / "manifest.json"
    manifest.write_text(json.dumps({"files": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="校验和"):
        load()


def counter(family, drift=0, baseline=32, jitter=False):
    bank = dubias._bank()[1]
    index = bank.ids.index(family)
    lookup = {
        bank.prompt(j): (p["id"], int(bank.counts[index, j]) + baseline)
        for j, p in enumerate(bank.probes)
    }
    asked = []

    def count(text):
        if text == bank.prompt(-1):
            return baseline + drift if asked else baseline
        name, tokens = lookup[text]
        asked.append(name)
        if jitter:
            tokens += 1 if len(asked) % 2 == 0 else -1
        return tokens

    return count, asked


@pytest.mark.parametrize(
    ("family", "match", "order"),
    [
        (
            "o200k",
            True,
            "my-prose hi-prose zh-mixed-num bo-prose ta-prose th-prose pa-prose zh-chemistry gen-han-3 zh-rare-chars",
        ),
        (
            "llama4",
            False,
            "my-prose hi-prose zh-mixed-num hy-prose th-prose ta-prose te-prose emoji-faces emoji-hands gen-han-3",
        ),
    ],
)
def test_matches_official_typescript_selection_and_posterior(family, match, order):
    count, asked = counter(family)
    result = dubias.probe_tokenizer(count, "gpt-6.3-astra")
    assert asked == order.split()
    assert result["status"] == "ok" and result["kind"] == "exact"
    assert result["calls"] == 12 and result["match"] is match
    assert result["family"] == family
    assert result["share"] == pytest.approx(0.9910218890864844, abs=1e-9)


def test_budget_and_unlisted_claim():
    count = Mock()
    result = dubias.probe_tokenizer(count, "unlisted", max_calls=5)
    assert result["calls"] == 0 and result["reason"] == "budget_too_small"
    with pytest.raises(ValueError):
        dubias.probe_tokenizer(count, "unlisted", max_calls=23)
    count.assert_not_called()
    count, asked = counter("deepseek-v3")
    result = dubias.probe_tokenizer(count, "example.unknown", max_calls=6)
    assert result["calls"] == 6 and len(asked) == 4
    assert result["claim_share"] is None and result["match"] is None


def test_unreliable_usage_never_triggers_a_mismatch():
    fixed = Mock(return_value=32)
    result = dubias.probe_tokenizer(fixed, "gpt-6.3-astra")
    assert result["status"] == "insufficient" and result["match"] is None
    assert result["calls"] == fixed.call_count == 4
    assert result["reason"] == "no_input_signal"
    for broken in (None, True, -1, 0):
        count = Mock(return_value=broken)
        result = dubias.probe_tokenizer(count, "gpt-6.3-astra")
        assert result["status"] == "insufficient" and result["match"] is None
        assert result["reason"] == "invalid_count"
        assert count.call_count == 1
    count, _ = counter("llama4", drift=1)
    result = dubias.probe_tokenizer(count, "gpt-6.3-astra")
    assert result["baseline_drift"] and result["match"] is None
    assert result["reason"] == "baseline_drift" and result["baseline_delta"] == 1
    count = Mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        dubias.probe_tokenizer(count, "gpt-6.3-astra")
    assert count.call_count == 1


def test_large_stable_prefix_and_small_per_request_jitter():
    count, _ = counter("o200k", baseline=11100)
    stable = dubias.probe_tokenizer(count, "gpt-6.3-astra")
    assert stable["match"] is True and stable["baseline_delta"] == 0
    assert stable["reason"] is None and stable["calls"] == 12
    count, _ = counter("o200k", baseline=11100, jitter=True)
    perturbed = dubias.probe_tokenizer(count, "gpt-6.3-astra")
    assert perturbed["kind"] == "related" and perturbed["family"] == "o200k"
    assert perturbed["claim_share"] < 0.1 and perturbed["match"] is None


@pytest.mark.parametrize(
    ("delta", "reason"), [(-1, "baseline_drift"), (-11100, "invalid_count")]
)
def test_bad_final_baseline_reason_without_recording_token_counts(delta, reason):
    count, _ = counter("o200k", drift=delta, baseline=11100)
    result = dubias.probe_tokenizer(count, "gpt-6.3-astra")
    assert result["status"] == "insufficient" and result["calls"] == 12
    assert result["reason"] == reason and result["match"] is None
    assert result["baseline_delta"] == (None if reason == "invalid_count" else delta)
    assert "11100" not in json.dumps(result)
