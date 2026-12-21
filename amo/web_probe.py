"""On-demand digital probes in a separate browser profile for each chat origin."""

import os
import re
import shutil
import sys
import threading
from contextlib import contextmanager, suppress
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import probes
from .storage import dump, now

SITES = {"openwebui", "librechat", "compatible"}
ISSUES = {
    "cancelled",
    "login",
    "model",
    "not_blank",
    "controls",
    "timeout",
    "invalid",
    "tools",
    "unavailable",
    "origin",
    "closed",
    "browser",
    "failed",
    "bank_unavailable",
}


def target(value, dashboard_port):
    """Accept an explicit new-chat address. Never accept embedded credentials."""
    if not 1 <= len(value) <= 512 or re.search(r"[\\?#\s\x00-\x1f\x7f]", value):
        raise ValueError()
    try:
        parts = urlsplit(value)
        url = httpx.URL(value)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or "@" in parts.netloc
            or "%" in parts.netloc
            or not url.raw_host
            or url.userinfo
            or parts.port == 0
            or (
                url.host.lower().rstrip(".") in {"localhost", "127.0.0.1", "::1"}
                and url.port == dashboard_port
            )
        ):
            raise ValueError()
    except (httpx.InvalidURL, UnicodeError):
        raise ValueError() from None
    return str(url), str(url.copy_with(path="/"))


def browser():
    if sys.platform == "win32":
        for folder in (
            "Microsoft/Edge/Application/msedge.exe",
            "Google/Chrome/Application/chrome.exe",
        ):
            for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
                if os.getenv(key) and (Path(os.environ[key]) / folder).is_file():
                    return {"executable_path": str(Path(os.environ[key]) / folder)}
    elif sys.platform == "darwin":
        for family, name in (("msedge", "Microsoft Edge"), ("chrome", "Google Chrome")):
            if Path(f"/Applications/{name}.app").is_dir():
                return {"channel": family}
    else:
        for name in ("microsoft-edge", "google-chrome", "chromium"):
            if path := shutil.which(name):
                return {"executable_path": path}
    return None


@contextmanager
def session(profile, launch, *, headless=False):
    # First run creates an independent, visible window for interactive login.
    # Never attach to an existing browser or read its cookies or storage.
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            profile,
            **launch,
            headless=headless,
            accept_downloads=False,
            chromium_sandbox=True,
            service_workers="block",
            timeout=25000,
            args=["--disk-cache-size=16777216"],
        )
        try:
            context.set_default_timeout(4000)
            yield context
        finally:
            with suppress(Exception):
                context.close()


def _visit(page, address, origin, stopped):
    from .web_chat import ChatError

    def same_origin(url):
        try:
            u = httpx.URL(url)
            return (
                not u.userinfo
                and str(u.copy_with(path="/", query=None, fragment=None)) == origin
            )
        except (httpx.InvalidURL, ValueError):
            return False

    blocked = False

    def guard(route):
        nonlocal blocked
        req = route.request
        if (
            req.is_navigation_request()
            and req.frame == page.main_frame
            and not same_origin(req.url)
        ):
            blocked = True
            route.abort()
        else:
            route.continue_()

    def cancelled():
        if stopped.is_set():
            return True
        if page.is_closed():
            raise ChatError("closed")
        if blocked or not same_origin(page.url):
            raise ChatError("origin")
        return False

    page.route("**/*", guard)
    try:
        response = page.goto(address, wait_until="domcontentloaded", timeout=25000)
    except Exception:
        if blocked:
            raise ChatError("origin") from None
        raise
    if cancelled():
        raise ChatError("cancelled")
    if response and response.status >= 400:
        raise ChatError("login" if response.status in (401, 403) else "unavailable")
    return cancelled


