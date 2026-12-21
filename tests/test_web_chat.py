"""Browser fixtures for authorized web probes. No live site or model traffic."""

import os

import pytest

from amo import web_chat as web

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as playwright:
        kw = (
            {"executable_path": os.environ["AMO_BROWSER"]}
            if "AMO_BROWSER" in os.environ
            else {"channel": "msedge"}
            if os.name == "nt"
            else {}
        )
        try:
            browser = playwright.chromium.launch(headless=True, **kw)
        except pw.Error as exc:
            if "not found" in str(exc) or "doesn't exist" in str(exc):
                pytest.skip("Local Chromium test browser unavailable")
            raise
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def page(browser):
    page = browser.new_page()
    page.route(
        "**/*",
        lambda route: route.fulfill(content_type="text/html", body="<html></html>"),
    )
    page.goto("https://chat.example.invalid/")
    try:
        yield page
    finally:
        page.close()


PROMPT = "选择 5 个数字 · Choose five numbers."
MODEL = "demo-6.3 (Low)"
ANSWER = "2 4 6 8 10"

COMPATIBLE = """
<div id="log"></div>
<select id="model-select"><option>demo-6.2</option><option>demo-6.3 (Low)</option></select>
<textarea id="chat-input"></textarea>
<button id="send-message-button">Send</button>
<script>
let clicks = 0;
document.querySelector('button').onclick = () => {
    clicks++;
    document.getElementById('log').innerHTML =
        '<div data-message-author-role="user"></div>' +
        '<div data-message-author-role="assistant" data-complete="false">2</div>';
    document.querySelector('[data-message-author-role=user]').textContent =
        document.querySelector('textarea').value;
    const a = document.querySelector('[data-message-author-role=assistant]');
    setTimeout(() => {
        a.innerText = '2 4 6 8 10';
        a.dataset.complete = 'true';
    }, 320);
};
</script>
"""

OPENWEBUI = """
<button id="model-selector-model-button" onclick="choices.hidden=false">demo-6.2</button>
<div id="choices" hidden>
  <input id="model-search-input">
  <div id="model-selector-list">
    <div role="option" data-value="demo-6.3" onclick="
      document.getElementById('model-selector-model-button').innerText='demo-6.3 (Low)';
      choices.hidden=true">
      <div class="line-clamp-1">demo-6.3 (Low)</div>
      <span>32B</span>
    </div>
  </div>
</div>
<div id="message-input-container">
  <div id="chat-input" contenteditable="true" style="min-height:40px"></div>
  <button id="send-message-button">Send</button>
</div>
<div id="log"></div>
<script>
let clicks = 0;
document.getElementById('send-message-button').onclick = () => {
    clicks++;
    document.getElementById('log').innerHTML =
        '<div class="user-message"><div class="markdown-prose"></div></div>' +
        '<div id="message-reply"><div id="response-content-container">2</div>' +
        '<div class="buttons"></div></div>';
    document.querySelector('.markdown-prose').textContent =
        document.getElementById('chat-input').innerText;
    setTimeout(() => {
        document.getElementById('response-content-container').innerText='2 4 6 8 10';
        document.querySelector('.buttons').innerHTML='<button aria-label="Copy">copy</button>';
    }, 330);
};
</script>
"""

LIBRECHAT = """
<button data-testid="model-selector-button" onclick="choices.hidden=false">demo-6.2</button>
<div id="choices" hidden>
  <input id="model-search">
  <div role="listbox">
    <div role="option" onclick="
      document.querySelector('button').innerText='demo-6.3 (Low)';
      choices.hidden=true">
      <span data-overflow-target="">demo-6.3 (Low)</span>
    </div>
  </div>
</div>
<textarea id="prompt-textarea" data-testid="text-input"></textarea>
<button data-testid="send-button">Send</button>
<div id="log"></div>
<script>
let clicks = 0;
document.querySelector('[data-testid=send-button]').onclick = () => {
    clicks++;
    document.getElementById('log').innerHTML =
        '<div class="message-render"><div class="user-turn"><div data-testid="message-body"></div></div></div>' +
        '<div class="message-render"><div class="agent-turn"><div data-testid="message-body">2</div>' +
        '<div><button aria-label="Copy to clipboard">copy</button></div></div></div>' +
        '<button data-testid="stop-generation-button">stop</button>';
    document.querySelector('.user-turn div').textContent=document.querySelector('textarea').value;
    setTimeout(() => {
        document.querySelector('.agent-turn div').innerText='2 4 6 8 10';
        document.querySelector('[data-testid=stop-generation-button]').remove();
    }, 330);
};
</script>
"""


def _active():
    return False


