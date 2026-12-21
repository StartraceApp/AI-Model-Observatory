"""Explanations must be faithful for every catalog column, including nonleaders."""

import gzip
import itertools
import json
import math
from copy import deepcopy
from pathlib import Path

import pytest

from amo import catalog_explanation as report
from amo.ml.features import extract
from amo.model_inventory import _shares, without_primary_offset
from amo.reply_ensemble import _share
from amo.reply_terms import attach_term_scores, catalog_structure

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def catalog():
    with gzip.open(ROOT / "models/controlled/aux34-dec18.json.gz") as f:
        return json.load(f)["style_model"]["ensemble"]["catalog"]


def sample(catalog):
    # No chat or labels in the classifier input.
    text = (
        "我检查了导出结果，发现有两列采用了不同的日期格式。"
        "合并前需要先确认月份和日期的顺序，再用相同规则核对全部记录。"
        "示例文件已经通过检查，可以保留原文件继续对照。"
    )
    features = extract(text)
    artifact = {
        "ensemble": {"catalog": catalog, "terms": catalog["terms"] | {"id": "sample"}}
    }
    attach_term_scores(features, text, artifact)
    e = features.pop("catalog_evidence")
    return features, e


def test_all_columns_same_share_and_counterfactual(catalog):
    f, ev = sample(catalog)
    original = deepcopy((f, ev))
    shares = _shares(catalog, ev)
    assert len(shares) == 34 and f["language"] == "zh"
    assert "auxiliary" in ev
    seen = 0
    for model in catalog["labels"]:
        score, logits, coef = report._score(catalog, ev, f, shares, model)
        assert score["classes"] == 34 and score["baseline"] == 1 / 34
        assert score["share"] == shares[model]
        dropped = [
            v - (a + b)
            for v, a, b in zip(
                ev["values"],
                catalog["terms"]["bias"],
                catalog["shape"]["bias"],
                strict=True,
            )
        ]
        expected = _shares(catalog, ev | {"values": dropped})
        assert score["without_bias"] == {
            "share": expected[model],
            "rank": 1 + sum(s > expected[model] for s in expected.values()),
        }
        assert score["rank"] == 1 + sum(v > shares[model] for v in shares.values())
        assert [p["key"] for p in score["parts"]] == [
            "prior",
            "structure",
            "wording",
            "auxiliary",
        ]
        assert 1 / 34 + sum(p["delta"] for p in score["parts"]) == pytest.approx(
            shares[model], abs=1e-12
        )
        n, traits = report._comparisons(catalog, f, model, logits, coef)
        if not n:
            assert not traits
            continue
        seen += 1
        assert n >= 4 and traits
        t = traits[0]
        # Simulate substituting a single feature and rescore with the unchanged auxiliary channel.
        alt = f | {"behavior": f["behavior"] | {t["key"]: t["median"]}}
        trial = [
            v + a - b
            for v, a, b in zip(
                ev["values"],
                catalog_structure(catalog, alt),
                catalog_structure(catalog, f),
                strict=True,
            )
        ]
        assert _shares(catalog, ev | {"values": trial})[model] == pytest.approx(
            t["at_median"], abs=1e-12
        )
    assert seen == 31
    assert (f, ev) == original


def test_ranges_come_only_from_this_model_and_language(catalog):
    d = report._ranges()
    assert d["catalog"] == catalog["id"] and d["version"] == 1
    assert set(d["profiles"]) == set(catalog["labels"])
    counts = catalog["training"]["auxiliary"]["by"]
    for k, rows in d["profiles"].items():
        assert sum(row["samples"] for row in rows.values()) <= counts[k]
        for stats in rows.values():
            assert stats["samples"] >= 4 and set(stats) == {"samples", "traits"}
            for key, triple in stats["traits"].items():
                assert key in catalog["shape"]["columns"]
                a, b, c = triple
                assert 0 <= a <= b <= c and math.isfinite(c)


def test_subsets_match_direct_permutation_average():
    groups = {
        "prior": [-1.0, 1.0, 0.0],
        "structure": [0.0, 4.0, 2.0],
        "wording": [2.0, 0.0, 0.0],
        "auxiliary": [1.0, 2.0, -3.0],
        "reader": [1.0, 0.0, 0.0],
    }
    for i in range(3):
        changes = {k: [] for k in groups}
        for sequence in itertools.permutations(groups):
            v = [0.0] * 3
            for name in sequence:
                before = _share(v, i)
                v = [x + y for x, y in zip(v, groups[name], strict=True)]
                changes[name].append(_share(v, i) - before)
        for p in report._effects(groups, i, _share(v, i)):
            assert p["delta"] == pytest.approx(sum(changes[p["key"]]) / 120, abs=1e-12)
            assert p["alone"] == pytest.approx(_share(groups[p["key"]], i))


