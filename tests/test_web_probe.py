"""Local, authenticated probes only. Never contact a model or the user's browser."""

import secrets
import threading
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from test_dubias_fixture import SAMPLES

from amo import dubias, web_chat, web_probe
from amo.api import create_app
from amo.storage import Store, dump


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(web_probe, "browser", lambda: {"channel": "fake"})
    monkeypatch.setattr(web_probe, "find_spec", lambda name: object())
    return Store()


def spec(**opts):
    return {
        "site": "compatible",
        "mode": "digital",
        "url": "https://example.test/chat",
        "model": "Demo 1",
        "request_id": secrets.token_hex(16),
        "confirmed": True,
    } | opts


@pytest.mark.parametrize(
    "url",
    [
        "file:///test",
        "data:text/html,ok",
        "https://",
        "http://127.0.0.1:18765/",
        "http://localhost:18765/",
        "https://host.test/?key=x",
        "https://a.test/#profile",
        "https://test@host.test/",
        "https://h.test/\nx",
        "https://example.test:99999/",
        "https://example.test\\path",
        "https://%20.test",
    ],
)
def test_invalid_url(url):
    with pytest.raises(ValueError):
        web_probe.target(url, 18765)


def test_custom_url():
    assert (
        web_probe.target("http://127.0.0.1:3000/c/new", 18765)[1]
        == "http://127.0.0.1:3000/"
    )
    assert web_probe.target("https://中文.test/空白", 18765)[0].endswith(
        "/%E7%A9%BA%E7%99%BD"
    )


def test_consent_auth_and_cancel(monkeypatch, store):
    sent = []
    done = threading.Event()

    def blocked(profile, launch, address, origin, job, stop, update):
        sent.append(1)
        stop.wait(8)
        done.set()
        return {}

    monkeypatch.setattr(web_probe, "_drive", blocked)
    body = spec()
    path = "/api/probes/web"
    with TestClient(
        create_app(store, 18765), base_url="http://127.0.0.1:18765"
    ) as client:
        assert client.get(path).status_code == 401
        assert client.post(path + "/run", json=body).status_code == 401
        token = client.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        client.headers["authorization"] = "Bearer " + token
        for wrong in [
            {"confirmed": False},
            {"mode": "unknown"},
            {"prompt": "custom"},
            {"model": ""},
            {"url": "https://a.test/?q=private"},
        ]:
            assert client.post(path + "/run", json=body | wrong).status_code == 422
        assert not sent
        for _ in range(2):
            assert (
                client.post(path + "/run", json=body).json()["job"]["id"]
                == body["request_id"]
            )
        assert client.post(path + "/run", json=spec()).status_code == 409
        assert (
            client.post(path + "/run", json=body | {"model": "wrong"}).status_code
            == 409
        )
        assert (
            client.post(path + "/stop", json={"job_id": body["request_id"]}).status_code
            == 200
        )
        assert done.wait(4)
    assert sent == [1]
    with pytest.raises(RuntimeError):
        web_probe.WebProbes(store, 18765).start(**body)


@pytest.fixture
def worker(store, monkeypatch):
    pages = []

    class Page:
        url = "https://example.test/chat"

        def new_page(self):
            pages.append(self)
            return Page()

        def route(self, pattern, guard):
            pass

        def goto(self, *a, **kw):
            pass

        def close(self):
            pass

        def is_closed(self):
            return False

    @contextmanager
    def session(*a):
        yield Page()

    monkeypatch.setattr(web_probe, "session", session)
    worker = web_probe.WebProbes(store, 18765)
    worker.pages = pages
    return worker


def test_read_then_score_actual_bank(worker, monkeypatch):
    monkeypatch.setattr(web_chat, "models", lambda *a: ["Demo 1", "Demo 2", "Demo 1"])
    worker.start(**spec(mode="models", model=""))
    worker.worker.join(5)
    previous = worker.snapshot()["job"]
    assert previous["models"] == ["Demo 1", "Demo 2"] and previous["calls"] == 0
    rows = [
        {"prompt": f"PRIVATE_{i}", "count": n} for i, n in enumerate([322, 303, 312])
    ]
    monkeypatch.setattr(dubias, "challenges", lambda: rows)
    received = []

    def ask(page, site, model, prompt, cancelled, report):
        assert not cancelled()
        report("sending")
        received.append(prompt)
        report("receiving")
        return SAMPLES[len(received) - 1]

    monkeypatch.setattr(web_chat, "ask", ask)
    worker.start(**spec())
    worker.worker.join(12)
    job = worker.snapshot()["job"]
    assert received == [r["prompt"] for r in rows]
    assert job["status"] == "complete" and len(worker.pages) == 4
    assert job["calls"] == job["completed"] == 3
    assert job["result"]["ranking"][0]["model"] == "gpt-6.3-astra"
    with worker.store.db() as db:
        rows = db.execute(
            "SELECT state FROM cursors WHERE id GLOB 'webcheck:*'"
        ).fetchall()
    assert len(rows) == 2
    assert not any(
        secret in dump(job) + str([t[0] for t in rows])
        for secret in [*SAMPLES, "PRIVATE_"]
    )
    assert all("example.test" not in state[0] for state in rows)


def test_fail_closed_on_navigation_or_ambiguous_send(worker, monkeypatch):
    def mismatch(page, site, model, prompt, cancelled, report):
        page.url = "https://another.test"
        report("sending")
        pytest.fail("navigation must stop before sending")

    monkeypatch.setattr(web_chat, "ask", mismatch)
    worker.start(**spec())
    worker.worker.join(8)
    job = worker.snapshot()["job"]
    assert job["error"] == "origin" and job["calls"] == 0

    def bad(page, site, model, prompt, cancelled, report):
        report("sending")
        raise RuntimeError("PRIVATE_PAGE")

    monkeypatch.setattr(web_chat, "ask", bad)
    worker.start(**spec())
    worker.worker.join(8)
    job = worker.snapshot()["job"]
    assert job["error"] == "failed" and job["calls"] == 1 and len(worker.pages) == 2
    assert "PRIVATE_PAGE" not in dump(job)
