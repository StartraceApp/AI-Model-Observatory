"""Public synthetic labels only, checked against the same frozen decisions."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from amo import live_audit as trial
from amo.engine import ingest
from amo.schema import Event
from amo.storage import Store, dump

A, B, C = "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra"
CAT = "b" * 64
DOC = {
    "ensemble": {
        "catalog": {"id": CAT, "labels": [A, B, C], "auxiliary": {"version": 1}}
    }
}
EPOCH = datetime.now(UTC) - timedelta(hours=2)


def stamp(m):
    return (EPOCH + timedelta(minutes=m)).isoformat()


@pytest.fixture
def db_store(tmp_path, monkeypatch):
    store = Store(tmp_path)
    (tmp_path / "references").mkdir(exist_ok=True)
    monkeypatch.setattr(trial, "_load_snapshot", lambda _: ({}, DOC))
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?,?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(stamp(0)))],
        )
    return store


def test_pool_uses_geometric_mean_but_retreats_on_single_turn_contradiction():
    prior = {A: 0.96, B: 0.03, C: 0.01}
    near = {A: 0.28, B: 0.58, C: 0.14}
    assert trial.combine(near, []) == (B, 1)
    assert trial.combine(near, [prior]) == (A, 2)
    assert trial.combine(near, [prior, {A: 0.90, B: 0.06, C: 0.04}]) == (A, 3)
    assert trial.combine({A: 0.11, B: 0.8, C: 0.09}, [prior, prior]) == (B, 1)
    with pytest.raises(ValueError):
        trial.combine(near, [{"outside": 1}])


def test_new_turn_is_frozen_without_reading_receipt_or_preview(db_store, monkeypatch):
    monkeypatch.setattr(trial.codex_calibration, "REFERENCE", CAT)
    monkeypatch.setattr(trial.codex_calibration, "predict", lambda catalog, ev: B)

    def signature(catalog, features, text, body):
        assert "response_model" not in features and "configured_model" not in features
        assert body.startswith("This is an invented") and text
        return C

    monkeypatch.setattr(trial.signature_trial, "predict", signature)

    def fake_attach(root, feat, text):
        feat["catalog_evidence"] = {"id": CAT, "values": [2, 1, 0]}
        return [A, B, C]

    monkeypatch.setattr("amo.reply_similarity.add_text_evidence", fake_attach)

    def capture(i, receipt):
        event = Event(
            event_id="id" + str(i),
            client="codex",
            source="live",
            conversation_id="session-one",
            message_id="message-" + str(i),
            observed_at=stamp(2 * i),
            phase="final",
            sequence=i,
            metadata={"rollout_audited": True, "configured_model": C},
            timing={"started_at": stamp(2 * i - 1)},
            text="This is an invented control response to check local inference and label separation. "
            * 9,
        )
        return ingest(
            db_store,
            event,
            background_epoch=stamp(0),
            private_only=True,
            response_receipt={"response_model": receipt} if receipt else {},
        )["record"]

    first = capture(1, B)
    second = capture(2, A)
    missing = capture(3, None)
    assert first["text_check"] == second["text_check"] == missing["text_check"]
    assert first["text_check"]["top"] == [A, B, C]
    assert first["text_check"]["signature"] == {
        "version": trial.signature_trial.VERSION,
        "top": C,
        "zh": False,
    }
    assert first["text_check"]["turns"] == 1  # duplicate vector
    assert first["text_check"]["weak"]
    assert "text_check" not in first["features"]
    stats = trial.audit(db_store)
    assert stats["n"] == 2 and stats["total"] == 3 and stats["missing"] == 1
    assert stats["hits"] == stats["alt_hits"] == 1 and stats["top3"] == 2
    assert stats["weak"] == 2 and stats["weak_hits"] == 1
    assert stats["models"] == 2 and stats["threads"] == 1
    assert stats["calibration"]["n"] == 2
    assert len(stats["signature"]) == 2
    assert sum(row["hits"] for row in stats["signature"]) == 0
    assert sum(row["base_hits"] for row in stats["signature"]) == 1
    assert stats["calibration"]["gained"] == stats["calibration"]["lost"] == 1
    assert "pair" not in first["text_check"] and "pair_n" not in stats
    with db_store.db(True) as db:
        db.execute(
            "UPDATE replies SET record=json_set(record,'$.response_model',?) WHERE id=?",
            (B, missing["id"]),
        )
    monkeypatch.setattr(
        trial, "catalog_ranking", lambda *_: pytest.fail("recalculated after receipt")
    )
    monkeypatch.setattr(
        trial.codex_calibration, "predict", lambda *_: pytest.fail("late prediction")
    )
    monkeypatch.setattr(
        trial.signature_trial, "predict", lambda *_: pytest.fail("late signature")
    )
    refreshed = trial.audit(db_store)
    assert sum(row["n"] for row in refreshed["signature"]) == 3
    monkeypatch.setattr(trial.signature_trial, "VERSION", "changed")
    assert trial.audit(db_store)["signature"] == []
    assert refreshed["calibration"]["hits"] == 2
    assert refreshed["calibration"]["base_hits"] == 1
    assert refreshed["n"] == 3 and refreshed["hits"] == 1 and refreshed["missing"] == 0


def sample(**changes):
    data = {
        "check": {"top": [A, B, C], "alt": B, "weak": True, "turns": 2},
        "body": A,
        "header": A,
        "conflict": None,
        "fp": None,
        "mixed": False,
        "reroute": None,
        "error": None,
        "conflicts": [],
        "reports": [],
        "preview": C,
        "tokens": 256,
    }
    return "thread", "pending", json.dumps(list((data | changes).values()))


def test_bounded_predictions_are_only_compared_after_receipt(monkeypatch):
    item = {
        "top": [A, B, C],
        "alt": C,
        "weak": True,
        "turns": 3,
        "text_revision": trial.TEXT_REVISION,
        "bounded": {
            "top": B,
            "zh": True,
            "shift": True,
            "version": trial.dynamic_evidence.VERSION,
        },
    }
    rows = [
        sample(check=item, tokens=120),
        sample(check=item, body=B, header=B, tokens=120),
        sample(check=item, body=None),
        sample(check=item, conflict=True),
        sample(check=item | {"bounded": item["bounded"] | {"version": "old"}}),
    ]
    monkeypatch.setattr(
        trial.dynamic_evidence, "evaluate", lambda *a: pytest.fail("late prediction")
    )
    result = trial._summarize(rows, {A, B, C})
    by_model = {s["model"]: s for s in result["bounded"]}
    assert result["n"] == 3 and result["hits"] == 2
    assert by_model[A]["lost"] == by_model[B]["gained"] == 1
    assert by_model[A]["previous_hits"] == by_model[A]["hits"] == 0
    assert by_model[B]["short_hits"] == by_model[B]["shifts"] == 1


def test_missing_and_conflicting_labels_count_toward_coverage_not_hits():
    rows = [
        sample(),
        sample(body=None),
        sample(header=B),
        sample(conflict=True),
        sample(check={}),
        sample(body=B, header=B, preview=B),
        sample(reports=[A, C]),
        sample(error="failed"),
        sample(mixed=True),
        sample(fp=True),
        sample(reroute=1),
    ]
    r = trial._summarize(rows, {A, B, C})
    assert r["n"] == r["weak"] == r["pooled"] == 2
    assert r["total"] == r["excluded"] + r["unscored"] + r["missing"] + r["n"] == 11
    assert r["missing"] == r["unscored"] == 1
    assert r["preview_n"] == 2 and r["preview_hits"] == 1
    assert r["preview_changed"] == 2 and r["preview_final_hits"] == 1


def test_channel_audit_compares_only_verified_pairs_and_keeps_weak_replies():
    labels = [A, B, C, *(f"other-{i}" for i in range(31))]
    catalog = {
        "id": CAT,
        "labels": labels,
        "auxiliary": {"labels": labels, "version": 1, "weight": 0.5},
    }
    raw = {
        "id": CAT,
        "ranking": trial.UNIFORM_RANKING,
        "values": [4, 3, 1] + [0] * 31,
        "auxiliary": [1, 5, 2] + [0] * 31,
    }

    def data(
        receipt=B, ev=raw, tokens=32, assisted=False, branch=False, lang="zh", **kw
    ):
        check = {"top": [B, A, C], "alt": B, "weak": True, "turns": 1}
        thread, review, packed = sample(
            body=receipt, header=receipt, check=check, tokens=tokens, **kw
        )
        return (
            thread,
            review,
            json.dumps([*json.loads(packed), ev, lang, assisted, branch]),
        )

    rows = [
        data(),
        data(A, tokens=255),
        data(C, assisted=True),
        data(C, branch=True),
        data(B, tokens=256),
        data(A, lang="en"),
        data(B, ev=raw | {"id": "x" * 64}),
        data(B, ev=raw | {"reader": {"version": 1}}),
        data(B, ev=raw | {"auxiliary": None}),
        data(B, ev=raw | {"values": [0] * 34}),  # frozen top three no longer match
        data(B, ev=raw | {"ranking": None}),
        data(B, ev=raw | {"auxiliary": [True] * 34}),
        data(B, ev=raw | {"values": [float("inf")] * 34}),
        data(B, conflict=True),
        data(None),
    ]
    report = trial._summarize(rows, set(labels), catalog=catalog)
    assert report["weak"] == report["n"] == 13
    assert report["channels"]["all"] == {
        "n": 6,
        "primary": 2,
        "auxiliary": 2,
        "combined": 2,
        "gained": 2,
        "lost": 2,
        "both_wrong": 2,
    }
    assert report["channels"]["zh_short"] == {
        "n": 2,
        "primary": 1,
        "auxiliary": 1,
        "combined": 1,
        "gained": 1,
        "lost": 1,
        "both_wrong": 0,
    }
    assert "values" not in dump(report) and "thread" not in dump(report["channels"])
    assert report["channels"]["confusions"] == [
        {
            "reported": m,
            "first": B,
            "n": 2,
            "short_n": int(m == A),
            "primary": 0,
            "auxiliary": 2,
            "both": 0,
        }
        for m in sorted((A, C))
    ]
    common = [3, 5, 1] + [0] * 31
    same = raw | {"values": common, "auxiliary": common}
    r = trial._summarize([data(A, ev=same)], set(labels), catalog=catalog)
    assert r["channels"]["confusions"][0]["both"] == 1
    assert (
        "confusions"
        not in trial._summarize([data()], set(labels), catalog=catalog)["channels"]
    )
    # A corrupt, missing or differently ordered channel must never be imputed.
    catalog["auxiliary"]["labels"] = labels[::-1]
    assert trial._summarize(rows, set(labels), catalog=catalog)["channels"] == {}


def test_joint_probe_audit_counts_both_gains_and_regressions():
    def item(label, *, kind="both", pick=B, **changes):
        recent = {
            "version": trial.probe_context.VERSION,
            "kind": kind,
            "top": pick,
            "zh": True,
        }
        check = {
            "top": [A, B, C],
            "alt": B,
            "weak": True,
            "turns": 1,
            "text_revision": trial.TEXT_REVISION,
            "recent": recent,
        }
        return sample(check=check, body=label, header=label, tokens=68, **changes)

    rows = [
        item(A),
        item(B),
        item(A, pick=A),
        item(B, kind="traceone"),
        item(B, kind="digital"),
        item(B, conflict=True),
        item(None),
    ]
    stats = trial._summarize(rows, {A, B, C})
    changed, gained = stats["recent"]
    assert changed["model"] == A and changed["n"] == 2
    assert (
        changed["lost"] == 1
        and changed["short_hits"] == 1
        and changed["short_base_hits"] == 2
    )
    assert gained["model"] == B and gained["n"] == gained["gained"] == 1
    assert stats["hits"] == 2 and stats["n"] == 5


def test_new_chinese_short_bias_decisions_are_paired_by_receipt(db_store, monkeypatch):
    cat = DOC["ensemble"]["catalog"] | {"terms": {"bias": [4, 0, 0]}}
    ev = {"id": CAT, "ranking": trial.UNIFORM_RANKING, "values": [3, 2, 1]}
    monkeypatch.setattr(trial, "_target", lambda _: True)
    monkeypatch.setattr(
        trial, "_load_snapshot", lambda _: ({}, {"ensemble": {"catalog": cat}})
    )
    with db_store.db() as db:

        def freeze(language, n):
            f = {"catalog_evidence": ev, "language": language, "usable_tokens": n}
            return trial.freeze(
                db_store.root, db, f, "s", "m", stamp(2), {}, "f", stamp(0)
            )

        new = freeze("zh", 32)
        assert new["top"][0] == A and new["zh_offset"]["top"] == B
        assert freeze("zh", 255)["zh_offset"] == new["zh_offset"]
        for lang, n in (("zh", 256), ("zh", 31), ("mixed", 80), ("en", 80)):
            assert "zh_offset" not in freeze(lang, n)
    rows = [
        sample(check=new, tokens=100),
        sample(check=new, tokens=100, body=B, header=B),
        sample(check=new, tokens=80, body=C, header=C),
        sample(check=new, tokens=80, body=None),
        sample(check=new, tokens=80, header=B),
        sample(check=new, tokens=256),
        sample(check=new | {"text_revision": "legacy"}, tokens=55),
        sample(check=new | {"zh_offset": {"top": B, "version": "old"}}, tokens=55),
        sample(check=new | {"zh_offset": new["zh_offset"] | {"top": A}}, tokens=55),
    ]
    result = trial._summarize(rows, {A, B, C})
    assert {
        s["model"]: (s["n"], s["base_hits"], s["hits"], s["gained"], s["lost"])
        for s in result["zh_offset"]
    } == {A: (2, 2, 1, 0, 1), B: (1, 0, 1, 1, 0), C: (1, 0, 0, 0, 0)}
    assert ev["values"] == [3, 2, 1]


def test_balanced_trial_is_frozen_by_model_before_receipts(db_store, monkeypatch):
    monkeypatch.setattr(trial, "_target", lambda _: True)
    seen = []

    def predict(cat, f, text):
        assert text == "synthetic" and "response_model" not in f
        seen.append(True)
        return B

    monkeypatch.setattr(trial.balanced_trial, "predict", predict)
    with db_store.db() as db:

        def freeze(lang, n, configured, text="synthetic"):
            f = {
                "language": lang,
                "usable_tokens": n,
                "catalog_evidence": {"id": CAT, "values": [3, 2, 1]},
            }
            return trial.freeze(
                db_store.root,
                db,
                f,
                "s",
                "id",
                stamp(2),
                {"configured_model": configured},
                "f",
                stamp(0),
                text=text,
            )

        first = freeze("zh", 128, A)
        assert first == freeze("zh", 128, B)
        assert set(first["balanced"]) == {"version", "top", "zh"}
        assert first["top"][0] == A and first["balanced"]["top"] == B
        assert "balanced" not in freeze("zh", 128, C, None)
        other = freeze("mixed", 128, C)
    assert len(seen) == 3
    rows = [
        sample(check=first, tokens=128),
        sample(check=first, tokens=200, body=B, header=B),
        sample(check=other, tokens=128, body=B, header=B),
        sample(check=first, tokens=256, body=B, header=B),
        sample(check=first, tokens=128, body=None),
        sample(check=first, tokens=128, header=C),
        sample(
            check=first | {"balanced": first["balanced"] | {"version": "old"}},
            tokens=80,
        ),
        sample(check=first | {"text_revision": "old"}, tokens=80),
    ]
    assert {r["model"]: r for r in trial._summarize(rows, {A, B, C})["balanced"]} == {
        A: {
            "model": A,
            "n": 1,
            "hits": 0,
            "base_hits": 1,
            "gained": 0,
            "lost": 1,
            "short_n": 1,
            "short_hits": 0,
            "short_base_hits": 1,
        },
        B: {
            "model": B,
            "n": 3,
            "hits": 3,
            "base_hits": 0,
            "gained": 3,
            "lost": 0,
            "short_n": 1,
            "short_hits": 1,
            "short_base_hits": 0,
        },
    }
    assert len(seen) == 3


def test_length_breakdown_preserves_uncertain_hits_and_excludes_missing_receipts():
    rows = [
        sample(tokens=32),
        sample(tokens=255, body=B, header=B),
        sample(tokens=256),
        sample(tokens=511),
        sample(tokens=512, body=C, header=C),
        sample(tokens=5000, header=C),
        sample(tokens=99, body=None),
    ]
    result = trial._summarize(rows, {A, B, C})
    assert result["lengths"] == [
        {"band": "short", "n": 2, "hits": 1},
        {"band": "medium", "n": 2, "hits": 2},
        {"band": "long", "n": 1, "hits": 0},
    ]
    assert sum(item["n"] for item in result["lengths"]) == result["n"] == 5
    assert sum(item["hits"] for item in result["lengths"]) == result["hits"] == 3


def test_codex_calibration_is_label_blind_and_requires_both_bound_channels():
    from copy import deepcopy

    from amo import codex_calibration as cal

    names = [f"model-{i}" for i in range(34)]
    catalog = {"id": cal.REFERENCE, "labels": names}
    ev = {
        "id": cal.REFERENCE,
        "ranking": "uniform-v1",
        "values": [0.0] * 34,
        "auxiliary": [0.0] * 34,
    }
    ev["values"][2] = 2.5
    ev["auxiliary"][17] = 5.0
    original = deepcopy(ev)
    assert cal.predict(catalog, ev) == names[17]
    assert (
        cal.predict(
            catalog, ev | {"configured_model": names[2], "response_model": names[2]}
        )
        == names[17]
    )
    assert ev == original
    assert cal.predict(catalog | {"id": "b" * 64}, ev) is None
    for invalid in (
        {"id": "b" * 64},
        {"ranking": "older"},
        {"values": [0.0] * 33},
        {"auxiliary": None},
        {"values": [float("nan")] * 34},
        {"auxiliary": [True] * 34},
    ):
        assert cal.predict(catalog, ev | invalid) is None


def test_calibration_uses_identical_frozen_rows_for_both_versions():
    cal = trial.codex_calibration

    def pair(prediction=B, version=cal.VERSION, **kw):
        check = {
            "top": [A, B, C],
            "turns": 1,
            "weak": True,
            "alt": A,
            "text_revision": trial.TEXT_REVISION,
            "calibration": {"top": prediction, "version": version},
        }
        return sample(check=check, **kw)

    rows = [
        sample(),
        pair(A),
        pair(B),
        pair(B, body=B, header=B),
        pair(B, body=B, header=B),
        pair(A, body=C, header=C),
        pair("other"),
        pair(B, version="retired"),
        pair(B, body=None),
        pair(B, conflict=True),
        pair(B, header=C),
    ]
    stats = trial._summarize(rows, {A, B, C})
    assert stats["n"] == 8 and stats["missing"] == 1 and stats["excluded"] == 2
    assert stats["calibration"] == {
        "n": 5,
        "hits": 3,
        "base_hits": 2,
        "gained": 2,
        "lost": 1,
    }


def test_only_consecutive_earlier_same_context_predictions_can_contribute(db_store):
    meta = {"background_main": True, "rollout_audited": True, "configured_model": C}
    saved = {
        "metadata": meta,
        "timing": {"started_at": stamp(1)},
        "family_id": "f1",
        "features": {"catalog_evidence": {"id": CAT, "values": [3, 1, 0]}},
        "text_check": {
            "version": trial.VERSION,
            "top": [A, B, C],
            "text_revision": trial.TEXT_REVISION,
        },
    }
    with db_store.db(True) as db:
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,
        sequence,phase,profile,record,raw) VALUES('r','codex','live','thread','m',?,?,1,'final','p',?,NULL)""",
            (stamp(2), stamp(2), dump(saved)),
        )

        def frames(**values):
            return trial._window(
                db,
                DOC,
                "thread",
                "next",
                stamp(3),
                meta | values,
                "f2",
                EPOCH,
                {A: 0.3, B: 0.4, C: 0.3},
            )

        assert len(frames()) == 1
        assert not frames(configured_model=B)
        assert not frames(branched_history=True)
        db.execute(
            "UPDATE replies SET record=json_remove(record,'$.text_check.text_revision')"
        )
        assert not frames()
        db.execute("UPDATE replies SET record=?", (dump(saved),))
        db.execute("UPDATE replies SET updated_at=?", (stamp(5),))
        assert not frames()
        db.execute(
            "UPDATE replies SET updated_at=?,record=json_remove(record,'$.text_check')",
            (stamp(2),),
        )
        assert not frames()  # historical scores are never silently enrolled
        assert not frames(reroute_count=1)


