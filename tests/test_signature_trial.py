"""Score only answer features using the distributed synthetic reference."""

import gzip
import json
from pathlib import Path

import numpy as np
import pytest

from amo import signature_trial as trial
from amo.ml.features import extract
from amo.model_inventory import UNIFORM_RANKING, catalog_mix
from amo.schema import reply_body


@pytest.fixture(scope="module")
def catalog():
    path = Path(__file__).resolve().parents[1] / "models/controlled/aux34-dec18.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)["style_model"]["ensemble"]["catalog"]


def signals(catalog, first=4, second=4):
    return {
        "id": catalog["id"],
        "ranking": UNIFORM_RANKING,
        "values": [3.0 * int(i == first) for i in range(34)],
        "auxiliary": [2.0 * int(i == second) for i in range(34)],
    }


def test_frozen_distribution_and_catalog_eligibility(catalog):
    p = trial._parameters()
    assert p["units"].shape == (632, 68) and (p["counts"] > 0).all()
    assert p["counts"].sum() == 632 and catalog["labels"] == p["labels"]
    ev = signals(catalog)
    values = trial._scores(catalog, ev, 128)
    base = np.array(catalog_mix(catalog, ev)[0])
    assert values.shape == (34,) and np.isfinite(values).all()
    np.testing.assert_allclose(np.exp(values), np.exp(base) / np.exp(base).sum())
    assert trial._scores(catalog, ev, 31) is None
    assert trial._scores(catalog, ev | {"reader": {}}, 128) is None
    assert trial._scores(catalog, ev | {"auxiliary": []}, 128) is None
    assert trial._scores(catalog, ev | {"id": "x"}, 128) is None
    assert trial._scores(catalog, ev | {"ranking": "old"}, 128) is None
    assert trial._scores(catalog | {"labels": catalog["labels"][::-1]}, ev, 128) is None


def test_changed_answer_is_recomputed_without_private_or_label_fields(
    catalog, monkeypatch
):
    import amo.reply_terms as terms

    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    original = terms.catalog_logits
    seen = []

    def record(cat, counts, features):
        assert set(features) == {"language", "usable_tokens", "behavior"}
        if cat is catalog:
            seen.append((counts, features))
        return original(cat, counts, features)

    monkeypatch.setattr(terms, "catalog_logits", record)

    def rank(model):
        body = (
            "我核对了两组不同的条目，已有的记录仍可查看。接下来请先检查保存位置，再确认目录能否正常打开。"
            + " 本次对照 "
            + model
            + "。"
            + "[查看](https://example.org/page)点击以后可以继续阅读余下的内容。"
        )
        text = reply_body(body)
        f = extract(text) | {
            "response_model": model,
            "catalog_evidence": signals(catalog, 1, 4),
        }
        snapshot = json.dumps(f)
        result = trial.predict(catalog, f, text, body)
        assert result in catalog["labels"]
        assert snapshot == json.dumps(f)
        return result

    assert rank("6.2-sol") == rank("6.3-astra")
    assert len(seen) == 2 and seen[0] == seen[1]
    assert seen[0][1]["usable_tokens"] >= 60


def test_bad_pack_and_unremoved_footer_do_not_create_decisions(
    catalog, monkeypatch, tmp_path
):
    text = "先保存文件，然后核对目录内容，确认是否可以阅读。" * 4
    f = {"catalog_evidence": signals(catalog), "usable_tokens": 128}
    assert trial.predict(catalog, f, text, text) == catalog["labels"][4]
    assert (
        trial.predict(
            catalog, f, text, text + "\n[指标](http://127.0.0.1:18765/#reply/abc)"
        )
        is None
    )
    assert trial.predict(catalog, f, text, None) is None
    monkeypatch.setattr(trial, "PACK", tmp_path / "missing.npz")
    trial._parameters.cache_clear()
    assert trial.predict(catalog, f, text, text) is None
    trial.PACK.write_bytes(b"0" * 351260)
    assert trial.predict(catalog, f, text, text) is None
