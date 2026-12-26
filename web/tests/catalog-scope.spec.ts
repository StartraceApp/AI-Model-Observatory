import { expect, test } from "@playwright/test";
import { join } from "node:path";
import { startLocalService } from "./local-service";

test("catalog uncertainty separates the verdict from the closest known text", async ({
  page, request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const cases = [
    ["unlisted_receipt", "终稿型号未收录", "Unlisted final model"],
    ["unlisted_step", "步骤型号未收录", "Unlisted step model"],
    ["unsupported", "缺少文字样本", "Missing text samples"],
    ["atypical", "可能是库外模型", "Possibly outside the catalog"],
    ["unlisted_target", "目标型号未收录", "Unlisted target model"],
    ["ambiguous", "难以区分", "Inconclusive"],
  ] as const;
  const rows = cases.map(([reason], i) => ({
    id: String(i + 1).repeat(32),
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date(Date.now() - i * 60000).toISOString(),
    metadata: reason === "unlisted_target"
      ? { configured_model: "configured-only" }
      : { selected_model: "chosen" },
    features: {},
    timing: {},
    tools: [],
    inference: { status: "insufficient" },
    ...(i === 0 ? { response_model: "new-release" } : {}),
    behavior_summary: {
      source: "inferred",
      candidate_count: 2,
      models: [{ name: "near", percent: 91, gray: true }],
    },
    catalog_shares: { near: 0.91, other: 0.09 },
    catalog_scope: { reason },
  }));
  try {
    await page.emulateMedia({ reducedMotion: "reduce" });
    // Exercise a staged bundle without replacing the running dashboard.
    const staged = process.env.AMO_TEST_WEB_ROOT;
    if (staged) {
      await page.route(
        (u) => u.origin === url && (u.pathname === "/" || /^\/assets\/[\w.-]+\.(js|css)$/.test(u.pathname)),
        (route) => route.fulfill({
          path: join(staged, new URL(route.request().url()).pathname.slice(1) || "index.html"),
        }),
      );
    }
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: rows, total: rows.length } });
    });
    let preview = false;
    for (const row of rows) {
      await page.route(
        (address) => address.pathname === "/api/records/" + row.id,
        (route) => route.fulfill({
          json: preview
            ? { ...row, caption_models: [{ name: "sent", percent: 41, gray: false }] }
            : row,
        }),
      );
    }
    await page.goto(url + "/#reply/" + rows[0].id);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const note = page.locator(".catalog-scope");
    const list = page.locator(".match-list");
    await expect(title).toHaveText(cases[0][1]);
    await expect(note).toContainText("库内相似度 · near【灰测】 91%");
    await expect(list.locator("li")).toHaveCount(2);
    const selected = page.locator('.mh-preview[aria-current="true"]');
    await expect(selected).toContainText("终稿型号未收录");
    await expect(selected).not.toContainText("91%");
    await page.locator(".match-panel").screenshot({
      path: info.outputPath("catalog-home.png"),
    });
    await list.getByRole("button", { name: /other/ }).click();
    await expect(title).toContainText("other");
    await expect(title).toContainText("9%");
    await page.locator(".go-reply").click();
    await expect(page.locator(".report-source")).toContainText("第 2 / 2 名");
    await expect(note).toContainText("可能是新型号");
    await expect(page.locator(".identity-check")).toContainText("chosen");
    await expect(page.locator(".identity-check")).toContainText("new-release");
    for (const [i, row] of rows.entries()) {
      await page.goto(url + "/#reply/" + row.id + "?view=detail");
      await expect(title).toHaveText(cases[i][1]);
      await expect(note).toContainText("库内相似度");
      if (row.catalog_scope.reason === "ambiguous") {
        await expect(note).not.toContainText(/库外|新型号/);
      } else if (row.catalog_scope.reason === "unlisted_target") {
        await expect(note).toContainText("请求或配置中的型号不在本机目录中。缺少终稿回执，不能据此确定实际型号。");
        await expect(note).toContainText("near【灰测】 91%");
        const check = page.locator(".identity-check");
        await expect(check).toContainText("configured-only");
        await expect(check).toContainText("未捕获");
      }
    }
    await page.setViewportSize({ width: 360, height: 780 });
    await page.getByLabel("语言").selectOption("en");
    for (const [i, row] of rows.entries()) {
      await page.goto(url + "/#reply/" + row.id + "?view=detail");
      await expect(title).toHaveText(cases[i][2]);
      await expect(note).toContainText("Catalog similarity");
      await expect(note).not.toContainText(/[\u3400-\u9fff]/);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
      if (i === 3) await page.screenshot({ path: info.outputPath("catalog-detail.png") });
      if (row.catalog_scope.reason === "unlisted_target") {
        await expect(note).toContainText("Without a final receipt, the actual model remains unknown.");
        await page.screenshot({ path: info.outputPath("catalog-target.png") });
      }
    }
    preview = true;
    await page.reload();
    await expect(title).toContainText("sent");
    await expect(title).toContainText("41%");
    await expect(note).toHaveCount(0);
    await page.getByRole("button", { name: "Full analysis", exact: true }).click();
    await expect(title).toHaveText("Inconclusive");
    preview = false;
    await page.route("**/api/timeline/behavior", (route) => route.fulfill({
      json: Object.fromEntries(rows.map(row => [row.id, {
        ...row.behavior_summary, catalog_scope: row.catalog_scope,
      }])),
    }));
    await page.goto(url + "/#analysis-timeline");
    const line = page.locator(".reply-timeline tbody tr").first();
    await expect(line.locator("td").nth(2)).toContainText("new-release");
    await expect(line.locator("td").nth(3)).toHaveText("Unlisted final model");
    const target = page.locator(".reply-timeline tbody tr").filter({ hasText: "configured-only" });
    await expect(target.locator("td").nth(2)).not.toContainText("configured-only");
    await expect(target.locator("td").nth(3)).toHaveText("Unlisted target model");
    await line.getByRole("button").click();
    await expect(page.getByRole("dialog").locator(".catalog-scope")).toContainText("Catalog similarity");
  } finally {
    await page.unrouteAll({ behavior: "wait" });
    await page.close();
    await stop();
  }
});
