"""One fixed probe in an authorized, dedicated, initially empty chat page.

Use displayed controls only. Never inspect network traffic, account data, or
earlier messages. Missing controls, ambiguous choices and incomplete streams
fail closed. The caller owns the browser and the per-question navigation.
"""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlsplit


class ChatError(Exception):
    """A fixed public error code. Do not return Playwright diagnostics to clients."""


@dataclass(frozen=True)
class _Site:
    editor: str
    model: str
    send: str
    human: str
    reply: str
    history: str
    finished: str


_SITES = {
    "compatible": _Site(
        'textarea#chat-input, #chat-input[contenteditable=true], textarea#prompt-textarea, textarea[data-testid="text-input"]',
        'select#model-select, select[name="model"], select[data-testid="model-select"]',
        'button#send-message-button, button[data-testid="send-button"]',
        '[data-message-author-role="user"]',
        '[data-message-author-role="assistant"]',
        "[data-message-author-role]",
        '[data-complete=true], [data-streaming=false], [data-status="complete"]',
    ),
    # Open WebUI: ModelSelector/Selector.svelte and Messages/ResponseMessage.svelte.
    "openwebui": _Site(
        "textarea#chat-input, #chat-input[contenteditable=true]",
        "#model-selector-model-button",
        "button#send-message-button",
        ".user-message :is(.markdown-prose, .whitespace-pre-wrap)",
        "#response-content-container",
        ".user-message, #response-content-container, #response-message-model-name",
        'div[id^="message-"]:has(#response-content-container) .buttons button[aria-label]:not([disabled])',
    ),
    # LibreChat: Chat/Menus/Endpoints and packages/chat/components/messages.
    "librechat": _Site(
        'textarea#prompt-textarea, textarea[data-testid="text-input"]',
        'button[data-testid="model-selector-button"]',
        'button[data-testid="send-button"]',
        '.message-render .user-turn [data-testid="message-body"]',
        '.message-render .agent-turn [data-testid="message-body"]',
        ".message-render",
        '.message-render .agent-turn [data-testid="message-body"] ~ div button[aria-label]',
    ),
}
_STOP = (
    'button[data-testid="stop-generation-button"], button[aria-label="Stop"], '
    'button[aria-label="停止"], button[aria-label="停止生成"], #stop-message-button'
)
_ACTIVE = (
    '[data-tool-enabled="true"], [data-testid="message-attachments"], '
    "#message-input-container button[aria-pressed=true], "
    'button[aria-pressed=true]:is([aria-label*="search" i], [aria-label*="搜索"], '
    '[aria-label*="interpreter" i], [aria-label*="代码"], [aria-label*="tools" i]), '
    '[data-testid="tool-call-group-panel"], [data-testid="tool-call-block"], '
    '#message-input-container button:is([aria-label="Available Tools"], '
    '[aria-label="可用工具"], [aria-label="Available Skills"], [aria-label="可用技能"]), '
    '[data-testid="web-search-button"][data-state=on], [data-testid="code-interpreter-button"][data-state=on]'
)
_LOGIN = 'input[type="password"], input[autocomplete="username"], [data-testid="login-button"]'
_MENU_NAMES = {
    "openwebui": "#model-selector-list [role=option] .line-clamp-1",
    "librechat": ":is([role=listbox], [role=menu]) :is([role=option],[role=menuitem]) [data-overflow-target]",
}
_READY = 15
_RESPONSE = 120
_ACTION = 2500


def _clean(text):
    return " ".join(text.split())


def _labels(items):
    return list(dict.fromkeys(s for v in items if 0 < len(s := _clean(v)) <= 128))


