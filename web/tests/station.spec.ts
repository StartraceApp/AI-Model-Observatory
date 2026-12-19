import { test, expect } from "@playwright/test";
import { startLocalService } from "./local-service";

test("station keeps manual runs separate, estimates calls, stops, and reopens reports", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const model = "gpt-6.3-astra";
  const sol = "gpt-6.2-sol";
  const posts: any[] = [];
  const costs: Record<string, number> = {
    digital: 3,
    traceone: 1,
    tokenizer: 12,
    gray: 1,
    conversation: 3,
    tools: 3,
    route: 3,
    pair: 2,
  };
  const state = {
    model,
    config: {
      ready: true,
      busy: false,
      enabled: true,
      auto: true,
      used: 1,
      limit: 1,
      remaining: 0,
    },
    costs,
    extra_responses: { tools: 3 },
    trace_models: [model, sol],
    gray_models: [model],
    gray_generic: true,
    pair_models: ["gpt-6.2-astra", sol],
    jobs: [] as any[],
  };
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const capture = async (name: string, width: number, height: number) => {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => window.scrollTo(0, 0));
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      "width " + width,
    ).toBe(true);
    await page.screenshot({
      path: info.outputPath(name + ".png"),
      fullPage: true,
      animations: "disabled",
    });
  };
  try {
    await page.route("**/api/probes/station**", async (route) => {
      const req = route.request();
      if (req.method() === "POST") {
        const body = req.postDataJSON();
        posts.push(body);
        if (req.url().endsWith("/run")) {
          const results = Object.fromEntries(
            body.items.map((k: string) => [k, { status: "pending", calls: 0 }]),
          );
          const maximum = body.items.reduce(
            (sum: number, k: string) => sum + costs[k],
            0,
          );
          state.jobs.unshift({
            id: body.request_id,
            created_at: "2026-12-19T10:10:00Z",
            model: body.model,
            items: body.items,
            maximum,
            maximum_responses: maximum + 3,
            calls: 0,
            status: "running",
            results,
          });
          state.config.busy = true;
        } else if (req.url().endsWith("/stop")) {
          state.config.busy = false;
          state.jobs[0].status = "cancelled";
          for (const k of state.jobs[0].items)
            state.jobs[0].results[k].status = "cancelled";
        }
      }
      await route.fulfill({ json: state });
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await button("连接观测台").click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    await expect(page.locator(".st-estimate")).toContainText("26 轮");
    await expect(page.locator(".st-estimate")).toContainText("29 次响应");
    await expect(
      page.getByRole("checkbox", { name: "6.2 双模型辨别" }),
    ).toBeDisabled();
    await capture("light", 1440, 900);
    await capture("small", 320, 760);
    await page.emulateMedia({ colorScheme: "dark" });
    await capture("dark", 1240, 800);
    expect(posts).toHaveLength(0);
    await button("一键全检").click();
    await expect(button("停止体检")).toBeVisible();
    expect(posts).toHaveLength(1);
    expect(posts[0]).toEqual({
      model,
      items: Object.keys(costs).slice(0, 7),
      request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      confirmed: true,
    });
    await page.reload();
    await button("停止体检").click();
    await expect(button("返回选项")).toBeVisible();
    expect(posts[1]).toEqual({ job_id: posts[0].request_id });
    await button("返回选项").click();
    await page.getByLabel("选择型号").selectOption(sol);
    await expect(page.locator(".st-estimate")).toContainText("28 轮");
    await button("清空选择").click();
    await expect(button("检测所选")).toBeDisabled();
    await button("只选6.2 双模型辨别").click();
    await expect(page.locator(".st-estimate")).toContainText("2 轮");
    await page.getByRole("checkbox", { name: "多轮对话" }).check();
    await expect(page.locator(".st-estimate")).toContainText("5 轮");
    await button("检测所选").click();
    await expect(button("停止体检")).toBeVisible();
    expect(posts[2].items).toEqual(["conversation", "pair"]);
    expect(posts[2].model).toBe(sol);
    state.config.busy = false;
    Object.assign(state.jobs[0], {
      status: "complete",
      calls: 5,
      input_tokens: 1234,
      output_tokens: 450,
      results: {
        conversation: {
          status: "ok",
          calls: 3,
          data: {
            reported: [model],
            receipts: 3,
            mismatches: 3,
            leader: sol,
            share: 0.29,
          },
        },
        pair: {
          status: "ok",
          calls: 2,
          data: {
            reported: [sol],
            receipts: 2,
            mismatches: 0,
            leader: sol,
            share: 0.6,
          },
        },
      },
    });
    await expect(page.locator(".st-verdict")).toContainText("回执或分词有差异");
    await expect(page.locator(".st-verdict")).toContainText(sol);
    await expect(page.locator(".st-result").first()).toContainText(
      "回执 " + model,
    );
    await capture("report", 1320, 850);
    await button("返回选项").click();
    await page.locator(".st-history button").first().click();
    await expect(page.locator(".st-verdict")).toBeVisible();
    await page.getByLabel("语言").selectOption("en");
    await button("Back to tests").click();
    await capture("en", 360, 800);
    await button("Select all").click();
    await expect(button("Run all checks")).toBeEnabled();
    expect(posts).toHaveLength(3);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});
