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
        if (posts.length === 4) return route.fulfill({ status: 503, json: {} });
        if (req.url().endsWith("/run")) {
          await expect(page.locator(".st-cta[aria-busy=true]")).toBeDisabled();
          await expect(page.getByLabel("选择型号")).toBeDisabled();
          await expect(button("手动输入")).toBeDisabled();
          await expect(page.locator(".st-text")).toBeDisabled();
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
            maximum_responses: maximum + (body.items.includes("tools") ? 3 : 0),
            calls: 0,
            status: posts.length === 1 ? "scheduled" : "running",
            results,
          });
          state.config.busy = true;
        } else if (req.url().endsWith("/stop")) {
          await expect(button("正在停止…")).toBeDisabled();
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
    await expect(page.locator(".st-check")).toHaveCount(7);
    await expect(page.locator(".st-auto b")).toHaveText("自动复测");
    await expect(page.locator(".st-auto small")).toHaveText(
      "今日已用 1 / 1 组",
    );
    await expect(page.locator(".st-note")).toContainText("Codex 订阅额度");
    await expect(button("一键全检")).toBeEnabled();
    await expect(page.locator(".st-list")).not.toContainText("6.2 双模型辨别");
    await page.emulateMedia({ reducedMotion: "no-preference" });
    const dot = page.locator(".st-satellite");
    const arc = page.locator(".st-progress");
    const position = () => dot.evaluate((el) => getComputedStyle(el).transform);
    const rest = await position();
    await page.locator(".st-meter").hover();
    await expect(dot).toHaveCSS("animation-play-state", "paused");
    expect(await position()).toBe(rest);

    // Inspect both directions mid-transition without relying on a timer.
    const checkbox = page.getByRole("checkbox", { name: "多轮对话" });
    for (const target of [100 / 7, 0]) {
      await checkbox.click();
      const [mid, end] = await arc.evaluate((el) => {
        const offset = () => parseFloat(getComputedStyle(el).strokeDashoffset);
        const sweep = el
          .getAnimations()
          .find(
            (a) =>
              a instanceof CSSTransition &&
              a.transitionProperty === "stroke-dashoffset",
          );
        if (!sweep?.effect) throw Error("No progress transition");
        sweep.currentTime = Number(sweep.effect.getTiming().duration) / 2;
        const halfway = offset();
        sweep.finish();
        return [halfway, offset()];
      });
      expect(mid).toBeGreaterThan(0);
      expect(mid).toBeLessThan(100 / 7);
      expect(end).toBeCloseTo(target, 3);
      expect(await position()).toBe(rest);
    }
    await capture("light", 1440, 900);
    await capture("small", 320, 760);
    await page.emulateMedia({ colorScheme: "dark" });
    await capture("dark", 1240, 800);
    expect(posts).toHaveLength(0);
    await button("一键全检").click();
    await expect(button("停止体检")).toBeVisible();
    await expect(page.locator(".st-launch")).toContainText("等待开始");
    await expect(dot).toHaveCSS("animation-play-state", "paused");
    state.jobs[0].status = "running";
    await expect(dot).toHaveCSS("animation-play-state", "running");
    await expect.poll(position).not.toBe(rest);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toEqual({
      model,
      items: Object.keys(costs),
      request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      confirmed: true,
    });
    await page.reload();
    await button("停止体检").click();
    await expect(button("返回选项")).toBeVisible();
    await expect(dot).toHaveCSS("animation-play-state", "paused");
    expect(posts[1]).toEqual({ job_id: posts[0].request_id });
    await button("返回选项").click();
    await page.getByLabel("选择型号").selectOption(sol);
    await expect(page.locator(".st-estimate")).toContainText("26 轮");
    await expect(page.locator(".st-estimate")).toContainText("29 次响应");
    await expect(page.locator(".st-list")).not.toContainText("6.2 双模型辨别");
    await button("清空选择").click();
    await expect(button("检测所选")).toBeDisabled();
    await expect(page.locator(".st-note")).toContainText("先勾选");
    await button("只选路由稳定性").click();
    await expect(page.locator(".st-estimate")).toContainText("3 轮");
    await page.getByRole("checkbox", { name: "多轮对话" }).check();
    await expect(page.locator(".st-estimate")).toContainText("6 轮");
    await button("检测所选").click();
    await expect(button("停止体检")).toBeVisible();
    expect(posts[2].items).toEqual(["conversation", "route"]);
    expect(posts[2].model).toBe(sol);
    state.config.busy = false;
    Object.assign(state.jobs[0], {
      status: "complete",
      calls: 6,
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
        route: {
          status: "ok",
          calls: 3,
          data: {
            reported: [sol],
            receipts: 3,
            mismatches: 0,
            leader: sol,
            share: 0.6,
          },
        },
      },
    });
    await expect(page.locator(".st-verdict")).toContainText(
      "3/6 份与所选型号不符",
    );
    await expect(page.locator(".st-verdict")).toHaveAttribute(
      "data-warn",
      "true",
    );
    await expect(page.locator(".st-verdict")).toContainText(sol);
    await expect(dot).toHaveCSS("animation-play-state", "paused");
    await expect(page.locator(".st-result")).toHaveCount(2);
    await expect(page.locator(".st-result").first()).toContainText(
      "回执有差异",
    );
    await expect(page.locator(".st-list")).not.toContainText("难以区分");
    await expect(page.locator(".st-result").first()).toContainText(
      "回执 " + model,
    );
    await capture("report", 1320, 850);
    await button("返回选项").click();
    await page.locator(".st-history button").first().click();
    await expect(page.locator(".st-verdict")).toBeVisible();
    await expect(dot).toHaveCSS("animation-play-state", "paused");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(dot).toHaveCSS("animation-name", "none");
    await expect(arc).toHaveCSS("transition-duration", "0s");
    await page.getByLabel("语言").selectOption("en");
    await button("Back to tests").click();
    await capture("en", 360, 800);
    await button("Select all").click();
    await expect(button("Run all checks")).toBeEnabled();
    expect(posts).toHaveLength(3);
    const refreshed = page.waitForResponse(
      (r) =>
        r.url() === url + "/api/probes/station" &&
        r.request().method() === "GET",
    );
    await button("Run all checks").click();
    await expect(page.locator(".st-error")).toContainText("Unconfirmed");
    await refreshed;
    await expect(button("Run all checks")).toBeEnabled();
    expect(posts).toHaveLength(4);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});

