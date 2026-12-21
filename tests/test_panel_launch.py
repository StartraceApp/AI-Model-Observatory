"""Exercise the local launcher against a disposable dashboard and browser."""

import sys
from urllib.parse import urlsplit

import pytest
from test_web_probe_flow import dashboard

from amo import cli, setup_options, web_probe
from amo.api import WEB
from amo.storage import Store

pw = pytest.importorskip("playwright.sync_api")


@pytest.mark.skipif(
    not (WEB / "index.html").is_file() or not web_probe.browser(),
    reason="needs built UI and an installed Chromium browser",
)
def test_local_panel_launch_and_reconnect(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv("AMO_RECEIPT_CLI", raising=False)
    store = Store()

    def sessions():
        with store.db() as db:
            return db.execute("SELECT count(*) FROM sessions").fetchone()[0]

    with dashboard(store) as base, pw.sync_playwright() as p:
        monkeypatch.setattr(cli, "URL", base)
        monkeypatch.setattr(cli, "PORT", urlsplit(base).port)
        browser = p.chromium.launch(
            **web_probe.browser(), headless=True, chromium_sandbox=True
        )
        try:
            profile = browser.new_context(locale="zh-CN", service_workers="block")
            profile.set_default_timeout(15000)
            reply = profile.new_page()
            link = base + "/#reply/" + "a" * 32
            reply.goto(link)
            reply.locator("input[name=code]").wait_for()
            assert sessions() == 0

            def launch(*, review_hooks=False):
                page = profile.new_page()
                if review_hooks:
                    monkeypatch.setattr(
                        setup_options,
                        "_state",
                        lambda _: {
                            "windows": True,
                            "supported": True,
                            "supervised": True,
                            "hook": "installed",
                            "terminal": "installed",
                            "receipts": "absent",
                            "notifications": "installed",
                            "startup": "installed",
                            "connection": "unattached",
                        },
                    )

                def navigate(url, *args, **kwargs):
                    parsed = urlsplit(url)
                    if parsed.scheme != "file" or parsed.query or parsed.fragment:
                        pytest.fail("Expected a local launcher file without parameters")
                    page.goto(url, wait_until="commit")
                    return True

                monkeypatch.setattr(cli.webbrowser, "open", navigate)
                assert cli.open_panel(store, review_hooks=review_hooks) is True
                assert not any(store.root.glob("panel-*"))
                with store.db() as db:
                    assert db.execute("SELECT count(*) FROM pairing").fetchone()[0] == 0
                if review_hooks:
                    page.get_by_role("dialog").wait_for()
                    page.get_by_text("AMO · 回复指标", exact=True).wait_for()
                    page.get_by_text("AMO · 终稿回执", exact=True).wait_for()
                else:
                    page.get_by_role("heading", name="监控概览", exact=True).wait_for()
                # Keep all session material inside the disposable browser.
                assert page.evaluate(
                    """async base => {
                        if (location.origin !== base || location.pathname !== "/" ||
                            location.search || !["", "#codex-monitor", "#analysis-settings?section=system"].includes(location.hash))
                            return false;
                        const token = localStorage.getItem("amo");
                        if (!token) return false;
                        const result = await fetch("/api/state", {
                            headers: {Authorization: "Bearer " + token}
                        });
                        return result.ok;
                    }""",
                    base,
                )
                assert sessions() == 1
                page.close()

            launch()
            # A tab opened from a reply before pairing must unlock in place.
            reply.get_by_role("heading", name="监控概览", exact=True).wait_for()
            assert reply.evaluate("link => location.href === link", link)
            reply.close()
            launch()
            launch(review_hooks=True)

            # No live tabs can clear stale storage between revocation and launch.
            monkeypatch.setattr(sys, "argv", ["amo", "revoke"])
            cli.main()
            assert sessions() == 0
            launch()

            # Visiting the bare URL in a different profile grants no access.
            other = browser.new_page(locale="zh-CN")
            other.goto(base)
            other.locator("input[name=code]").wait_for()
            assert sessions() == 1
        finally:
            browser.close()
