"""Synthetic evidence and offline transports only. Never start Codex or use real credentials."""

import json
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from amo import inference as inf
from amo.api import create_app
from amo.storage import Store, dump, now

RID = "c" * 32
LABELS = [f"model-{j}" for j in range(34)]
CAT = {
    "labels": LABELS,
    "id": "a" * 64,
    "auxiliary": {"weight": 0.5, "version": 1, "labels": LABELS},
}
CONFIG = {"codex_model": inf.CODEX_MODELS[1]}
PRIVATE = "NEVER_SHARE_CHAT_OR_IDENTIFIERS"
BASE = "/api/inference"


@pytest.fixture
def review(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty-codex"))
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "no-home"))
    monkeypatch.setattr(inf.inventory, "_catalog", lambda root: CAT)
    monkeypatch.setattr(inf.transport, "_run", lambda *a, **kw: pytest.fail("real CLI"))
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda *a: pytest.fail("network")
    )
    store = Store(tmp_path / "local")
    record = {
        "client": "codex",
        "phase": "final",
        "metadata": {"configured_model": PRIVATE},
        "reported_model": PRIVATE,
        "tools": [PRIVATE],
        "features": {
            "raw": PRIVATE,
            "user": PRIVATE,
            "catalog_evidence": {
                "id": CAT["id"],
                "ranking": "uniform-v1",
                "values": [5.0, 2.0] + [0.0] * 32,
                "auxiliary": [6.0, 3.0] + [0.0] * 32,
                "extra": PRIVATE,
            },
        },
    }
    with store.db(True) as db:
        db.execute(
            "INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                RID,
                "codex",
                "live",
                PRIVATE,
                "anon",
                now(),
                now(),
                2,
                "final",
                PRIVATE,
                dump(record),
                PRIVATE,
            ),
        )
    return inf.Inference(store)


def change(review, op):
    with review.store.db(True) as db:
        record = json.loads(
            db.execute("SELECT record FROM replies WHERE id=?", (RID,)).fetchone()[0]
        )
        op(record)
        db.execute("UPDATE replies SET record=? WHERE id=?", (dump(record), RID))


def pick(prompt):
    assert PRIVATE not in prompt and RID not in prompt
    assert all(k not in prompt for k in LABELS)
    assert CAT["id"] not in prompt
    header, table = prompt.split("\n")
    assert header == inf.INSTRUCTION
    rows = json.loads(table)
    assert len(rows) == 34 and [a[0] for a in rows] == list(range(1, 35))
    assert all(len(row) == 5 and all(type(v) is int for v in row) for row in rows)
    return json.dumps({"choice": next(r[0] for r in rows if r[1] == 1)})


def test_enhanced_scoring_and_optional_review_are_independent(review):
    assert review.status()["enhanced"] is False
    assert review.configure("local", **CONFIG)["enhanced"] is True
    review.configure("api", **CONFIG, enhanced=True)
    state = inf.Inference(review.store).status()
    assert state["mode"] == "api" and state["enhanced"]
    review.configure("local", **CONFIG, enhanced=False)
    assert review.status()["enhanced"] is False
    assert review.preview(RID)["mode"] == "local"
    with pytest.raises(inf.ReviewError):
        review.configure("api", **CONFIG, enhanced="yes")


def test_defaults_and_local_work_without_optional_packages(review):
    assert review.status()["mode"] == "basic"
    assert review.status()["reader"] == "no_head"
    with pytest.raises(inf.ReviewError, match="disabled"):
        review.preview(RID)
    review.configure("local", **CONFIG)
    assert inf.Inference(review.store).status()["mode"] == "local"
    p = review.preview(RID)
    assert p["instruction"] is None and PRIVATE not in dump(p)
    assert review.run(p["ticket"], True) == {
        "mode": "local",
        "candidate": LABELS[0],
        "agreement": True,
        "input_tokens": 0,
        "output_tokens": 0,
    }
    with pytest.raises(inf.ReviewError, match="expired"):
        review.run(p["ticket"], True)
    change(
        review,
        lambda r: r["features"]["catalog_evidence"].update(auxiliary=[0, 6] + [0] * 32),
    )
    assert review.run(review.preview(RID)["ticket"], True)["candidate"] is None


def test_subscription_explicit_bound_to_preview_no_retry(review, monkeypatch):
    calls = []

    @contextmanager
    def fake(model):
        assert model == CONFIG["codex_model"]

        def respond(prompt):
            calls.append(prompt)
            return pick(prompt), 902, 9

        yield respond

    monkeypatch.setattr(inf.transport, "subscription", fake)
    review.configure("codex", **CONFIG)
    p = review.preview(RID)
    with pytest.raises(inf.ReviewError, match="unconfirmed"):
        review.run(p["ticket"], False)
    assert not calls
    assert review.run(p["ticket"], True)["candidate"] == LABELS[0]
    assert calls == [inf._prompt(p["rows"])]
    with pytest.raises(inf.ReviewError, match="expired"):
        review.run(p["ticket"], True)
    new = review.preview(RID)
    review.configure("api", **CONFIG)
    with pytest.raises(inf.ReviewError, match="expired"):
        review.run(new["ticket"], True)
    with pytest.raises(inf.ReviewError, match="no_key"):
        review.run(review.preview(RID)["ticket"], True)
    assert len(calls) == 1