def _drive(profile, launch, address, origin, job, stop, update):
    from .web_chat import ChatError, ask, models

    index = 0
    with session(profile, launch) as context:

        def interact(prompt=None):
            nonlocal index
            if stop.is_set():
                raise ChatError("cancelled")
            update(stage="opening")
            page = context.new_page()
            cancelled = _visit(page, address, origin, stop)
            sent = False

            def report(stage):
                nonlocal sent
                if cancelled():
                    raise ChatError("cancelled")
                if stage == "sending":
                    if sent or not prompt or index >= 3:
                        raise ChatError("invalid")
                    sent = True
                    update(stage=stage, calls=index + 1)
                else:
                    update(stage=stage)

            if prompt is None:
                names = models(page, job["site"], cancelled, report)
                if cancelled():
                    raise ChatError("cancelled")
                choices = list(
                    dict.fromkeys(
                        n.strip()
                        for n in names
                        if isinstance(n, str)
                        and 1 <= len(n.strip()) <= 120
                        and not re.search(r"[\x00-\x1f\x7f]", n)
                    )
                )[:300]
                if not choices:
                    raise ChatError("model")
                return choices
            answer = ask(page, job["site"], job["model"], prompt, cancelled, report)
            if cancelled():
                raise ChatError("cancelled")
            if (
                not sent
                or not isinstance(answer, str)
                or not 1 <= len(answer.strip()) <= 65536
            ):
                raise ChatError("invalid")
            index += 1
            update(completed=index, stage="scoring" if index == 3 else "opening")
            page.close()
            return answer, 0

        if job["mode"] == "models":
            return {"models": interact()}
        # Reuse exactly the same challenge generation, checks and scoring as Codex.
        # Only the answer to this probe can reach the local scorer.
        sdk = probes._detector()
        result, _ = probes.digital_probe(sdk, interact)
        result["revision"] = sdk.info()["revision"]
        return {"result": result}


class WebProbes:
    """One confirmed action at a time. Answer text is never put into job state."""

    def __init__(self, store, port):
        self.store = store
        self.port = port
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.job = None
        self.worker = None

    def snapshot(self):
        with self.lock:
            reason = None
            if not find_spec("playwright"):
                reason = "unavailable"
            elif not browser():
                reason = "browser"
            return {"ready": reason is None, "reason": reason, "job": self.job}

    def start(self, *, mode, site, url, model, confirmed, request_id):
        address, origin = target(url, self.port)
        model = model.strip()
        if (
            confirmed is not True
            or site not in SITES
            or mode not in ("digital", "models")
            or not re.fullmatch("[0-9a-f]{32}", request_id)
            or (mode == "digital" and not model)
            or len(model) > 120
            or re.search(r"[\x00-\x1f\x7f]", model)
        ):
            raise ValueError()
        spec = {
            "id": request_id,
            "site": site,
            "url": url,
            "model": model,
            "mode": mode,
        }
        with self.lock:
            if self.job and self.job["id"] == request_id:
                if any(self.job[k] != v for k, v in spec.items()):
                    raise RuntimeError()
                return self.snapshot()
            if self.job and self.job["status"] == "running":
                raise RuntimeError()
            if not self.snapshot()["ready"]:
                raise RuntimeError()
            # A lost response or a service restart cannot spend the same consent twice.
            # Only the local salted request identifier and time are persisted.
            with self.store.db(True) as db:
                key = "webcheck:" + self.store.key("web-run", request_id)
                if not db.execute(
                    "INSERT OR IGNORE INTO cursors(id,state) VALUES(?,?)",
                    (key, dump({"updated": now()})),
                ).rowcount:
                    raise RuntimeError()
            self.job = spec | {
                "status": "running",
                "stage": "opening",
                "calls": 0,
                "completed": 0,
                "models": [],
                "result": None,
                "error": None,
            }
            self.stop = threading.Event()
            self.worker = threading.Thread(
                target=self._run,
                args=(address, origin),
                name="startrace-web",
                daemon=True,
            )
            self.worker.start()
            return self.snapshot()

    def _run(self, address, origin):
        def update(**data):
            with self.lock:
                self.job = self.job | data

        result = {}
        error = None
        try:
            profile = (
                self.store.root / "web-profiles" / self.store.key("web-origin", origin)
            )
            result = _drive(
                profile, browser(), address, origin, self.job, self.stop, update
            )
        except Exception as exc:  # noqa: BLE001 - last boundary for untrusted browser diagnostics
            # Automation errors can contain a URL, DOM excerpts or account details.
            # Only allow known error codes through to the dashboard.
            code = str(exc)
            error = code if code in ISSUES else "failed"
            if isinstance(exc, ImportError):
                error = "unavailable"
            elif type(exc).__name__ == "TimeoutError":
                error = "timeout"
            elif type(exc).__name__ == "TargetClosedError":
                error = "closed"
            elif isinstance(exc, ValueError):
                error = "bank_unavailable"
        with self.lock:
            if self.stop.is_set() or error == "cancelled":
                update(status="cancelled", error="cancelled")
            elif error:
                update(status="failed", error=error)
            else:
                update(status="complete", stage="done", **result)

    def cancel(self, job_id):
        with self.lock:
            if not self.job or self.job["id"] != job_id:
                raise ValueError()
            if self.job["status"] == "running":
                self.stop.set()
            return self.snapshot()

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=3)
