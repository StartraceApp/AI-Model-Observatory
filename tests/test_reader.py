"""READER invariants, including the optional worker and score replay boundary."""

import json

import numpy as np
import pytest
from scipy.fft import dct
from scipy.special import softmax

from amo import reader_runtime as runtime
from amo.model_inventory import UNIFORM_RANKING, _shares
from amo.reader import (
    WIDTH,
    Probe,
    clean_reply,
    export_head,
    fit_probe,
    load_head,
    select_layer,
    spectral_weights,
    split_prompts,
)
from amo.reader_proxy import LocalReader

CAT = {"id": "a" * 64, "labels": [f"model-{j}" for j in range(34)]}


@pytest.mark.parametrize("n", [1, 2, 17, 128, 511, 512])
def test_dc_ac_matches_orthonormal_dct_and_ignores_length(n):
    x = np.random.default_rng(501).normal(size=(n, 6))
    w = spectral_weights(n)
    y = w @ x
    ref = dct(x, axis=0, type=2, norm="ortho") / np.sqrt(n)
    np.testing.assert_allclose(y[0], x.mean(0), atol=1e-6)
    np.testing.assert_allclose(y[1], ref[1] if n > 1 else np.zeros(6), atol=1e-6)
    np.testing.assert_allclose((w @ (x + 7))[1], y[1], atol=1e-6)
    np.testing.assert_allclose((w @ x[::-1])[1], -y[1], atol=1e-6)


@pytest.mark.parametrize("n", [True, 0, -3, 513, 128.0])
def test_unsupported_lengths(n):
    with pytest.raises(ValueError):
        spectral_weights(n)


def test_input_scrubber():
    text = "GPT-6.3-astra 只是配置名称。\\nDemo contact demo@example.com https://example.com"
    clean = clean_reply(text)
    for name in ("gpt", "demo@example.com", "https://example.com"):
        assert name not in clean.lower()
    with pytest.raises(ValueError):
        clean_reply("x" * 4097)


def test_prompt_split_and_validation():
    q = [str(i) for i in range(25) for _ in range(3)]
    split = split_prompts(q)
    assert np.array_equal(split, split_prompts(q[::-1])[::-1])
    assert set(split) == set(range(5))
    for k in set(q):
        assert len({f for item, f in zip(q, split, strict=True) if item == k}) == 1
    y = np.tile(np.arange(3), 25)
    x = np.eye(3)[y]
    layer, loss = select_layer({21: x, 7: x, 14: x * 0}, y, ["a", "b", "c"], q)
    assert layer == 7 and max(loss[7]) == 0 and min(loss[14]) > 0.5
    with pytest.raises(ValueError):
        fit_probe(x, y, ["a", "b", "c", "d"])


def test_complete_34_head_is_deterministic_and_input_independent(tmp_path):
    y = np.tile(np.arange(34), 3)
    rng = np.random.default_rng(135)
    x = rng.normal(size=(34, WIDTH))[y]
    fit = fit_probe(x, y, CAT["labels"])
    scores = fit.logits(x)
    np.testing.assert_array_equal(scores.argmax(1), y)
    assert scores.shape == (102, 34)
    np.testing.assert_allclose(fit.logits(x[0]), scores[0], atol=1e-4)
    file = tmp_path / "model.npz"
    digest = export_head(file, fit, 14, CAT["id"])
    loaded, layer = load_head(file, digest, CAT["labels"], CAT["id"])
    assert layer == 14
    np.testing.assert_array_equal(loaded.logits(x), scores)
    for changes in [
        (digest, CAT["labels"][::-1], CAT["id"]),
        ("0" * 64, CAT["labels"], CAT["id"]),
        (digest, CAT["labels"], "b" * 64),
    ]:
        with pytest.raises(ValueError):
            load_head(file, *changes)
    with pytest.raises(ValueError):
        loaded.logits(np.full(WIDTH, np.nan))
    with pytest.raises(ValueError):
        export_head(file, fit, 29, CAT["id"])
    with pytest.raises(ValueError):
        export_head(file, fit_probe(x[:2], y[:2], ["a", "b"]), 1, CAT["id"])
    with pytest.raises(ValueError):
        Probe(("a", "a"), np.zeros(2), np.ones(2), np.ones((2, 2)), np.zeros(2))


def test_missing_config_and_bad_weights_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime, "_lookup", lambda *a: pytest.fail("unexpected inference")
    )
    f = {"usable_tokens": 60, "catalog_evidence": {"id": CAT["id"]}}
    runtime.attach(tmp_path, f, "example", CAT)
    assert "reader" not in f["catalog_evidence"]
    (tmp_path / "references").mkdir()
    (tmp_path / "references" / runtime.CONFIG).write_text("[]")
    runtime.attach(tmp_path, f, "example", CAT)
    with pytest.raises(ValueError):
        LocalReader(tmp_path)
    with pytest.raises(ValueError):
        LocalReader(tmp_path, (0,))
    with pytest.raises(ValueError):
        LocalReader(tmp_path, device="unavailable")


def test_cold_start_and_archived_scores_match(tmp_path, monkeypatch):
    seen = []

    class Stub:
        @staticmethod
        def score(text):
            seen.append(text)
            return None if len(seen) == 1 else [0.0] * 33 + [5.0]

    monkeypatch.setattr(runtime, "_lookup", lambda *a: Stub())
    (tmp_path / "references").mkdir()
    (tmp_path / "references" / runtime.CONFIG).write_text(
        json.dumps(
            {
                "enabled": True,
                "head_sha256": "d" * 64,
                "catalog": CAT["id"],
                "device": "cpu",
            }
        )
    )

    def invoke(n):
        ev = {"id": CAT["id"], "ranking": UNIFORM_RANKING, "values": [2.0] + [0.0] * 33}
        f = {
            "usable_tokens": n,
            "catalog_evidence": ev,
            "reported": "model-21",
            "configured": "model-9",
        }
        runtime.attach(tmp_path, f, "independent answer", CAT)
        return ev

    for n in [None, False, 31, 256]:
        assert "reader" not in invoke(n)
    assert not seen
    cold = invoke(65)
    assert "reader" not in cold
    hot = invoke(65)
    assert seen == ["independent answer", "independent answer"]
    assert set(hot["reader"]) == {"version", "head", "values"}
    assert "independent answer" not in json.dumps(hot)
    before = _shares(CAT, cold)
    after = _shares(CAT, hot)
    assert len(after) == 34 and after == _shares(CAT, json.loads(json.dumps(hot)))
    assert max(before, key=before.get) == "model-0"
    assert max(after, key=after.get) == "model-33"
    np.testing.assert_allclose(list(after.values()), softmax([1] + [0] * 32 + [2.5]))
    for malformed in (
        [0] * 33,
        [0] * 35,
        [0] * 33 + [None],
        [np.inf] * 34,
        [10**999] * 34,
    ):
        hot["reader"]["values"] = malformed
        assert _shares(CAT, hot) == before
    assert _shares(CAT, dict(hot, ranking="different")) is None
