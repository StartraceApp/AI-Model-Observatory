import { expect, test, type WebSocketRoute } from "@playwright/test";
import { startLocalService } from "./local-service";

test("the local dashboard distinguishes a silent socket, an offline service and an expired pairing", async ({
  page,
  request,
}) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  const unexpected: string[] = [];
  let state = "ok",
    reads = 0,
    opens = 0;
  let socket: WebSocketRoute | undefined;
  let blocked = true;
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    await page.clock.install();
    await page.route("**/*", async (route) => {
      const req = route.request();
      const { origin, pathname } = new URL(req.url());
      if (
        origin !== url ||
        pathname === "/unexpected" ||
        (req.method() !== "GET" && pathname !== "/api/pair")
      ) {
        unexpected.push(pathname);
        return route.abort();
      }
      if (pathname === "/api/setup/options")
        return route.fulfill({ json: { windows: false, supported: false } });
      if (pathname === "/api/state") {
        reads++;
        if (state === "offline") return route.abort();
        if (state === "redirect")
          return route.fulfill({
            status: 302,
            headers: { location: "/unexpected" },
          });
      }
      await route.continue();
    });
    await page.routeWebSocket("**/api/live", (channel) => {
      channel.onMessage(() => {
        opens++;
        if (blocked) return channel.close({ code: 1008 });
        socket = channel;
        channel.send('{"changed":true}');
      });
    });
    await page.goto(url + "/#analysis-settings");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const banner = page.locator(".panel-connection");
    const checkbox = page.getByRole("checkbox", {
      name: "启用 Codex 后台监控",
      exact: true,
    });

    // A rejected socket alone is not evidence of expired pairing.
    await expect(banner).toContainText("每 5 秒刷新");
    await expect(checkbox).toBeEnabled();
    const before = reads;
    await page.clock.fastForward(5100);
    await expect.poll(() => reads).toBeGreaterThan(before);

    state = "offline";
    await page.clock.fastForward(5100);
    await expect(banner).toContainText("Start.cmd");
    await expect(checkbox).toBeDisabled();
    state = "redirect";
    const offline = reads;
    await banner.getByRole("button").click();
    await expect.poll(() => reads).toBeGreaterThan(offline);
    await expect(banner).toContainText("Start.cmd");

    state = "ok";
    blocked = false;
    await page.clock.fastForward(5100);
    await expect(banner).toHaveCount(0);
    await expect(checkbox).toBeEnabled();
    await expect.poll(() => !!socket).toBe(true);
    const after = reads;
    socket!.send('{"changed":true}');
    await expect.poll(() => reads).toBeGreaterThan(after);

    // A heartbeat keeps a quiet stream alive. A stalled one must recover.
    const active = opens;
    await page.clock.fastForward(21000);
    socket!.send('{"changed":false}');
    // Wait for the event before advancing the clock again.
    socket!.send('{"changed":true}');
    await expect.poll(() => reads).toBeGreaterThan(after + 1);
    await page.clock.fastForward(21000);
    expect(opens).toBe(active);
    blocked = true;
    await page.clock.fastForward(16000);
    await expect(banner).toContainText("每 5 秒刷新");
    await expect(checkbox).toBeEnabled();

    // Revoke only the temporary test profile. HTTP must confirm expiry.
    run("revoke");
    await page.clock.fastForward(5100);
    await expect(page.locator("main.login")).toContainText("Start.cmd");
    await expect(page.locator("input[name=code]")).toBeVisible();
    expect(
      await page.evaluate(() => localStorage.getItem("amo") === null),
    ).toBe(true);
    expect(unexpected).toEqual([]);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});
