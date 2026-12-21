"""Browser to dashboard to independent browser, with both transports kept local."""

import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import uvicorn
from test_dubias_fixture import SAMPLES

from amo import background, dubias, probe_transport, web_probe
from amo.api import WEB, create_app
from amo.storage import Store

pw = pytest.importorskip("playwright.sync_api")

FORM = """<!doctype html><meta charset="utf-8">
<select id="model-select"><option>Wrong</option><option>Demo</option></select>
<textarea id="chat-input"></textarea><button id="send-message-button">Send</button>
<script>
document.querySelector("button").onclick = async () => {
  let question = document.querySelector("textarea").value;
  const create = role => {
    let node = document.body.appendChild(document.createElement("p"));
    node.dataset.messageAuthorRole = role;
    return node;
  };
  create("user").innerText=question;
  const reply=create("assistant");
  reply.dataset.streaming='true';
  reply.innerText='1 2 3 4 5';
  const r=await fetch('/answer', {method:'POST',body:JSON.stringify({
    model: document.querySelector("select").value, question
  })});
  const answer=await r.text();
  setTimeout(()=> {reply.innerText=answer; reply.dataset.streaming='false';},250);
};
</script>"""


@contextmanager
def website(queries):
    class Chat(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200 if self.path == "/new" else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/new":
                self.wfile.write(FORM.encode())

        def do_POST(self):
            assert self.path == "/answer"
            queries.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(SAMPLES[len(queries) - 1].encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Chat) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/new"
        finally:
            server.shutdown()
            thread.join(timeout=5)


@contextmanager
def dashboard(store):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(create_app(store, port), access_log=False, log_level="error")
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(150):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.mark.skipif(
    not (WEB / "index.html").is_file() or not web_probe.browser(),
    reason="needs built UI and an installed Chromium browser",
)
def test_both_channels_in_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "test"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    store = Store()
    with store.db(True) as db:
        background.configure(db, {"monitor_enabled": True})
    questions = [{"count": n, "prompt": f"Give {n} integers"} for n in (322, 303, 312)]
    monkeypatch.setattr(dubias, "challenges", lambda: questions)
    monkeypatch.setattr(probe_transport, "executable", lambda **kwargs: "synthetic")
    monkeypatch.setattr(
        probe_transport, "_run", lambda *a, **kw: pytest.fail("real CLI forbidden")
    )
    commands = []

    @contextmanager
    def codex(model):
        def send(prompt):
            commands.append((model, prompt))
            return SAMPLES[len(commands) - 1], 5, 15

        yield send

    monkeypatch.setattr(probe_transport, "subscription", codex)
    launch = web_probe.session
    monkeypatch.setattr(
        web_probe, "session", lambda *args: launch(*args, headless=True)
    )
    queries = []
    with (
        website(queries) as target,
        dashboard(store) as base,
        pw.sync_playwright() as p,
    ):
        browser = p.chromium.launch(
            **web_probe.browser(), headless=True, chromium_sandbox=True
        )
        try:
            ui = browser.new_page()
            ui.set_default_timeout(16000)
            ui.goto(base)
            ui.locator("input[name=code]").fill(store.pairing())
            ui.get_by_role("button", name="连接观测台").click()
            ui.get_by_role("link", name="模型体检站").click()
            ui.get_by_role("button", name="数字指纹", exact=True).click()
            box = ui.locator(".web-probe")

            def button(name):
                return box.get_by_role("button", name=name, exact=True)

            def ranked():
                result = box.locator(".probe-ranking")
                pw.expect(result).to_contain_text("有效回答 3/3", timeout=45000)
                pw.expect(result.locator("li").first).to_contain_text("gpt-6.3-astra")
                return result.inner_text()

            pw.expect(button("本机 Codex")).to_have_attribute("aria-pressed", "true")
            box.locator("select#web-model-id").select_option("gpt-6.3-astra")
            button("开始检测").click()
            original = ranked()
            assert commands == [("gpt-6.3-astra", q["prompt"]) for q in questions]
            button("其他网站").click()
            box.locator("input[type=url]").fill(target)
            button("读取模型").click()
            box.locator("select#web-model-id").select_option("Demo", timeout=30000)
            assert not queries
            button("开始检测").click()
            assert ranked() == original
            assert queries == [
                {"model": "Demo", "question": q["prompt"]} for q in questions
            ]
            assert len(commands) == 3
        finally:
            browser.close()
