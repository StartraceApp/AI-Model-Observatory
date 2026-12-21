import { test, expect } from "@playwright/test";
import { join, resolve } from "node:path";
import { startLocalService } from "./local-service";

test("inference choices persist; review is explicit, scoped and separate from the caption", async ({
  page,
  request,
}) => {
  test.setTimeout(100000);
  const { url, run, stop } = await startLocalService(request);
  const screens = process.env.AMO_INFERENCE_SHOTS;
  const assets = process.env.AMO_INFERENCE_BUILD;
  const id = "b".repeat(32);
  let previewCount = 0,
    runs = 0;
  const row = {
    id,
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date().toISOString(),
    metadata: {
      selected_model: "gpt-6.3-astra",
      configured_model: "gpt-6.3-astra",
    },
    reported_model: "gpt-6.3-astra",
    reported_models: ["gpt-6.3-astra"],
    response_model: "gpt-6.3-astra",
    requested_models: ["gpt-6.3-astra"],
    model_summary: {
      source: "inferred",
      models: [{ name: "gpt-6.2-sol", percent: 31.4, gray: false }],
    },
    timing: {},
    tools: [],
    features: {},
    inference: { status: "insufficient" },
    review_mode: "codex",
  };
  try {
    if (assets) {
      await page.route(url + "/", (r) =>
        r.fulfill({ path: resolve(assets, "index.html") }),
      );
      await page.route(url + "/assets/*", (r) => {
        const name = new URL(r.request().url()).pathname;
        if (!/^\/assets\/[\w.-]+\.(js|css)$/.test(name)) return r.abort();
        return r.fulfill({ path: resolve(assets, name.slice(1)) });
      });
    }
    await page.route("**/api/inference/preview", (r) => {
      previewCount++;
      expect(r.request().postDataJSON()).toEqual({ reply_id: id });
      return r.fulfill({
        json: {
          ticket: "f".repeat(32),
          mode: "codex",
          model: "gpt-6.2-astra",
          rows: Array.from({ length: 34 }, (_, i) => [
            i + 1,
            i + 1,
            294,
            i + 1,
            294,
          ]),
          instruction: "Review two anonymous rankings.",
        },
      });
    });
    await page.route("**/api/inference/run", (r) => {
      runs++;
      expect(r.request().postDataJSON()).toEqual({
        ticket: "f".repeat(32),
        confirmed: true,
      });
      return r.fulfill({
        json: {
          mode: "codex",
          candidate: null,
          agreement: false,
          input_tokens: 901,
          output_tokens: 27,
        },
      });
    });
    await page.route(
      (addr) => addr.pathname === "/api/records/" + id,
      (r) => r.fulfill({ json: row }),
    );
    await page.goto(url + "/#analysis-settings");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const panel = page.locator(".inference-panel");
    const choice = (key: string) => panel.locator('input[value="' + key + '"]');
    await expect(choice("basic")).toBeChecked();
    const checkLayout = async (name: string, width: number) => {
      await page.setViewportSize({ width, height: 930 });
      await expect(panel).toBeVisible();
      const overflow = await panel.evaluate(
        (n) => n.scrollWidth - n.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(1);
      if (screens)
        await panel.screenshot({
          path: join(screens, name + ".png"),
          animations: "disabled",
        });
    };
    await checkLayout("settings", 1450);
    await choice("local").check();
    await expect(choice("local")).toBeEnabled();
    await expect(panel.locator("#inference-title [role=status]")).toHaveText(
      "已保存",
    );
    await expect(panel).toContainText("本地排名复核可用");
    await page.reload();
    await expect(choice("local")).toBeChecked();
    await page.route(
      "**/api/inference/config",
      async (route) => {
        await expect(panel.locator("#review-title [role=status]")).toHaveText(
          "保存中…",
        );
        await expect(choice("local")).toBeDisabled();
        await route.fulfill({ status: 503, json: {} });
      },
      { times: 1 },
    );
    await choice("api").click();
    await expect(panel.getByRole("alert")).toContainText("设置未同步");
    await expect(choice("api")).not.toBeChecked();
    await panel.getByRole("button", { name: "重新读取" }).click();
    await expect(choice("api")).toBeEnabled();
    await choice("api").check();
    await expect(choice("api")).toBeEnabled();
    await expect(panel).toContainText("gpt-5-mini");
    await choice("codex").check();
    await expect(panel.locator("select")).toBeEnabled();
    await panel.locator("select").selectOption("gpt-6.2-astra");
    await expect(panel.locator("select")).toBeEnabled();
    await expect(panel.locator("select")).toHaveValue("gpt-6.2-astra");
    expect([previewCount, runs]).toEqual([0, 0]);
    await checkLayout("choices", 1440);
    await checkLayout("narrow", 320);
    await page
      .locator('select[aria-label="语言"]:visible')
      .first()
      .selectOption("en");
    await expect(panel).toContainText("Codex plan");
    await checkLayout("english", 375);
    await page
      .locator('select[aria-label="Language"]:visible')
      .first()
      .selectOption("zh-CN");
    await page.setViewportSize({ width: 1240, height: 860 });
    await page.goto(url + "/#reply/" + id + "?view=detail");
    const check = page.locator(".inference-check");
    await expect(check).toBeVisible();
    const original = await page.locator(".match-main-title").innerText();
    await check.getByText("预览复核", { exact: true }).click();
    await expect(check).toContainText("gpt-6.2-astra");
    expect([previewCount, runs]).toEqual([1, 0]);
    if (screens)
      await check.screenshot({
        path: join(screens, "confirm.png"),
        animations: "disabled",
      });
    await check.getByText("取消", { exact: true }).click();
    expect(runs).toBe(0);
    await check.getByText("预览复核", { exact: true }).click();
    await check.getByText("查看发送内容", { exact: true }).click();
    await expect(check.locator("pre")).not.toContainText(row.reported_model);
    await page.setViewportSize({ width: 340, height: 860 });
    expect(
      await check.evaluate((n) => n.scrollWidth - n.clientWidth),
    ).toBeLessThanOrEqual(1);
    await check.getByText("确认并复核一次", { exact: true }).click();
    await expect(check).toContainText("证据不足");
    expect([previewCount, runs]).toEqual([2, 1]);
    await expect(check).toContainText("901");
    await page.setViewportSize({ width: 1240, height: 860 });
    expect(await page.locator(".match-main-title").innerText()).toBe(original);
    await page.goto(url + "/#analysis-settings");
    await choice("basic").check();
    await expect(choice("basic")).toBeEnabled();
    await expect(panel).toContainText("不占用额度");
  } finally {
    await stop();
  }
});
