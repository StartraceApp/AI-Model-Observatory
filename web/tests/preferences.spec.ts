import { test, expect } from "@playwright/test";
import { startLocalService } from "./local-service";

test("preferences show effective state, separate scoring and review, and require explicit Windows changes", async ({
  page,
  request,
}, info) => {
  test.setTimeout(120000);
  const { url, run, stop } = await startLocalService(request);
  const changes: unknown[] = [];
  const forbidden: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("request", (req) => {
    if (
      !req.url().startsWith(url + "/") ||
      /\/(?:run|preview|challenges)$/.test(req.url())
    )
      forbidden.push(req.url());
  });
  let startup = "absent";
  try {
    await page.route("**/api/setup/options", async (route) => {
      if (route.request().method() === "POST") {
        changes.push(route.request().postDataJSON());
        startup = "installed";
      }
      await route.fulfill({
        json: {
          windows: true,
          supervised: true,
          startup,
          notifications: "installed",
          receipts: "installed",
          hook: "legacy",
          terminal: "absent",
          connection: "listening",
        },
      });
    });
    await page.setViewportSize({ width: 1440, height: 936 });
    await page.goto(url + "/#analysis-settings");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const group = page.locator(".preferences");
    const box = (name: string) =>
      group.getByRole("checkbox", { name, exact: true });
    const save = async (name: string) => {
      const changed = page.waitForResponse(
        (r) =>
          r.url().endsWith("/api/settings") && r.request().method() === "POST",
      );
      await box(name).click();
      expect((await changed).ok()).toBeTruthy();
      await expect(box(name)).toBeEnabled();
    };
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
    await expect(group.locator(".pref-health")).toContainText("已关闭");
    await expect(group.locator(".probe-access")).toBeVisible();
    await expect(
      group.getByRole("button", { name: "启用 登录 Windows 时启动星鉴" }),
    ).toBeVisible();
    await capture("overview");
    await expect(
      group.getByText("已保留旧版配置，请在 Codex 核对"),
    ).toBeVisible();
    await expect(box("自动监控新建的对话分支")).not.toBeChecked();
    page.once("dialog", (d) => d.accept());
    await save("自动监控新建的对话分支");
    await expect(box("启用 Codex 后台监控")).not.toBeChecked();
    await save("启用 Codex 后台监控");
    await save("检测 Codex 灰测线索");
    await expect(box("接收服务端型号回执")).toBeChecked();
    await expect(box("启用 Codex 后台监控")).toBeChecked();
    page.once("dialog", async (d) => {
      expect(d.message()).toContain("自动复测");
      await d.accept();
    });
    await save("保存语义向量");
    await expect(group.locator(".pref-health")).toContainText("已暂停");
    page.once("dialog", async (d) => {
      expect(d.message()).toContain("关闭保存语义向量");
      await d.accept();
    });
    await group.getByRole("button", { name: "调整并开启" }).click();
    await expect(box("保存语义向量")).not.toBeChecked();
    await expect(box("检测 Codex 灰测线索")).not.toBeChecked();
    await save("桌面通知");
    await save("模型变化提醒");
    await save("模型变化提醒");
    await expect(box("回复旁提醒")).toBeChecked();
    await expect(box("桌面通知")).not.toBeChecked();
    const choose = async (value: string) => {
      const radio = group.locator('input[value="' + value + '"]');
      await radio.check();
      await expect(radio).toBeEnabled();
    };
    await choose("local");
    await choose("codex");
    await expect(group.locator("input[value=local]")).toBeChecked();
    await page.reload();
    await expect(group.locator("input[value=local]")).toBeChecked();
    await expect(group.locator("input[value=codex]")).toBeChecked();
    const win = group.getByRole("button", {
      name: "启用 登录 Windows 时启动星鉴",
    });
    page.once("dialog", (d) => d.dismiss());
    await win.click();
    expect(changes).toEqual([]);
    page.once("dialog", (d) => d.accept());
    await win.click();
    await expect(
      group.getByRole("button", { name: "撤销 登录 Windows 时启动星鉴" }),
    ).toBeVisible();
    expect(changes).toEqual([
      { component: "startup", enabled: true, confirm: true },
    ]);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.getByRole("radio", { name: "深色模式" }).click();
    await capture("dark");
    const nav = group.getByRole("navigation");
    await nav.getByRole("button", { name: "指纹与复核" }).click();
    await expect
      .poll(() =>
        group
          .locator("#pref-scores")
          .evaluate((el) => Math.round(el.getBoundingClientRect().top)),
      )
      .toBeLessThan(144);
    await capture("scoring");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(() => window.scrollTo(0, 0));
    await capture("phone");
    await group.getByRole("combobox", { name: "设置分区" }).selectOption("checks");
    await expect
      .poll(() =>
        group
          .locator("#pref-checks")
          .evaluate((el) => Math.round(el.getBoundingClientRect().top)),
      )
      .toBeLessThan(191);
    await capture("phone-checkups");
    await page.getByLabel("语言").selectOption("en");
    await page.setViewportSize({ width: 320, height: 760 });
    const sections = group.getByLabel("Sections", { exact: true });
    await expect(sections.locator("option")).toHaveCount(7);
    await sections.selectOption("system");
    await expect(group.locator("#pref-system")).toBeInViewport();
    await capture("narrow-en");
    expect(errors).toEqual([]);
    expect(forbidden).toEqual([]);
  } finally {
    await stop();
  }
});