test("receipts count final responses only and correlated text tests never vote against probes", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const model = "gpt-6.3-astra",
    other = "gpt-6.1-terra";
  const costs = {
    digital: 3,
    traceone: 1,
    tokenizer: 12,
    gray: 1,
    conversation: 3,
    tools: 3,
    route: 3,
  };
  const ok = (calls: number, data: object) => ({ status: "ok", calls, data });
  const result = {
    receipts: 3,
    turns: 3,
    scored: 3,
    support: 3,
    mismatches: 0,
    reported: [model],
    leader: other,
  };
  const full = {
    id: "a".repeat(32),
    created_at: "2026-12-19T10:10:00Z",
    model,
    calls: 26,
    maximum: 26,
    status: "complete",
    items: Object.keys(costs),
    number_comparison: {
      model,
      prior_lead: "gpt-6.2-sol",
      current_lead: model,
    },
    verdict: {
      status: "supported",
      model,
      summary: "两项专用指纹指向同一型号，仍有可能是未收录的近似型号。",
      summary_en:
        "Both probes agree. A similar unlisted model remains possible.",
    },
    results: {
      digital: ok(3, { ranking: [{ model, share: 0.976 }] }),
      traceone: ok(1, { label: model, used: 48, partial: false }),
      tokenizer: ok(12, { match: true, family: "o200k" }),
      gray: ok(1, {
        groups: {
          recent: { correct: 0, total: 7 },
          control: { correct: 3, total: 3 },
          sanity: { correct: 2, total: 2 },
        },
      }),
      conversation: ok(3, {
        ...result,
        support: 1,
        share: 0.187559,
        weak: true,
        weak_turns: 2,
      }),
      tools: ok(3, {
        ...result,
        share: 0.252892,
        responses: 6,
        recovered: true,
      }),
      route: ok(3, {
        ...result,
        leader: "gpt-6.2-astra",
        changed: false,
        divergence: 0.05948,
        share: 0.272712,
      }),
    },
  };
  const incomplete = {
    ...full,
    id: "b".repeat(32),
    items: ["conversation"],
    calls: 3,
    maximum: 3,
    status: "partial",
    results: {
      conversation: {
        status: "insufficient",
        calls: 3,
        data: { ...result, receipts: 2 },
      },
    },
  };
  const empty = {
    ...incomplete,
    id: "c".repeat(32),
    results: {
      conversation: {
        status: "insufficient",
        calls: 3,
        data: { ...result, receipts: 0, reported: [] },
      },
    },
  };
  const tokenizer = {
    ...full,
    id: "d".repeat(32),
    items: ["tokenizer"],
    calls: 12,
    maximum: 12,
    results: { tokenizer: ok(12, { family: "o200k", match: false }) },
  };
  const legacy = {
    ...full,
    id: "e".repeat(32),
    model: "gpt-6.2-sol",
    items: ["pair"],
    calls: 2,
    maximum: 2,
    results: {
      pair: ok(2, {
        receipts: 2,
        turns: 2,
        reported: ["gpt-6.2-sol"],
        mismatches: 0,
        leader: "gpt-6.2-sol",
        share: 0.63,
      }),
    },
  };
  const luna = "gpt-5.6-luna";
  const receipt = { reported: [model], mismatches: 0 };
  const differing = {
    ...full,
    id: "f".repeat(32),
    items: ["digital", "traceone"],
    calls: 4,
    maximum: 4,
    number_comparison: undefined,
    verdict: { ...full.verdict, model: luna },
    results: {
      digital: ok(3, {
        ranking: [{ model: luna, share: 0.79 }],
        ...receipt,
        receipts: 3,
        receipt_total: 3,
      }),
      traceone: ok(1, {
        label: luna,
        ...receipt,
        receipts: 1,
        receipt_total: 1,
      }),
    },
  };
  const partialReceipts = {
    ...differing,
    id: "1".repeat(32),
    results: {
      digital: ok(3, {
        ranking: [{ model: luna, share: 0.79 }],
        ...receipt,
        receipts: 1,
        receipt_total: 3,
      }),
      traceone: ok(1, {
        label: luna,
        reported: [],
        mismatches: 0,
        receipts: 0,
        receipt_total: 1,
      }),
    },
  };
  const writes: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    await page.route("**/api/probes/station**", async (route) => {
      if (route.request().method() !== "GET")
        writes.push(route.request().method());
      await route.fulfill({
        json: {
          model,
          config: { ready: true, busy: false, auto: false },
          costs,
          extra_responses: { tools: 3 },
          trace_models: [model],
          gray_models: [],
          gray_generic: true,
          jobs: [
            full,
            incomplete,
            empty,
            tokenizer,
            legacy,
            differing,
            partialReceipts,
          ],
        },
      });
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    const jobs = page.locator(".st-history button"),
      verdict = page.locator(".st-verdict");
    await jobs.first().click();
    await expect(verdict).toContainText("9/9 份与所选型号一致");
    await expect(verdict).toContainText("文本测试回执");
    const summary = page.locator(".st-comparison");
    const receipts = summary.locator("div").nth(1);
    await expect(receipts).toContainText("未记录回执");
    await expect(receipts).not.toContainText(model);
    await expect(page.locator(".st-assessment")).toContainText("最像 " + model);
    await expect(page.locator(".st-assessment")).toContainText(
      "这次的数字题更像 " + model + "，上次更像 gpt-6.2-sol",
    );
    await expect(page.locator(".st-assessment")).not.toContainText(other);
    await expect(verdict).toHaveAttribute("data-warn", "false");
    await expect(verdict).not.toContainText(other);
    await expect(page.locator(".st-list")).not.toContainText(
      /最常匹配|多项结论并列|建议单独复测/,
    );
    const group = page.locator(".st-group");
    await expect(group.locator("h3")).toHaveText([
      "专用指纹",
      "文本特征",
      "辅助检查",
    ]);
    await expect(group.first().locator(".st-result")).toHaveCount(2);
    await expect(group.first()).toContainText(model + " · 97.6%");
    const text = group.nth(1);
    await expect(text.locator(".st-result")).toHaveCount(3);
    await expect(text.locator('[data-state="weak"]')).toContainText(
      "2 轮难以区分",
    );
    await expect(text.locator(".st-result").first()).toContainText(
      "1/3 轮排第一",
    );
    await expect(text.locator(".st-result").nth(1)).not.toContainText(
      "难以区分",
    );
    await expect(text.locator(".st-result").last()).toContainText(
      "gpt-6.2-astra · 27.3%",
    );
    await expect(group.last()).toContainText("近期 0/7");
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({
      path: info.outputPath("receipt-groups.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.getByLabel("语言").selectOption("en");
    await expect(verdict).toContainText("9/9 match the selected model");
    await expect(page.locator(".st-assessment")).toContainText(
      "Both probes agree.",
    );
    await expect(text.locator('[data-state="weak"]')).toContainText(
      "Ambiguous",
    );
    await page.setViewportSize({ width: 320, height: 800 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await page.screenshot({
      path: info.outputPath("receipt-groups-en-mobile.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.getByLabel("Language").selectOption("zh-CN");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await jobs.nth(1).click();
    await expect(verdict).toContainText("2/2 份与所选型号一致");
    await expect(verdict).toContainText("1 轮未核对");
    await expect(verdict).toHaveAttribute("data-warn", "false");
    await jobs.nth(2).click();
    await expect(verdict).toContainText("未捕获可核对的回执");
    await expect(verdict).not.toContainText("一致");
    await jobs.nth(3).click();
    await expect(verdict).toHaveCount(0);
    await expect(page.locator(".st-result")).toContainText("分词不符");
    await jobs.nth(4).click();
    await expect(verdict).toContainText("2/2 份与所选型号一致");
    await expect(page.locator(".st-result")).toContainText(
      "6.2 双模型辨别（历史）",
    );
    await expect(page.locator(".st-result")).toContainText(
      "gpt-6.2-sol · 63.0%",
    );
    await jobs.nth(5).click();
    await expect(verdict).toHaveCount(0);
    await expect(summary.locator("div").first()).toContainText(model);
    await expect(receipts.locator("dd")).toHaveText([
      "数字指纹 · 3/3" + model,
      "TraceOne · 1/1" + model,
    ]);
    await expect(page.locator(".st-assessment")).toHaveAttribute(
      "data-different",
      "true",
    );
    await expect(summary).toContainText("最像 " + luna);
    await expect(summary).toContainText("两项指纹都指向其他型号");
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.locator(".station").screenshot({
      path: info.outputPath("same-receipt-different-probes.png"),
    });
    await page.setViewportSize({ width: 320, height: 800 });
    await jobs.nth(6).click();
    await expect(receipts.locator("dd")).toHaveText([
      "数字指纹 · 1/3" + model,
      "TraceOne · 0/1未捕获回执",
    ]);
    await expect(summary).toContainText("最像 " + luna);
    await expect(page.locator(".st-assessment")).toContainText(
      "回执不参与指纹判断",
    );
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    expect(writes).toEqual([]);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});

test("same-name checks share one TraceOne turn and flag a repeated shift", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const model = "gpt-6.3-astra";
  const baseline_at = "2026-12-20T10:10:00Z";
  const counts = { baseline: 5, recent: 5, baseline_at };
  const snapshot = {
    model,
    config: { ready: true, busy: false, auto: false },
    costs: {
      digital: 3,
      traceone: 1,
      continuity: 5,
      tokenizer: 12,
      gray: 1,
      conversation: 3,
      tools: 3,
      route: 3,
    },
    extra_responses: { tools: 3 },
    trace_models: [model],
    gray_models: [],
    gray_generic: true,
    continuity: { [model]: { status: "baseline", ...counts } },
    jobs: [
      {
        id: "f".repeat(32),
        created_at: "2026-12-21T10:10:00Z",
        model,
        items: ["continuity"],
        status: "complete",
        calls: 5,
        maximum: 5,
        maximum_responses: 5,
        results: {
          continuity: {
            status: "ok",
            calls: 5,
            data: {
              status: "changed",
              risk: "repeated",
              shifted: 3,
              ...counts,
            },
          },
        },
      },
    ],
  };
  const writes: string[] = [];
  try {
    await page.route("**/api/probes/station**", async (route) => {
      if (route.request().method() !== "GET")
        writes.push(route.request().method());
      await route.fulfill({ json: snapshot });
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    const estimate = page.locator(".st-estimate");
    const continuity = page.getByRole("checkbox", { name: "同名灰测" });
    const trace = page.getByRole("checkbox", { name: "TraceOne" });
    await expect(page.locator(".st-check")).toHaveCount(8);
    await expect(continuity).toBeChecked();
    await expect(trace).toBeChecked();
    await expect(estimate).toContainText("30 轮");
    await expect(estimate).toContainText("33 次响应");
    await expect(page.locator(".st-history")).toContainText("疑似变化");
    await page.setViewportSize({ width: 1366, height: 880 });
    await page.locator(".station").screenshot({
      path: info.outputPath("fixed.png"),
      animations: "disabled",
    });
    await continuity.uncheck();
    await expect(estimate).toContainText("26 轮");
    await expect(estimate).toContainText("29 次响应");
    await page.getByRole("button", { name: "只选同名灰测" }).click();
    await expect(continuity).toBeChecked();
    await expect(trace).not.toBeChecked();
    await expect(estimate).toContainText("5 轮");
    await trace.check();
    await expect(estimate).toContainText("5 轮");
    await page.locator(".st-history button").first().click();
    const result = page.locator(".st-result");
    await expect(result).toContainText("同名灰测");
    await expect(result).toContainText("疑似变化");
    for (const width of [1366, 390]) {
      await page.setViewportSize({ width, height: 900 });
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      ).toBe(true);
      await page.locator(".station").screenshot({
        path: info.outputPath("fixed-" + width + ".png"),
        animations: "disabled",
      });
    }
    expect(writes).toEqual([]);
  } finally {
    await stop();
  }
});
