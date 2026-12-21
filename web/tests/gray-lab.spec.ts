import { test, expect } from "@playwright/test";
import { startLocalService } from "./local-service";

test("checkup navigation stays in place while loading and switching tabs", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  let resume!: () => void;
  const gate = new Promise<void>((resolve) => (resume = resolve));
  try {
    await page.route("**/api/probes/station", async (route) => {
      await gate;
      await route.continue();
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    const layout = () =>
      page.evaluate(() => {
        const nodes = document.querySelectorAll(
          ".mh-topbar, .gray-lab h1, .lab-modes button, .lab-content",
        );
        return Array.from(nodes, (node) => {
          const { x, y, width } = node.getBoundingClientRect();
          return [x, y, width];
        });
      });
    await expect(page.locator(".lab-content .lab-retry")).toBeVisible();
    const pending = await layout();
    expect(pending).toHaveLength(7);
    resume();
    await expect(page.locator(".station")).toBeVisible();
    expect(await layout()).toEqual(pending);
    const tabs = page.locator(".lab-modes button");
    const content = [".station", ".lab-version", ".web-probe", ".probe-access"];
    for (const locale of ["zh-CN", "en"]) {
      if (locale === "en") await page.getByLabel("语言").selectOption(locale);
      for (const width of [1440, 820, 768, 320]) {
        await page.setViewportSize({ width, height: 900 });
        const initial = await layout();
        for (const i of [1, 2, 3, 0]) {
          await tabs.nth(i).click();
          await expect(tabs.nth(i)).toHaveAttribute("aria-pressed", "true");
          await expect(page.locator(content[i]).first()).toBeVisible();
          expect(await layout(), locale + " " + width + " tab " + i).toEqual(initial);
          expect(await page.evaluate(() => document.documentElement.scrollWidth))
            .toBeLessThanOrEqual(width);
          if (width === 1440 || width === 320) {
            await page.screenshot({
              path: info.outputPath(locale + "-" + width + "-" + i + ".png"),
              animations: "disabled",
            });
          }
        }
      }
    }
  } finally {
    resume();
    await stop();
  }
});

test("Startrace closed-book assessment and update controls", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (!r.url().startsWith(url + "/")) external.push(r.url());
  });
  const repo = "test-org/fixture";
  const update = {
    repo,
    current: "1.0.0",
    latest: null as string | null,
    automatic: false,
    managed: false,
    state: "idle",
    error: null,
    checked_at: null,
    release_url: null as string | null,
  };
  const writes: string[] = [];
  try {
    await page.route("**/api/updates**", async (route) => {
      const req = route.request();
      const action = new URL(req.url()).pathname.split("/").at(-1);
      if (req.method() === "POST") {
        writes.push(action!);
        if (action === "config")
          update.automatic = req.postDataJSON().automatic;
        if (action === "check") {
          update.latest = "1.0.1";
          update.state = "available";
          update.release_url =
            "https://github.com/" + repo + "/releases/tag/v1.0.1";
        }
        if (action === "install") {
          expect(req.postDataJSON()).toEqual({ version: update.latest });
          update.current = update.latest!;
          update.state = "installed";
        }
      }
      await route.fulfill({ json: update });
    });
    // Avoid writing to the host clipboard.
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (value: string) => {
            (window as any).copied = value;
          },
        },
      });
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await expect(page).toHaveTitle("星鉴 · 模型观测台");
    const bar = page.locator(".mh-topbar");
    await expect(bar.locator(".orbit-brand")).toContainText("星鉴");
    await bar.getByRole("link", { name: "模型体检站" }).click();
    await page.getByRole("button", { name: "闭卷题库" }).click();
    await expect(page).toHaveURL(/#gray-lab$/);
    await expect(bar.locator("[aria-current]")).toHaveText("模型体检站");
    await expect(page.locator(".analysis-nav")).toHaveCount(0);
    await expect(page.locator(".lab-question").first()).toBeVisible();
    const pack = page.getByLabel("题库版本");
    if (await pack.count()) {
      await pack.selectOption("knowledge-2026-12-v1");
    }
    await expect(page.locator(".lab-content .lab-version")).toContainText("2026.12.1");
    const weekly = page.getByRole("switch", { name: "每周自动更新" });
    await expect(weekly).toHaveAttribute("aria-checked", "false");
    await page.route("**/api/gray-lab/weekly", async (route) => {
      const { automatic } = route.request().postDataJSON();
      await expect(weekly).toBeDisabled();
      await expect(page.locator(".lab-weekly")).toContainText("保存中…");
      await route.fulfill({ json: {
        automatic, published: "2026-12-21", due: "2026-12-28", updating: false, failed: false,
      } });
    });
    await weekly.click();
    await expect(weekly).toHaveAttribute("aria-checked", "true");
    await expect(page.locator(".lab-weekly")).toContainText("下次更新 2026-12-28");
    await weekly.click();
    await expect(weekly).toHaveAttribute("aria-checked", "false");
    await expect(page.locator(".lab-question")).toHaveCount(12);
    await page.getByText("手动答题与评分").click();
    const copy = page.getByRole("button", { name: "复制整套题" });
    await copy.click();
    const prompt = await page.evaluate(() => (window as any).copied);
    expect(prompt).toContain("禁止搜索");
    expect(prompt).toContain("Q12 ");
    expect(prompt).not.toMatch(/Tokyo Drifting|https?:\/\//);
    await expect(page.locator(".lab-key")).toHaveCount(0);
    const checkWidth = async (width: number) => {
      await page.setViewportSize({ width, height: 900 });
      const fit = await page.evaluate(() => {
        const inside = Array.from(
          document.querySelectorAll(".mh-nav > *, .mh-actions,.orbit-brand"),
        )
          .filter((n) => n.clientWidth > 0)
          .map((n) => n.getBoundingClientRect());
        return {
          page: document.documentElement.scrollWidth <= innerWidth,
          bar: inside.every((a, i) =>
            inside.every(
              (b, j) =>
                i === j ||
                a.left >= b.right - 0.1 ||
                a.right <= b.left + 0.1 ||
                a.top >= b.bottom - 0.1 ||
                a.bottom <= b.top + 0.1,
            ),
          ),
        };
      });
      expect(fit, "width " + width).toEqual({ page: true, bar: true });
    };
    for (const w of [320, 375, 425, 768, 941, 1070, 1251, 1440])
      await checkWidth(w);
    await expect(copy).toBeVisible();
    await page.screenshot({
      path: info.outputPath("lab.png"),
      animations: "disabled",
    });
    const answers = page.getByLabel("模型回答");
    const score = page.getByRole("button", { name: "本地评分" });
    await answers.fill("Q1 703\nQ2 不知道\nQ3 123");
    await expect(score).toBeDisabled();
    await page.getByLabel(/确认模型未使用/).check();
    await score.click();
    await expect(page.locator(".lab-score")).toContainText("还有题目未答");
    await expect(page.locator('[data-outcome="missing"]')).toHaveCount(9);
    await expect(page.locator('[data-outcome="correct"]')).toHaveCount(1);
    await expect(page.locator('[data-outcome="unknown"]')).toHaveCount(1);
    await expect(page.locator('[data-outcome="wrong"]')).toHaveCount(1);
    await page.locator(".lab-list summary").first().click();
    await expect(page.locator(".lab-key").first()).toContainText("703");
    await expect(page.locator(".lab-key a").first()).toHaveAttribute(
      "href",
      /^https:\/\//,
    );
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.screenshot({
      path: info.outputPath("scored.png"),
      animations: "disabled",
    });
    await page.getByLabel("语言").selectOption("en");
    await expect(page).toHaveTitle("Startrace · Model observatory");
    await expect(page.locator(".lab-score")).toContainText(
      "Some answers are missing",
    );
    for (const width of [1440, 1251, 941, 815, 761, 450, 390, 320])
      await checkWidth(width);
    await page.screenshot({
      path: info.outputPath("phone.png"),
      fullPage: true,
    });
    await page.getByLabel("Model response").fill("broken");
    await page.getByRole("button", { name: "Score locally" }).click();
    await expect(page.locator(".lab-score")).toHaveCount(0);
    await expect(page.locator(".gray-lab [role=alert]")).toBeVisible();
    await bar.getByRole("link", { name: "Data and settings" }).click();
    const settings = page.locator(".release-settings");
    await expect(settings).toContainText("Source directory protected");
    await settings.getByRole("checkbox").check();
    await settings.getByRole("button", { name: "Check for updates" }).click();
    await expect(settings).toContainText("v1.0.1");
    await expect(
      settings.getByRole("link", { name: /View releases/ }),
    ).toHaveAttribute("href", update.release_url!);
    await expect(
      settings.getByRole("button", { name: /restart Startrace/ }),
    ).toHaveCount(0);
    await page.locator(".receipt-help summary").click();
    await expect(page.locator(".receipt-help")).toContainText(
      "Codex-Receipts.cmd",
    );
    await checkWidth(320);
    update.managed = true;
    await page.emulateMedia({ colorScheme: "light" });
    await page.reload();
    await page.getByLabel("Language").selectOption("zh-CN");
    await checkWidth(1440);
    await expect(settings).toContainText("自动安装");
    await page.screenshot({
      path: info.outputPath("settings.png"),
      fullPage: true,
      animations: "disabled",
    });
    await settings.getByRole("button", { name: "更新并重启星鉴" }).click();
    await expect(settings).toContainText("更新已完成");
    expect(writes).toEqual(["config", "check", "install"]);
    expect(external).toEqual([]);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});

