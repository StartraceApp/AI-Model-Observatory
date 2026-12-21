import { expect, test } from "@playwright/test";
import { startLocalService } from "./local-service";

test("one click connects monitoring once and keeps individual controls independent", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  let setup = {
    windows: true,
    supported: true,
    supervised: true,
    startup: "absent",
    notifications: "absent",
    receipts: "absent",
    hook: "absent",
    terminal: "absent",
    connection: "unattached",
    auto_retest: false,
  };
  const submitted: unknown[] = [];
  let checks = 0;
  const reviewResults = [
    { hook: "trusted", terminal: "modified", footer: "none" },
    { hook: "trusted", terminal: "trusted", footer: "seen" },
    {
      hook: "unknown",
      terminal: "unknown",
      footer: "missing",
      reasons: { hook: "other_events", terminal: "other_events" },
    },
    {
      hook: "unknown",
      terminal: "unknown",
      footer: "paused",
      reasons: { hook: "other_location", terminal: "no_record" },
    },
    { hook: "trusted", terminal: "unknown" },
    { hook: "trusted", terminal: "disabled" },
    { hook: "trusted", terminal: "missing" },
    { hook: "trusted", terminal: "trusted", footer: "missing" },
  ];
  let individual = 0;
  const patches: unknown[] = [];
  const blocked: string[] = [];
  const errors: string[] = [];
  const actions = ["startup", "notifications", "receipts", "hook", "terminal"];
  const reminder = "startrace.hook-review.pending";
  const readReminder = () =>
    page.evaluate((key) => localStorage.getItem(key), reminder);
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    // No system changes or active checks may reach even the temporary service.
    await page.context().route("**/api/**", async (route) => {
      const req = route.request();
      const target = new URL(req.url());
      const path = target.pathname;
      const verb = req.method();
      if (target.origin === url) {
        if (verb === "GET" && path === "/api/setup/options")
          return route.fulfill({ json: setup });
        if (verb === "POST" && path === "/api/setup/hook-review") {
          expect(req.postDataJSON()).toEqual({ confirm: true });
          checks++;
          if (checks === 1) return route.fulfill({ status: 503, json: {} });
          return route.fulfill({ json: reviewResults[checks - 2] });
        }
        if (verb === "POST" && path === "/api/setup/options") {
          expect(req.postDataJSON()).toEqual({
            component: "terminal",
            enabled: true,
            confirm: true,
          });
          individual++;
          setup = { ...setup, terminal: "installed" };
          return route.fulfill({ json: setup });
        }
        if (verb === "POST" && path === "/api/setup/recommended") {
          const body = req.postDataJSON();
          submitted.push(body);
          if (body.confirm !== true || submitted.length > 2)
            return route.fulfill({ status: 403, json: {} });
          const authorization = await req.headerValue("authorization");
          if (!authorization) return route.fulfill({ status: 401, json: {} });
          const headers = { authorization };
          const write = await request.post(url + "/api/settings", {
            headers,
            data: { monitor_enabled: true },
            maxRedirects: 0,
          });
          expect(write.ok()).toBeTruthy();
          const state = await request.get(url + "/api/state", {
            headers,
            maxRedirects: 0,
          });
          const { settings } = await state.json();
          expect(settings.monitor_enabled).toBe(true);
          // The second pass leaves a conflicting receipt handler and a failed
          // terminal hook untouched. Only notifications were added this time.
          const first = submitted.length === 1;
          setup = first
            ? {
                ...setup,
                startup: "installed",
                notifications: "installed",
                receipts: "installed",
                hook: "installed",
                terminal: "installed",
                connection: "restart",
              }
            : { ...setup, notifications: "installed", terminal: "repair" };
          return route.fulfill({
            json: {
              setup,
              settings,
              changed: first ? actions : ["notifications"],
            },
          });
        }
        if (verb === "GET" || (verb === "POST" && path === "/api/pair"))
          return route.continue();
        if (verb === "POST" && path === "/api/settings") {
          patches.push(req.postDataJSON());
          return route.continue();
        }
      }
      blocked.push(verb + " " + path);
      await route.abort();
    });
    const capture = async (name: string) => {
      await expect
        .poll(() =>
          page.evaluate(
            () => document.documentElement.scrollWidth - innerWidth,
          ),
        )
        .toBeLessThanOrEqual(0);
      await page.screenshot({
        path: info.outputPath(name + ".png"),
        animations: "disabled",
      });
    };
    const quick = page.getByRole("button", { name: "一键启用", exact: true });
    const enable = async (count: number) => {
      const response = page.waitForResponse(
        (r) =>
          r.url() === url + "/api/setup/recommended" &&
          r.request().method() === "POST",
      );
      await quick.click();
      expect((await response).ok()).toBeTruthy();
      expect(submitted).toHaveLength(count);
      expect(submitted[count - 1]).toMatchObject({ confirm: true });
    };

    await page.setViewportSize({ width: 1440, height: 936 });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await expect(quick).toBeEnabled();
    expect(submitted).toHaveLength(0);
    await capture("home-first-use");
    await page.setViewportSize({ width: 390, height: 844 });
    await capture("home-first-use-phone");
    await page.setViewportSize({ width: 1440, height: 936 });
    await enable(1);
    const guide = page.getByRole("dialog");
    await expect(guide).toBeVisible();
    await expect(guide.getByText(/完全退出 Codex/)).toBeVisible();
    await expect(guide.getByText("AMO · 回复指标")).toBeVisible();
    await expect(guide.getByText("AMO · 终稿回执")).toBeVisible();
    await expect(guide).toContainText("设置 → 钩子 → 用户配置");
    await expect(guide).toContainText("仅点待审核行的「信任」");
    await expect(guide).toContainText("请勿点「全部信任」");
    await expect(guide).toContainText("/hooks");
    await expect(guide).not.toContainText("AMO 本条回复的监测链接");
    await expect(
      guide.getByRole("link", { name: "打开 Codex 设置" }),
    ).toHaveAttribute("href", "codex://settings");
    expect(checks).toBe(0);
    expect(await readReminder()).toBe("hook,terminal");
    await capture("home-restart-codex");
    await guide.getByRole("button", { name: "稍后再说" }).click();
    await expect(guide).toHaveCount(0);
    await page.reload();
    await expect(guide).toHaveCount(0);
    await page.getByRole("button", { name: "继续核对" }).click();
    const verify = guide.getByRole("button", { name: "检查授权" });
    await verify.click();
    await expect(guide.getByText(/暂时无法核实/)).toBeVisible();
    await expect(guide).toContainText("若已信任无需再次操作");
    await expect(guide).not.toContainText("0/2");
    await expect(guide).not.toContainText("仅点待审核行");
    expect(await readReminder()).toBeNull();
    await verify.click();
    await expect(guide.getByText("需重新审核")).toBeVisible();
    await expect(guide).toContainText("暂无新回复可验证");
    await expect(guide.getByText(/1\/2 已信任/)).toBeVisible();
    expect(await readReminder()).toBe("terminal");
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(guide).toBeVisible();
    expect(
      await guide.evaluate((d) => d.scrollWidth - d.clientWidth),
    ).toBeLessThanOrEqual(0);
    await capture("review-mobile");
    // Another open page must observe the result before the user clicks Done.
    const second = await page.context().newPage();
    await second.goto(url + "/#analysis-settings?section=system");
    const otherSettings = second.locator(".hg-settings");
    await expect(
      otherSettings.getByRole("button", { name: "继续核对" }),
    ).toBeVisible();
    await otherSettings.getByRole("button", { name: "继续核对" }).click();
    await expect(second.getByRole("dialog")).toBeVisible();
    await page.bringToFront();
    await verify.click();
    await expect(guide.getByText(/2\/2 已信任/)).toBeVisible();
    await expect(guide).toContainText("最近一条新回复已检测到指标链接");
    expect(await readReminder()).toBeNull();
    await expect(otherSettings.locator("button")).toHaveText("查看授权指引");
    await second.bringToFront();
    await second.keyboard.press("Escape");
    await expect(second.getByRole("dialog")).toHaveCount(0);
    expect(await readReminder()).toBeNull();
    await second.close();
    await guide.getByRole("button", { name: "完成" }).click();
    await expect(guide).toHaveCount(0);
    expect(checks).toBe(3);
    await page.setViewportSize({ width: 1440, height: 936 });
    // The v0.3.6 flag could mean nothing more than a dismissed help dialog.
    setup = { ...setup, hook: "legacy", connection: "listening" };
    await page.evaluate((key) => localStorage.setItem(key, "1"), reminder);
    await page.reload();
    await expect.poll(readReminder).toBeNull();
    await expect(page.getByRole("button", { name: "继续核对" })).toHaveCount(0);
    await page.getByRole("link", { name: "数据与设置" }).click();
    const prefs = page.locator(".preferences");
    const check = (name: string) =>
      prefs.getByRole("checkbox", { name, exact: true });
    const monitor = check("启用 Codex 后台监控");
    const receipts = check("接收服务端型号回执");
    const desktop = check("桌面通知");
    const reply = check("回复旁提醒");
    const startup = prefs.getByRole("button", {
      name: "撤销 登录 Windows 时启动星鉴",
    });
    await expect(startup).toBeVisible();
    const restore = page.getByRole("button", {
      name: "恢复 Codex 默认启动",
      exact: true,
    });
    await expect(restore).toBeVisible();
    await prefs.getByRole("button", { name: "查看授权指引" }).click();
    await expect(guide).toBeVisible();
    await expect(guide).toContainText(
      "旧版可能显示为「AMO 本条回复的监测链接」",
    );
    await expect(guide).toContainText("请勿点「全部信任」");
    await expect(guide).not.toContainText("仅点待审核行");
    await expect(guide.getByRole("button", { name: "检查授权" })).toHaveClass(
      /primary/,
    );
    await page.keyboard.press("Escape");
    await expect(guide).toHaveCount(0);
    expect(await readReminder()).toBeNull();
    await page.goto(url + "/#analysis-settings?section=system&review=hooks");
    await expect(guide).toBeVisible();
    await expect(page).toHaveURL(url + "/#analysis-settings?section=system");
    expect(checks).toBe(3);
    await verify.click();
    await expect(guide.getByText("未确认", { exact: true })).toHaveCount(2);
    await expect(
      guide.getByText("找到的授权记录只属于其他钩子事件。"),
    ).toHaveCount(1);
    await expect(guide).toContainText("最近一条新回复未见指标");
    await expect(guide).toContainText("重新加载钩子");
    await expect(guide).not.toContainText("0/2");
    await capture("legacy-no-matching-approval");
    await verify.click();
    await expect(guide.locator(".hg-item").first()).toContainText(
      "其他配置位置或排列顺序",
    );
    await expect(guide.locator(".hg-item").last()).toContainText(
      "本机未找到匹配的授权记录",
    );
    await expect(guide).toContainText("监控未运行");
    await expect(guide).not.toContainText("重新加载钩子");
    await page.keyboard.press("Escape");
    await expect(guide).toHaveCount(0);
    expect(await readReminder()).toBeNull();
    const refresh = prefs.getByRole("button", { name: "刷新运行状态" });
    await refresh.focus();
    await page.keyboard.press("Enter");
    await expect(prefs.getByText("已刷新", { exact: true })).toBeVisible();
    await expect(refresh).toBeEnabled();
    expect(checks).toBe(5);
    page.once("dialog", (dialog) => dialog.dismiss());
    await restore.click();
    expect(blocked).toEqual([]);
    await expect(monitor).toBeChecked();
    await expect(quick).toHaveCount(0);
    expect(submitted).toHaveLength(1);
    expect(patches).toEqual([]);

    // Simulate a partially configured installation, including a protected item.
    setup = {
      ...setup,
      receipts: "conflict",
      connection: "unattached",
      notifications: "absent",
      terminal: "absent",
    };
    await page.reload();
    await expect(quick).toBeEnabled();
    await quick.scrollIntoViewIfNeeded();
    await capture("settings-incomplete");
    await enable(2);
    await expect(guide).toHaveCount(0);
    await expect(page.getByText(/部分功能未就绪/).first()).toBeVisible();
    await capture("settings-partial");
    const system = prefs.locator("#pref-system");
    await expect(system.getByText("已有其他配置，已保护")).toBeVisible();
    await expect(
      system.getByRole("button", { name: "修复 回复完成后补充型号" }),
    ).toBeVisible();
    await expect(
      system.getByRole("button", { name: "撤销 注册 Windows 通知" }),
    ).toBeVisible();
    await expect(startup).toBeVisible();
    await system.scrollIntoViewIfNeeded();
    await capture("settings-protected");
    expect(patches).toEqual([]);
    page.once("dialog", (dialog) => dialog.accept());
    await system
      .getByRole("button", { name: "修复 回复完成后补充型号" })
      .click();
    await expect(guide).toBeVisible();
    expect(individual).toBe(1);
    expect(checks).toBe(5);
    expect(await readReminder()).toBe("terminal");
    await verify.click();
    await expect(guide.getByText("未确认")).toBeVisible();
    await expect(guide.getByText("已信任", { exact: true })).toBeVisible();
    await expect(guide).not.toContainText("1/2");
    expect(await readReminder()).toBeNull();
    await verify.click();
    await expect(guide.getByText("已停用", { exact: true })).toBeVisible();
    await expect(guide).not.toContainText("仅点待审核行");
    await verify.click();
    await expect(guide.getByText("未找到", { exact: true })).toBeVisible();
    await expect(guide).not.toContainText("仅点待审核行");
    await verify.click();
    await expect(guide.getByText(/2\/2 已信任/)).toBeVisible();
    await expect(guide).toContainText("重新加载钩子");
    await expect(
      guide.getByRole("link", { name: "打开 Codex 设置" }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    expect(await readReminder()).toBeNull();

    await monitor.click();
    await expect(monitor).not.toBeChecked();
    await expect(monitor).toBeEnabled();
    await expect(receipts).toBeChecked();
    await expect(desktop).toBeChecked();
    await desktop.click();
    await expect(desktop).not.toBeChecked();
    await expect(desktop).toBeEnabled();
    await expect(reply).toBeChecked();
    await page.reload();
    await expect(startup).toBeVisible();
    await expect(monitor).not.toBeChecked();
    await expect(receipts).toBeChecked();
    await expect(desktop).not.toBeChecked();
    await expect(reply).toBeChecked();
    expect(patches).toEqual([
      { monitor_enabled: false },
      { desktop_reminders: false },
    ]);
    expect(submitted).toHaveLength(2);
    expect(blocked).toEqual([]);
    expect(errors).toEqual([]);
  } finally {
    await page.context().unrouteAll({ behavior: "wait" });
    await stop();
  }
});
