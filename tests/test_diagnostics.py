import json
import re

import httpx
import pytest

from amo import diagnostics as d
from amo.storage import Store


@pytest.fixture
def enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    with Store().db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings(name,value) VALUES ('active_enabled','true')"
        )


@pytest.mark.parametrize("dimension", d.DIMENSIONS)
@pytest.mark.parametrize("split", d.SPLITS)
def test_seeded_variants_and_scoring(dimension, split):
    for level in range(1, 6):
        item = d.generate(dimension, 17, level, 0, split)
        alternate = d.generate(dimension, 17, level, 1, split)
        assert item == d.generate(dimension, 17, level, 0, split)
        assert alternate["id"] != item["id"]
        assert alternate["group"] == item["group"]
        assert item["_key"] == alternate["_key"]
        assert "_key" not in d.public_item(item)
        if dimension == "coding":
            assert d.grade(item, "raise Exception()")["score"] is None
        else:
            assert d.grade(item, json.dumps(item["_key"]))["score"] == 1
            assert d.grade(item, "I decline")["score"] == 0


def test_validation_families_and_independent_rules():
    assert len({d.generate("math", 1, split=s)["family"] for s in d.SPLITS}) == 3
    item = d.generate("math", 11)
    values = json.loads(re.search(r"\[[\d,]+\]", item["prompt"])[0])
    assert item["_key"] == sum(x * x for x in values) - sum(values)
    for split in d.SPLITS:
        item = d.generate("planning", 1, split=split)
        graph = json.loads(re.search(r"\{.*\}", item["prompt"])[0])
        done = set()
        for step in item["_key"]:
            available = {
                k for k, v in graph.items() if k not in done and set(v) <= done
            }
            batch = {step} if isinstance(step, str) else set(step)
            assert batch <= available
            if split == "acceptance":
                assert batch == available
            done |= batch
        assert done == set(graph)


def test_strict_json_and_grade_privacy():
    item = d.generate("math", 1) | {"_key": 1}
    for bad in ("true", "1.0", '{"a":0,"a":1}', "1 trailing", "PRIVATE_INPUT"):
        result = d.grade(item, bad)
        assert result["score"] == 0 and "PRIVATE_INPUT" not in json.dumps(result)
    assert d.grade(d.generate("tools", 1), "null")["details"]["simulated_tools"]


def test_sandbox_gate_and_hidden_oracles(monkeypatch):
    item = d.generate("coding", 2)
    calls = []

    def reference(source, args):
        calls.append(source)
        a, k = args
        count = 0
        for i in range(len(a)):
            running = 0
            for j in range(i, len(a)):
                running += a[j]
                count += running == k
        return "ok", count

    monkeypatch.setattr(d, "run_case", reference)
    assert d.grade(item, "untrusted")["status"] == "sandbox_required"
    assert not calls
    result = d.grade(item, "untrusted", sandbox=True)
    assert calls and result["score"] == 1
    assert "untrusted" not in json.dumps(result)
    monkeypatch.setattr(d, "run_case", lambda *a: ("sandbox_unavailable", None))
    assert d.grade(item, "x", sandbox=True)["score"] is None


def test_selection_and_coverage():
    candidates = [d.generate("math", 1, x) for x in range(1, 6)]
    assert d.select_item(candidates, [])["difficulty"] == 2
    history = [dict(candidates[1], score=1)]
    assert d.select_item(candidates, history)["difficulty"] == 3
    assert d.select_item([d.generate("math", 1, split="acceptance")], history) is None
    history.append(dict(candidates[1], score=None))
    assert d.profile(history)[0]["graded"] == 1
    assert d.next_difficulty([{"difficulty": 1, "score": 0}]) == 1


def test_local_budget_and_response_minimization(enabled):
    items = [d.generate("math", x) for x in (1, 2)]
    assert d.estimate(items)["estimated_cost"] is None
    assert d.estimate(items, 100, 1, 2)["estimated_cost"] > 0
    seen = []

    def mock(request):
        item = items[len(seen)]
        assert "cookie" not in request.headers
        payload = json.loads(request.content)
        assert payload["messages"] == [{"role": "user", "content": item["prompt"]}]
        assert "_key" not in payload
        seen.append(True)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": str(item["_key"])}}],
                "internal": "PRIVATE_MARKER",
            },
        )

    transport = httpx.MockTransport(mock)
    good = "http://127.0.0.1:8080/v1/chat/completions"
    with pytest.raises(PermissionError):
        d.run_local(items, good, "local", max_requests=2, transport=transport)
    with pytest.raises(ValueError):
        d.run_local(
            items, good, "local", confirmed=True, max_requests=1, transport=transport
        )
    for bad in (
        "http://example.org:80",
        "http://127.0.0.1.example.org:80",
        "http://user@127.0.0.1:80",
        "https://127.0.0.1:80",
        "http://0.0.0.0:80",
    ):
        with pytest.raises(ValueError):
            d.run_local(
                items,
                bad + "/v1/chat/completions",
                "local",
                confirmed=True,
                max_requests=2,
                transport=transport,
            )
    assert not seen
    results = d.run_local(
        items, good, "local", confirmed=True, max_requests=2, transport=transport
    )
    assert [r["score"] for r in results] == [1.0, 1.0]
    assert "PRIVATE_MARKER" not in json.dumps(results) and "prompt" not in json.dumps(
        results
    )


def test_redirect_stops_without_retry(enabled):
    attempts = []

    def redirect(request):
        attempts.append(1)
        return httpx.Response(307, headers={"location": "https://example.org/"})

    results = d.run_local(
        [d.generate("logic", 1)] * 2,
        "http://[::1]:8000/v1/chat/completions",
        "x",
        confirmed=True,
        max_requests=2,
        transport=httpx.MockTransport(redirect),
    )
    assert len(attempts) == 1 and results[0]["score"] is None


def test_adaptive_schedule_uses_results_within_budget(enabled):
    items = [d.generate("math", 9, k) for k in range(1, 6)]
    expected = {x["prompt"]: str(x["_key"]) for x in items}

    def respond(request):
        answer = expected[json.loads(request.content)["messages"][0]["content"]]
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    options = {
        "confirmed": True,
        "max_requests": 3,
        "transport": httpx.MockTransport(respond),
        "adaptive": True,
    }
    url = "http://127.0.0.1:8000/v1/chat/completions"
    assert [r["difficulty"] for r in d.run_local(items, url, "offline", **options)] == [
        2,
        3,
        4,
    ]
    with pytest.raises(ValueError):
        d.run_local(
            [d.generate("math", 9, split="acceptance")], url, "offline", **options
        )