test("gray test starts once, restores its grade and ignores the automatic quota", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  const posts: unknown[] = [];
  const model = "gpt-6.3-astra";
  const pack_id = "knowledge-2026-12-v1";
  const state = {
    model,
    enabled: true,
    ready: true,
    remaining: 1,
    limit: 1,
    reason: null as null | string,
    job: null as null | Record<string, unknown>,
  };
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const quick = button("一键灰测");
  const job = {
    id: "a".repeat(32),
    model,
    pack_id,
    status: "running",
    score: null,
    created_at: new Date().toISOString(),
    error: null,
  };
  const widths = async () => {
    for (const width of [320, 390, 581, 768, 1080, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
        "width " + width,
      ).toBe(true);
    }
  };
  async function capture(name: string) {
    await page.screenshot({
      path: info.outputPath(name + ".png"),
      animations: "disabled",
    });
  }
  try {
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (r) => {
      if (!r.url().startsWith(url + "/")) errors.push("non-local request");
    });
    await page.route("**/api/gray-lab/status**", (route) =>
      route.fulfill({ json: state }),
    );
    await page.route("**/api/gray-lab/run", async (route) => {
      posts.push(route.request().postDataJSON());
      Object.assign(state, { remaining: 0, ready: false, reason: "busy", job });
      await route.fulfill({ json: state });
    });
    await page.route("**/api/probes**", async (route) => {
      expect(route.request().method()).toBe("GET");
      await route.fulfill({
        json: {
          bank: null,
          config: { ...state, used: 0, auto: false, channel: "codex_cli" },
          jobs: [],
        },
      });
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await button("连接观测台").click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    await button("闭卷题库").click();
    await expect(quick).toBeEnabled();
    await expect(page.locator(".lab-target")).toContainText(model);
    await expect(button("复制整套题")).toBeHidden();
    await widths();
    await capture("ready");
    await button("更换型号").click();
    await page.getByLabel("待测型号").fill("--invalid");
    await expect(quick).toBeDisabled();
    await button("使用最近配置").click();
    expect(posts).toEqual([]);
    await quick.click();
    await expect(button("灰测中…")).toBeDisabled();
    expect(posts).toEqual([{ model, pack_id }]);
    const score = {
      pack_id,
      verdict: "strong",
      groups: {
        recent: { correct: 6, attempted: 7, total: 7 },
        control: { correct: 3, attempted: 3, total: 3 },
        sanity: { correct: 2, attempted: 2, total: 2 },
      },
      items: Array.from({ length: 12 }, (_, index) => ({
        id: "Q" + (index + 1),
        status: index === 5 ? "wrong" : "correct",
        expected: "参考",
        source_url: "https://example.org/",
        source_title: "来源",
        date: "2026-11-30",
      })),
    };
    state.job = { ...job, status: "complete", score };
    Object.assign(state, { reason: null, ready: true, remaining: 0 });
    await expect(page.locator(".lab-score")).toContainText("对照检查通过");
    await expect(page.locator(".lab-score")).toContainText("答对 11 / 12 题");
    await expect(page.locator(".lab-call-state")).toBeEmpty();
    await expect(page.locator("#lab-usage")).toHaveText(
      "使用 Codex 订阅，发送 1 次请求。",
    );
    await expect(quick).toBeEnabled();
    await expect(page.locator('[data-outcome="correct"]')).toHaveCount(11);
    await expect(page.locator('[data-outcome="wrong"]')).toHaveCount(1);
    await page.locator(".lab-list summary").first().click();
    await expect(page.locator(".lab-key").first()).toHaveText(/参考答案/);
    await page.emulateMedia({ colorScheme: "dark" });
    await capture("result");
    await page.reload();
    await expect(page.locator(".lab-auto-result")).toContainText(model);
    await expect(quick).toBeEnabled();
    await page.getByText("手动答题与评分").click();
    await expect(page.locator(".lab-auto-result")).toHaveCount(0);
    await expect(button("复制整套题")).toBeVisible();
    await page.getByText("返回灰测结果").click();
    await expect(page.locator(".lab-auto-result")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 850 });
    await capture("result-mobile");
    await page.getByLabel("语言").selectOption("en");
    await expect(button("Run test")).toBeEnabled();
    await expect(page.locator(".lab-call-state")).toBeEmpty();
    await expect(page.locator("#lab-usage")).toHaveText(
      "Uses one request on your Codex subscription.",
    );
    await widths();
    await page.getByLabel("Language").selectOption("zh-CN");
    Object.assign(state, {
      job: null,
      enabled: false,
      remaining: 1,
      reason: "disabled",
    });
    await page.reload();
    await button("前往复测授权").click();
    await expect(page.getByLabel("允许使用 Codex 订阅复测")).toBeVisible();
    Object.assign(state, {
      enabled: true,
      ready: true,
      reason: null,
      job: { ...job, status: "failed", error: "timeout" },
    });
    await button("闭卷题库").click();
    await expect(page.locator(".lab-quick [role=alert]")).toContainText(
      "灰测超时",
    );
    await expect(quick).toBeEnabled();
    await page.route("**/api/gray-lab/run", async (route) => {
      posts.push(route.request().postDataJSON());
      await route.fulfill({ status: 409, json: { detail: "busy" } });
    });
    await button("更换型号").click();
    await page.getByLabel("待测型号").fill("gpt-6.2-sol");
    await quick.click();
    await expect(page.locator(".lab-quick [role=alert]")).toContainText(
      "未能确认提交状态",
    );
    expect(posts).toEqual([
      { model, pack_id },
      { model: "gpt-6.2-sol", pack_id },
    ]);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});