def test_official_api_only_no_redirects_no_key_echo(monkeypatch, review):
    calls = []
    transport = httpx.Client

    def respond(request):
        assert str(request.url) == inf.ENDPOINT
        assert request.method == "POST"
        body = json.loads(request.content)
        assert body["tools"] == [] and body["store"] is False
        assert body["text"]["format"]["strict"] is True
        assert body["model"] == inf.API_MODEL and "dummy-value" not in dump(body)
        calls.append(body["input"])
        if len(calls) > 1:
            return httpx.Response(307, headers={"Location": "https://invalid.invalid"})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "usage": {"input_tokens": 808, "output_tokens": 18},
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {"type": "output_text", "text": pick(body["input"])}
                        ],
                    }
                ],
            },
        )

    def fake(**kw):
        assert kw["follow_redirects"] is False and kw["trust_env"] is False
        return transport(transport=httpx.MockTransport(respond), **kw)

    monkeypatch.setattr(inf.httpx, "Client", fake)
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-value")
    cfg = review.configure("api", **CONFIG)
    p = review.preview(RID)
    assert not calls and cfg["api_configured"]
    answer = review.run(p["ticket"], True)
    assert calls == [inf._prompt(p["rows"])] and answer["candidate"] == LABELS[0]
    assert answer["input_tokens"] == 808 and answer["output_tokens"] == 18
    assert "dummy-value" not in dump([cfg, p, answer])
    with pytest.raises(inf.ReviewError, match="provider"):
        review.run(review.preview(RID)["ticket"], True)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        "{}",
        '{"choice":false}',
        '{"choice":1.2}',
        '{"choice":0,"extra":1}',
        '{"choice":35}',
        "bad-output",
    ],
)
def test_invalid_provider_output_not_stored(review, monkeypatch, response):
    review.configure("api", **CONFIG)
    monkeypatch.setattr(inf, "_api", lambda prompt: (response, 42, 2))
    p = review.preview(RID)
    with pytest.raises(inf.ReviewError, match="invalid"):
        review.run(p["ticket"], True)
    with pytest.raises(inf.ReviewError, match="expired"):
        review.run(p["ticket"], True)


def test_changed_records_invalidated_and_opt_out(review, monkeypatch):
    review.configure("api", **CONFIG)
    p = review.preview(RID)
    change(review, lambda r: r["features"]["catalog_evidence"].update(values=[1] * 34))
    with pytest.raises(inf.ReviewError, match="expired"):
        review.run(p["ticket"], True)
    p = review.preview(RID)
    clock = inf.monotonic()
    monkeypatch.setattr(inf, "monotonic", lambda: clock + 400)
    with pytest.raises(inf.ReviewError, match="expired"):
        review.run(p["ticket"], True)
    change(review, lambda r: r.update(phase="partial"))
    with pytest.raises(inf.ReviewError, match="no_evidence"):
        review.preview(RID)
    with review.store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES('inference_enabled','false')"
        )
    with pytest.raises(inf.ReviewError, match="disabled"):
        review.preview(RID)


def test_review_can_pick_any_of_the_34_candidates(review, monkeypatch):
    review.configure("api", **CONFIG)
    p = review.preview(RID)
    last = next(row[0] for row in p["rows"] if row[1] > 1 and row[3] > 1)
    monkeypatch.setattr(
        inf, "_api", lambda prompt: (json.dumps({"choice": last}), 15, 7)
    )
    chosen = review.run(p["ticket"], True)
    assert chosen["candidate"] in LABELS[1:] and not chosen["agreement"]


def test_review_api_is_paired_and_requires_explicit_consent(review):
    origin = "http://127.0.0.1:18765"
    c = TestClient(create_app(review.store, 18765), base_url=origin)
    assert c.get(BASE).status_code == 401
    c.headers["authorization"] = "Bearer " + review.store.pair(
        review.store.pairing(), origin
    )
    assert c.get(BASE).json()["mode"] == "basic"
    assert (
        c.post(
            BASE + "/config", json={**CONFIG, "mode": "local", "key": PRIVATE}
        ).status_code
        == 422
    )
    assert c.post(BASE + "/config", json={**CONFIG, "mode": "local"}).status_code == 200
    assert (
        c.post(BASE + "/preview", json={"reply_id": RID, "text": PRIVATE}).status_code
        == 422
    )
    ticket = c.post(BASE + "/preview", json={"reply_id": RID}).json()["ticket"]
    for value, code in [(1, 422), (False, 409), (True, 200), (True, 409)]:
        res = c.post(BASE + "/run", json={"ticket": ticket, "confirmed": value})
        assert res.status_code == code and PRIVATE not in res.text
    assert (
        c.post(
            BASE + "/config",
            json={**CONFIG, "mode": "api"},
            headers={"origin": "https://invalid.invalid"},
        ).status_code
        == 403
    )