def _short_fixture():
    labels = [A, B, C, "model-d"]
    cat = {
        "id": CAT,
        "labels": labels,
        "auxiliary": {"version": 1, "weight": 0.4, "labels": labels},
    }
    doc = {"ensemble": {"catalog": cat}}

    def ev(values, aux=None):
        return {
            "id": CAT,
            "ranking": "uniform-v1",
            "values": values,
            "auxiliary": values if aux is None else aux,
        }

    def frame(values, *, size=310, time=2, aux=None):
        evidence = ev(values, aux)
        scores = trial.catalog_ranking(doc, {"catalog_evidence": evidence}, None)
        return scores, evidence, size, trial._instant(stamp(time))

    current = frame([0, 2, -2, -3], size=110, time=32, aux=[2, 0, -2, -3])
    return cat, doc, current, frame


def test_short_context_requires_recent_longer_concordant_evidence():
    cat, _, (dist, ev, size, _), frame = _short_fixture()
    assert trial.winner(dist) == B

    def check(*prior, n=size, evidence=ev):
        feat = {"usable_tokens": n, "catalog_evidence": evidence}
        return trial._short_check(cat, feat, dist, prior, stamp(32))

    good = frame([6, 0, 0, 0])
    single = {"version": trial.SHORT_VERSION, "top": B, "used": False}
    pooled = {"version": trial.SHORT_VERSION, "top": A, "used": True}
    assert check() == single
    assert check(good) == pooled
    assert check(good, n=255) == pooled
    assert check(good, n=256) is None
    assert check(good, n=31) is None
    assert check(good, evidence=ev | {"id": "c" * 64}) is None
    assert check(good, evidence=ev | {"auxiliary": None}) is None
    assert check(good, evidence=ev | {"auxiliary": ev["values"]}) == single
    assert check(frame([6, 0, 0, 0], time=1)) == single
    assert check(frame([6, 0, 0, 0], time=33)) == single
    assert check(frame([6, 0, 0, 0], size=size)) == single
    assert check(frame([6, 0, 0, 0], aux=[0, 2, 0, 0])) == single
    assert check(frame([0, 0, 0, 6])) == single
    assert check(frame([0, 0, 7, 0], time=5), good) == single