@pytest.mark.parametrize(
    ("site", "html"),
    [("openwebui", OPENWEBUI), ("librechat", LIBRECHAT), ("compatible", COMPATIBLE)],
)
def test_discover_and_select_then_send_once_wait_for_final_answer(page, site, html):
    page.set_content(html)
    states = []
    names = web.models(page, site, _active, states.append)
    assert names == ["demo-6.2", MODEL]
    assert states == ["selecting"] and page.evaluate("clicks") == 0
    page.goto("https://chat.example.invalid/new")
    page.set_content(html)
    states.clear()
    assert web.ask(page, site, MODEL, PROMPT, _active, states.append) == ANSWER
    assert page.evaluate("clicks") == 1
    assert states == ["selecting", "sending", "receiving"]


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ('<div data-message-author-role="assistant">PREVIOUS</div>', "not_blank"),
        (
            '<button aria-label="Web Search" aria-pressed="true">Search</button>',
            "tools",
        ),
        ("<textarea id='chat-input'></textarea>", "controls"),
        (
            "<script>document.querySelector('textarea').value='DRAFT'</script>",
            "not_blank",
        ),
        (
            "<script>document.querySelector('select').add(new Option('demo-6.3 (Low)'))</script>",
            "model",
        ),
    ],
)
def test_never_send_to_unverified_composer(page, extra, error):
    page.set_content(COMPATIBLE + extra)
    with pytest.raises(web.ChatError, match=f"^{error}$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, lambda x: None)
    assert page.evaluate("clicks") == 0


def test_login_wait_with_user_interaction(page):
    page.set_content('<input type="password"/>')
    states = []

    def report(stage):
        states.append(stage)
        if stage == "login":
            page.set_content(COMPATIBLE)

    assert MODEL in web.models(page, "compatible", _active, report)
    assert states == ["login", "selecting"]


def test_missing_model_or_wrong_input_does_not_send(page, monkeypatch):
    page.set_content(COMPATIBLE)
    with pytest.raises(web.ChatError, match="^model$"):
        web.ask(page, "compatible", "demo", PROMPT, _active, lambda x: None)
    assert page.evaluate("clicks") == 0
    monkeypatch.setattr(web, "_READY", 0.05)
    page.set_content("<form><textarea></textarea><button>Send</button></form>")
    with pytest.raises(web.ChatError, match="^controls$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, lambda x: None)
    assert page.locator("textarea").input_value() == ""


@pytest.mark.parametrize(("phase", "sent"), [("sending", 0), ("receiving", 1)])
def test_cancel_no_resubmission(page, phase, sent):
    page.set_content(COMPATIBLE)
    states = []
    with pytest.raises(web.ChatError, match="^cancelled$"):
        web.ask(
            page, "compatible", MODEL, PROMPT, lambda: phase in states, states.append
        )
    assert page.evaluate("clicks") == sent


def test_changed_origin_blocks_submission(page):
    page.set_content(COMPATIBLE)

    def report(step):
        if step == "sending":
            page.goto("https://other.example.invalid/")

    with pytest.raises(web.ChatError, match="^origin$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, report)


def test_model_switch_aborts_even_after_fill(page):
    page.set_content(COMPATIBLE)

    def report(stage):
        if stage == "sending":
            page.locator("select").select_option(index=0)

    with pytest.raises(web.ChatError, match="^model$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, report)
    assert page.evaluate("clicks") == 0


def test_error_reply_is_not_accepted_or_retried(page):
    page.set_content(COMPATIBLE.replace(ANSWER, "Request denied"))
    with pytest.raises(web.ChatError, match="^invalid$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, lambda x: None)
    assert page.evaluate("clicks") == 1


def test_more_than_one_assistant_reply_is_ambiguous(page):
    page.set_content(
        COMPATIBLE.replace(
            "clicks++;",
            """clicks++; setTimeout(() => document.getElementById('log')
           .insertAdjacentHTML('beforeend', '<div data-message-author-role="assistant">2</div>'), 80);""",
        )
    )
    with pytest.raises(web.ChatError, match="^not_blank$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, lambda x: None)
    assert page.evaluate("clicks") == 1


def test_incomplete_stream_and_wrong_question_never_deliver_answers(page, monkeypatch):
    monkeypatch.setattr(web, "_RESPONSE", 0.65)
    page.set_content(
        COMPATIBLE.replace(
            "a.dataset.complete = 'true'", "a.dataset.complete = 'false'"
        )
    )
    with pytest.raises(web.ChatError, match="^timeout$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, lambda x: None)
    assert page.evaluate("clicks") == 1
    page.goto("https://chat.example.invalid/new")
    page.set_content(
        COMPATIBLE.replace("document.querySelector('textarea').value", "'OTHER'")
    )
    with pytest.raises(web.ChatError, match="^invalid$"):
        web.ask(page, "compatible", MODEL, PROMPT, _active, lambda x: None)
    assert page.evaluate("clicks") == 1