class _Chat:
    def __init__(self, page, site, cancelled, report):
        if site not in _SITES:
            raise ChatError("unavailable")
        self.page = page
        self.site = site
        self.ui = _SITES[site]
        self.cancelled = cancelled
        self.report = report
        self.origin = self._origin()

    def _origin(self):
        if self.page.is_closed():
            raise ChatError("closed")
        url = urlsplit(self.page.url)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
        ):
            raise ChatError("origin")
        return url.scheme, url.netloc

    def check(self):
        if self.cancelled():
            raise ChatError("cancelled")
        if self._origin() != self.origin:
            raise ChatError("origin")

    def visible(self, css):
        return self.page.locator(f":is({css}):visible")

    def wait(self, fn, seconds, failure):
        end = monotonic() + seconds
        while True:
            self.check()
            value = fn()
            if value:
                return value
            if monotonic() >= end:
                raise ChatError(failure)
            self.page.wait_for_timeout(125)

    def settle(self):
        for _ in range(3):
            self.page.wait_for_timeout(115)
            self.check()

    def blank(self):
        self.check()
        if self.page.locator(self.ui.history).count() or self.visible(_STOP).count():
            raise ChatError("not_blank")
        if self.visible(_ACTIVE).count():
            raise ChatError("tools")

    def ready(self):
        self.editor = self.visible(self.ui.editor)
        self.trigger = self.visible(self.ui.model)
        login = False
        end = monotonic() + _READY
        while True:
            self.check()
            if self.editor.count() and self.trigger.count():
                if self.trigger.count() != 1 or self.editor.count() != 1:
                    raise ChatError("controls")
                if self.trigger.get_attribute("aria-busy", timeout=_ACTION) != "true":
                    break
            if not login and (
                self.visible(_LOGIN).count()
                or urlsplit(self.page.url).path.rstrip("/").rsplit("/", 1)[-1]
                in ("auth", "login", "signin", "sign-in")
            ):
                self.report("login")
                login = True
                end = monotonic() + 180
            if monotonic() >= end:
                raise ChatError("login" if login else "controls")
            self.page.wait_for_timeout(175)
        self.report("selecting")
        self.blank()
        if self.editor.evaluate(
            "e => !!(e.value || e.innerText || '').trim()", timeout=_ACTION
        ):
            raise ChatError("not_blank")

    def current(self):
        if self.trigger.count() != 1:
            return ""
        if self.site == "compatible":
            return _clean(
                self.trigger.evaluate(
                    "e => e.selectedOptions[0]?.label || ''", timeout=_ACTION
                )
            )
        return _clean(self.trigger.inner_text(timeout=_ACTION))

    def options(self):
        return self.visible(_MENU_NAMES[self.site])

    def choices(self):
        self.check()
        if self.site == "compatible":
            return self.trigger.locator("option:enabled:not([hidden])").evaluate_all(
                "opts => opts.filter(o=>o.value).map(o=>o.label)"
            )
        choices = [self.current()]
        self.trigger.click(timeout=_ACTION)
        if self.site == "openwebui":
            menu = self.visible("#model-selector-list")
            self.wait(lambda: self.options().count(), 5, "model")
            # This menu virtualizes its rows. Read each displayed viewport.
            for _ in range(40):
                self.check()
                choices.extend(self.options().all_inner_texts())
                if not menu.evaluate(
                    """e => {
                    const before = e.scrollTop;
                    e.scrollTop += e.clientHeight;
                    return e.scrollTop !== before;
                    }""",
                    timeout=_ACTION,
                ):
                    break
                self.page.wait_for_timeout(100)
        else:
            # LibreChat groups its options by endpoint. Hover to reveal a
            # submenu without choosing or changing any provider settings.
            endpoints = self.visible('[id^="endpoint-"][id$="-menu"][aria-haspopup]')
            self.wait(lambda: endpoints.count() or self.options().count(), 5, "model")
            choices.extend(self.options().all_inner_texts())
            for i in range(min(20, endpoints.count())):
                self.check()
                endpoints.nth(i).hover(timeout=_ACTION)
                self.settle()
                choices.extend(self.options().all_inner_texts())
        return choices

    def choose(self, model):
        if not model or len(model) > 128 or _clean(model) != model:
            raise ChatError("model")
        self.check()
        if self.site == "compatible":
            options = self.trigger.locator("option:enabled:not([hidden])")
            indices = options.evaluate_all(
                """(opts, name) => opts.filter(o => o.value &&
                o.label.trim().replace(/\\s+/g, ' ') === name).map(o=>o.index)""",
                model,
            )
            if len(indices) != 1 or self.trigger.get_attribute("multiple") is not None:
                raise ChatError("model")
            if self.current() != model:
                self.trigger.select_option(index=indices[0], timeout=_ACTION)
        elif self.current() != model:
            self.trigger.click(timeout=_ACTION)
            search = self.visible(
                "#model-search-input" if self.site == "openwebui" else "#model-search"
            )
            self.check()
            search.fill(model, timeout=_ACTION)
            self.settle()
            labels = self.options()
            exact = labels.and_(self.page.get_by_text(model, exact=True))
            self.wait(lambda: exact.count(), 6, "model")
            if exact.count() != 1:
                raise ChatError("model")
            self.check()
            exact.click(timeout=_ACTION)
        self.wait(lambda: self.current() == model, 5, "model")
        self.settle()

    def send(self, model, prompt):
        self.blank()
        if self.current() != model or not self.editor.is_editable(timeout=_ACTION):
            raise ChatError("model")
        if self.editor.evaluate(
            "e => !!(e.value || e.innerText || '').trim()", timeout=_ACTION
        ):
            raise ChatError("not_blank")
        self.editor.fill(prompt, timeout=_ACTION)
        button = self.visible(self.ui.send)
        self.wait(
            lambda: button.count() == 1 and button.is_enabled(timeout=_ACTION),
            4,
            "controls",
        )
        button.click(trial=True, timeout=_ACTION)
        self.blank()
        if self.current() != model:
            raise ChatError("model")
        if not self.editor.evaluate(
            """(e, value) => (e.value || e.innerText || '').trim()
                .replace(/\\s+/g,' ') === value""",
            _clean(prompt),
            timeout=_ACTION,
        ):
            raise ChatError("controls")
        self.report("sending")
        self.blank()
        if self.current() != model:
            raise ChatError("model")
        # Never retry a click: the site may have accepted it even on a timeout.
        button.click(timeout=700)
        self.report("receiving")

    def receive(self, prompt):
        human = self.visible(self.ui.human)
        reply = self.visible(self.ui.reply)
        active = self.visible(_STOP)
        finished = self.page.locator(self.ui.finished)
        if self.site == "compatible":
            finished = reply.and_(finished)

        def read():
            if human.count() > 1 or reply.count() > 1:
                raise ChatError("not_blank")
            if active.count() or not human.count() or not reply.count():
                return None
            if self.visible(_ACTIVE).count():
                raise ChatError("tools")
            if (
                not finished.count()
                or reply.and_(
                    self.page.locator(
                        "[data-streaming=true], [aria-busy=true], [data-complete=false]"
                    )
                ).count()
                or reply.locator(
                    ".submitting, .result-streaming, [data-streaming=true]"
                ).count()
            ):
                return None
            if not human.evaluate(
                "(e,text) => e.innerText.trim().replace(/\\s+/g,' ') === text",
                _clean(prompt),
                timeout=_ACTION,
            ):
                raise ChatError("invalid")
            self.check()
            answer = reply.inner_text(timeout=_ACTION).strip()
            if not answer or len(answer) > 65536:
                raise ChatError("invalid")
            return answer

        # An early copy button is not on its own sufficient evidence that a
        # stream has finished. Recheck explicit completion, prompt and content.
        deadline = monotonic() + _RESPONSE
        while monotonic() < deadline:
            answer = self.wait(read, deadline - monotonic(), "timeout")
            self.settle()
            if answer == read():
                if len(re.findall(r"\d+", answer)) < 3:
                    raise ChatError("invalid")
                return answer
        raise ChatError("timeout")


@contextmanager
def _session(page, site, cancelled, report):
    from playwright.sync_api import Error

    try:
        chat = _Chat(page, site, cancelled, report)
        chat.ready()
        yield chat
        chat.check()
    except Error:
        if cancelled():
            raise ChatError("cancelled") from None
        raise ChatError("closed" if page.is_closed() else "controls") from None


def models(page, site, cancelled, report) -> list[str]:
    with _session(page, site, cancelled, report) as chat:
        names = _labels(chat.choices())
        if not names:
            raise ChatError("model")
        return names[:500]


def ask(page, site, model, prompt, cancelled, report) -> str:
    with _session(page, site, cancelled, report) as chat:
        chat.choose(model)
        chat.send(model, prompt)
        return chat.receive(prompt)