def test_short_experiment_counts_unchanged_replies_and_rejects_old_versions():
    def saved(top, used, **kw):
        prediction = {"version": trial.SHORT_VERSION, "used": used, "top": top}
        check = {
            "top": [A, B, C],
            "alt": A,
            "turns": 1,
            "weak": True,
            "text_revision": trial.TEXT_REVISION,
            "short_context": prediction,
        }
        prediction["version"] = kw.pop("version", trial.SHORT_VERSION)
        return sample(check=check, **({"tokens": 80} | kw))

    stats = trial._summarize(
        [
            saved(A, False),
            saved(B, True),
            saved(B, True, body=B, header=B),
            saved(A, True),
            saved(A, False, version="old"),
            saved(A, False, body=None),
            saved(A, False, conflict=True),
            saved(B, False),
            saved(A, True, tokens=256),
            sample(tokens=90),
        ],
        {A, B, C},
    )
    assert stats["short_context"] == {
        "n": 4,
        "used": 3,
        "base_hits": 3,
        "hits": 3,
        "gained": 1,
        "lost": 1,
    }


def test_short_freeze_preserves_single_and_does_not_match_unknown_context(
    db_store, monkeypatch
):
    _, doc, (dist, ev, size, _), frame = _short_fixture()
    feat = {"catalog_evidence": ev, "usable_tokens": size}
    monkeypatch.setattr(trial, "_target", lambda _: True)
    monkeypatch.setattr(trial, "_load_snapshot", lambda _: ({}, doc))
    prior = frame([6, 0, 0, 0])
    meta = {"background_main": True, "rollout_audited": True, "configured_model": C}
    with db_store.db(True) as db:
        for known in (True, False):
            context = meta if known else meta | {"configured_model": None}
            saved = {
                "metadata": context,
                "timing": {"started_at": stamp(1)},
                "family_id": "one",
                "features": {"catalog_evidence": prior[1], "usable_tokens": prior[2]},
                "text_check": {
                    "version": trial.VERSION,
                    "text_revision": trial.TEXT_REVISION,
                    "top": [A, B, C],
                },
            }
            db.execute(
                """INSERT OR REPLACE INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,
                sequence,phase,profile,record,raw) VALUES('r','codex','live','thread','m',?,?,1,'final','p',?,NULL)""",
                (stamp(2), stamp(2), dump(saved)),
            )
            result = trial.freeze(
                db_store.root,
                db,
                feat,
                "thread",
                "next",
                stamp(4),
                context,
                "two",
                stamp(0),
            )
            assert result["top"][0] == trial.winner(dist) == B
            assert result["short_context"]["used"] is known
            assert result["short_context"]["top"] == (A if known else B)