@pytest.mark.parametrize(
    "aux,reader", [(True, False), (False, True), (False, False), (True, True)]
)
def test_only_the_channels_actually_in_the_ranking_contribute(catalog, aux, reader):
    f, e = sample(catalog)
    if not aux:
        e["auxiliary"] = [0.0]
    e["reader"] = {
        "version": 1,
        "head": "a" * 64,
        "values": list(range(34 if reader else 33)),
    }
    shares = _shares(catalog, e)
    k = catalog["labels"][-1]
    score, logits, coef = report._score(catalog, e, f, shares, k)
    keys = [p["key"] for p in score["parts"]]
    assert ("auxiliary" in keys) == aux
    assert ("reader" in keys) == reader
    bias = [
        x + y
        for x, y in zip(catalog["shape"]["bias"], catalog["terms"]["bias"], strict=True)
    ]
    counter = [v - coef * b for v, b in zip(logits, bias, strict=True)]
    assert score["without_bias"]["share"] == pytest.approx(
        _share(counter, 33), abs=1e-12
    )
    assert sum(p["delta"] for p in score["parts"]) + 1 / 34 == pytest.approx(
        shares[k], abs=1e-12
    )
    assert report._score(catalog, e | {"id": "0" * 64}, f, shares, k) is None
    assert report._score(catalog, e | {"ranking": "legacy"}, f, shares, k) is None
    assert report._score(catalog, e, f, shares | {catalog["labels"][0]: 1.0}, k) is None
    assert report._score(catalog, e, f, shares, "unknown") is None


def test_damaged_ranges_do_not_change_or_hide_scores(catalog, monkeypatch):
    f, e = sample(catalog)
    shares = _shares(catalog, e)
    k = max(shares, key=shares.get)
    score, logits, coef = report._score(catalog, e, f, shares, k)
    monkeypatch.setattr(report, "_ranges", lambda: {"catalog": "broken"})
    assert report._comparisons(catalog, f, k, logits, coef) == (0, [])
    assert score["share"] == shares[k]


def test_offset_diagnostic_is_version_bound_and_fails_closed(catalog):
    _, ev = sample(catalog)
    for bad in (
        None,
        {},
        ev | {"ranking": "legacy"},
        ev | {"id": "0" * 64},
        ev | {"values": [True] * 34},
        ev | {"values": [1.0]},
    ):
        assert without_primary_offset(catalog, bad) is None
    assert without_primary_offset(catalog | {"terms": {}}, ev) is None
    assert without_primary_offset(catalog | {"shape": {}}, ev) is None


def test_shadow_classifier_only_accepts_full_matching_catalog(
    catalog, monkeypatch, tmp_path
):
    from amo import balanced_trial as bt

    f, ev = sample(catalog)
    text = "检查完成。数据中发现两种日期格式，需要统一后再做比较。"
    f["catalog_evidence"] = ev
    before = deepcopy(f)
    official = _shares(catalog, ev)
    result = bt.predict(catalog, f, text)
    assert result in catalog["labels"] and len(catalog["labels"]) == 34
    assert _shares(catalog, ev) == official and f == before
    assert (
        bt.predict(
            catalog, f | {"response_model": "other", "configured_model": "none"}, text
        )
        == result
    )
    assert bt.predict(catalog | {"labels": catalog["labels"][::-1]}, f, text) is None
    for wrong in (
        ev | {"auxiliary": None},
        ev | {"id": "a" * 64},
        ev | {"ranking": "legacy"},
        ev | {"reader": {"version": 1, "values": [0.0] * 34, "head": "a" * 64}},
    ):
        assert bt.predict(catalog, f | {"catalog_evidence": wrong}, text) is None
    assert bt.predict(catalog, f | {"usable_tokens": 31}, text) is None
    bt._parameters.cache_clear()
    monkeypatch.setattr(bt, "PACK", tmp_path / "missing.npz")
    assert bt.predict(catalog, f, text) is None
    assert _shares(catalog, ev) == official and f == before
