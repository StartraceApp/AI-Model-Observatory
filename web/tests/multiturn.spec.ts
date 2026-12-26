import { expect, test } from "@playwright/test";
import { startLocalService } from "./local-service";

test("experimental evidence stays separate from the final selection and chat preview", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const id = "e".repeat(32);
  const row = {
    id,
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date().toISOString(),
    metadata: {},
    features: {},
    timing: {},
    tools: [],
    inference: { status: "insufficient" },
    catalog_shares: { original: 0.65, selected: 0.35 },
    behavior_summary: {
      source: "inferred",
      candidate_count: 2,
      models: [{ name: "original", percent: 65, gray: false }],
    },
    caption_models: [{ name: "preview", percent: 38, gray: false }],
  };
  const comparison = {
    review_suggested: true,
    review_backed: true,
    leader: "experiment-with-a-long-model-name-to-check-small-screen-layout",
    agreement: false,
    ambiguous: true,
    plausible: 2,
    turns: 3,
    consensus: "three-turn-leader",
    support: 2,
    tools: {
      status: "observed",
      calls: 4,
      switches: 2,
      failures: 1,
      recoveries: 1,
      tests_after_change: { passed: 7, failed: 0 },
    },
    stability: { status: "observed", distance: 0 },
  };
  let multi_check: object | null = comparison;
  try {
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: [row], total: 1 } });
    });
    await page.route(
      (address) => address.pathname === "/api/records/" + id,
      (route) => route.fulfill({ json: { ...row, multi_check } }),
    );
    const link = url + "/#reply/" + id;
    await page.goto(link + "?view=detail");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const panel = page.locator(".report-check");
    await expect(title).toContainText("38%");
    await expect(panel).toBeHidden();
    await page.getByRole("button", { name: "完整分析", exact: true }).click();
    await expect(title).toContainText("65%");
    await expect(panel).toHaveAccessibleName("实验对照");
    await expect(panel).toContainText(comparison.leader);
    await expect(panel).toContainText("主、辅评分未同时选中此型号");
    await expect(panel).toContainText("证据不足，不能据此判断模型切换");
    await expect(panel).toContainText("2 / 3 轮");
    await expect(panel).toContainText("建议核对回执");
    await expect(panel).toContainText("连续三轮都更支持这款型号");
    await expect(panel).toContainText("同类操作紧接着成功 1 次");
    await expect(panel).toContainText("通过 7 项，失败 0 项");
    await expect(panel).toContainText("工具占比差异为 0。");
    await panel.screenshot({
      path: info.outputPath("comparison.png"),
      animations: "disabled",
    });

    await page.goto(link + "?model=selected");
    await expect(title).toContainText("selected");
    await expect(title).toContainText("35%");
    await expect(panel).toContainText(comparison.leader);
    await page.setViewportSize({ width: 360, height: 780 });
    await page.getByLabel("语言").selectOption("en");
    await expect(panel).toHaveAccessibleName("Experimental comparison");
    await expect(panel).toContainText("Ranked first in 2 of 3 turns");
    await expect(panel).toContainText("This does not establish a switch");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      ),
    ).toBeLessThanOrEqual(1);
    await panel.screenshot({
      path: info.outputPath("comparison-mobile.png"),
      animations: "disabled",
    });

    multi_check = { ...comparison, review_backed: false };
    await page.reload();
    await expect(panel).toContainText("Other scores do not consistently support it");
    await expect(panel).not.toContainText("Check the receipt");
    await expect(title).toContainText("35%");

    multi_check = {
      ...comparison,
      agreement: true,
      ambiguous: false,
      plausible: 1,
      turns: 1,
      consensus: null,
      support: null,
      tools: { status: "insufficient" },
      stability: { status: "insufficient", distance: null },
    };
    await page.reload();
    await expect(panel).toContainText(
      "Only 1 of 3 consecutive replies qualify",
    );
    await expect(panel).toContainText(
      "Both scoring methods selected this model",
    );
    await expect(panel).toContainText("Too little tool data");
    await expect(panel).not.toContainText("three-turn-leader");
    await expect(panel).not.toContainText("the model changed");
    multi_check = null;
    await page.reload();
    await expect(title).toContainText("35%");
    await expect(panel).toBeHidden();
  } finally {
    await stop();
  }
});
