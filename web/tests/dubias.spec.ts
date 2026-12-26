import { test, expect } from "@playwright/test";
import { startLocalService } from "./local-service";

test("automatic fingerprints score three local or website answers without copy and paste", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  const actions: { path: string; body: any }[] = [];
  const station: any = {
    model: "gpt-6.3-astra",
    config: { ready: true, busy: false },
    trace_models: ["gpt-6.3-astra", "gpt-6.2-astra"],
    marked_models: ["gpt-6.2-sol"],
    jobs: [],
  };
  const remote: any = { ready: true, job: null };
  const result = {
    status: "ok",
    valid: 3,
    counts: [263, 287, 310],
    ranking: [
      { model: "Example beta", score: 5, share: 0.721 },
      { model: "Example alpha", score: 4, share: 0.221 },
      { model: "Example preview", score: 1, share: 0.038 },
    ],
  };
  const webURL = "https://chat.example.test/c/new";
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const model = page.getByLabel("模型名称", { exact: true });
  const site = page.getByLabel("新对话地址", { exact: true });
  const panel = page.locator(".web-probe");
  const capture = async (name: string, width: number) => {
    await page.setViewportSize({ width, height: 890 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await panel.screenshot({
      animations: "disabled",
      path: info.outputPath(name + ".png"),
    });
  };
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (!r.url().startsWith(url + "/"))
      errors.push("unexpected external request");
  });
  try {
    await page.route("**/api/probes**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (req.method() === "GET" && path === "/api/probes")
        return route.continue();
      const local = path.startsWith("/api/probes/station");
      if (req.method() === "POST") {
        const body = req.postDataJSON();
        actions.push({ path, body });
        if (path === "/api/probes/station/run") {
          station.config.busy = true;
          station.jobs = [
            {
              id: "a".repeat(32),
              status: "scheduled",
              calls: 0,
              model: body.model,
              items: body.items,
              results: { digital: { status: "pending", calls: 0 } },
            },
          ];
        } else if (path === "/api/probes/station/stop") {
          await expect(button("正在停止…")).toBeDisabled();
          station.jobs[0].status = "cancelled";
          station.config.busy = false;
        } else if (path === "/api/probes/web/run") {
          if (body.mode === "models") {
            await expect(button("正在读取…")).toBeDisabled();
            await expect(button("开始检测")).toBeDisabled();
            await expect(button("提交中…")).toHaveCount(0);
          }
          remote.job = {
            ...body,
            id: body.request_id,
            status: "running",
            stage: "login",
            calls: 0,
            completed: 0,
            models: [],
            error: null,
            result: null,
          };
          if (body.mode === "models")
            Object.assign(remote.job, {
              status: "complete",
              stage: "done",
              models: ["Example alpha", "Example beta"],
            });
        } else if (path === "/api/probes/web/stop") {
          remote.job.status = "cancelled";
        } else errors.push("unexpected action " + path);
      }
      return route.fulfill({ json: local ? station : remote });
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await button("连接观测台").click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    await button("数字指纹").click();
    await expect(button("本机 Codex")).toHaveAttribute("aria-pressed", "true");
    await expect(button("手动比对")).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator("#digits-0")).toHaveCount(0);
    await expect(model).toHaveValue(station.model);
    expect(actions).toHaveLength(0);
    await capture("codex", 1366);
    await model.selectOption("gpt-6.2-sol");
    await button("开始检测").click();
    await expect(button("停止检测")).toBeEnabled();
    expect(actions[0]).toMatchObject({
      path: "/api/probes/station/run",
      body: {
        model: "gpt-6.2-sol",
        confirmed: true,
        items: ["digital"],
        request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      },
    });
    await button("停止检测").click();
    await expect(panel).toContainText("已停止");
    expect(actions[1]).toMatchObject({
      path: "/api/probes/station/stop",
      body: { job_id: "a".repeat(32) },
    });
    await button("其他网站").click();
    await page.getByLabel("网站类型").selectOption("librechat");
    await model.fill("Example beta");
    for (const bad of [
      "https://user@example.test",
      "https://chat.example.test/?x=1",
      "https://chat.example.test/#new",
      "file:///tmp/demo",
      url,
    ]) {
      await site.fill(bad);
      await expect(button("读取模型")).toBeDisabled();
      await expect(button("开始检测")).toBeDisabled();
      await expect(button("存为常用")).toBeDisabled();
    }
    await site.fill(webURL);
    await button("读取模型").click();
    await expect(panel).toContainText("模型已读取");
    expect(actions[2]).toMatchObject({
      path: "/api/probes/web/run",
      body: {
        url: webURL,
        site: "librechat",
        model: "",
        confirmed: true,
        mode: "models",
      },
    });
    await model.selectOption("Example beta");
    await button("存为常用").click();
    await page.getByLabel("常用网站").selectOption("-1");
    await expect(site).toHaveValue("");
    await page.getByLabel("常用网站").selectOption("0");
    await expect(site).toHaveValue(webURL);
    await expect(model).toHaveValue("Example beta");
    await capture("saved", 1366);
    await capture("mobile", 375);
    await button("开始检测").click();
    await expect(panel).toContainText("请在检测窗口登录");
    await expect(button("读取模型")).toBeDisabled();
    expect(actions[3]).toMatchObject({
      path: "/api/probes/web/run",
      body: {
        url: webURL,
        site: "librechat",
        model: "Example beta",
        confirmed: true,
        mode: "digital",
      },
    });
    Object.assign(remote.job, { stage: "receiving", calls: 2, completed: 1 });
    await page.reload();
    await expect(button("其他网站")).toHaveAttribute("aria-pressed", "true");
    await expect(panel).toContainText("已收答 1/3");
    await expect(model).toBeDisabled();
    await capture("running", 1366);
    Object.assign(remote.job, {
      status: "complete",
      stage: "done",
      calls: 3,
      completed: 3,
      result,
    });
    await expect(panel.locator(".probe-ranking")).toContainText("72.1%");
    await capture("result", 1366);
    await button("移出常用").click();
    await expect(page.getByLabel("常用网站")).toHaveCount(0);
    await button("开始检测").click();
    await button("停止检测").click();
    await expect(panel).toContainText("已停止");
    expect(actions[5]).toMatchObject({
      path: "/api/probes/web/stop",
      body: { job_id: remote.job.id },
    });
    await button("开始检测").click();
    await expect(panel).toContainText("请在检测窗口登录");
    Object.assign(remote.job, { status: "failed", error: "not_blank" });
    await expect(panel).toContainText("空白新对话");
    await page.getByLabel("语言").selectOption("en");
    await expect(panel).toContainText("blank new chat URL");
    await capture("error-en", 320);
    expect(actions).toHaveLength(7);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});

test("number challenges, explicit consent and independent tokenizer retests", async ({
  page,
  request,
}, info) => {
  test.setTimeout(90000);
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  const writes: unknown[] = [];
  const questions = [303, 316, 325].map((count) => ({
    count,
    prompt: "Output " + count + " integers.",
  }));
  const answers = questions.map(({ count }) =>
    Array.from({ length: count }, (_, i) => ((103 * i + count) % 355) + 1).join(
      " ",
    ),
  );
  const ticket = "c".repeat(32);
  const digital = {
    status: "ok",
    valid: 3,
    counts: questions.map((q) => q.count),
    ranking: [
      { model: "gpt-6.2-sol", score: 20, share: 0.875 },
      { model: "gpt-6.2-astra", score: 8, share: 0.079 },
      { model: "gpt-6.3-astra", score: 1, share: 0.031 },
    ],
  };
  const config = {
    auto: false,
    enabled: false,
    limit: 1,
    used: 0,
    remaining: 1,
    screen_activity: { checked: 12, limited: 0, unsupported: 1, busy: 0 },
    ready: true,
    reason: null,
    channel: "codex_cli",
    receipt: "restart",
  };
  const job = {
    id: "b".repeat(32),
    model: "gpt-6.2-sol",
    reason: "new_fingerprint",
    created_at: new Date().toISOString(),
    status: "queued",
    input_tokens: 0,
    output_tokens: 0,
    calls: 0,
    digital: null,
    tokenizer: null,
    fingerprint: "fp_0123456789",
    reply_id: "d".repeat(32),
    error: null,
  };
  const finished = {
    ...job,
    id: "a".repeat(32),
    reason: "repeated_mismatch",
    status: "complete",
    calls: 15,
    input_tokens: 12452,
    output_tokens: 1556,
    digital,
    number_comparison: { model: job.model, prior_lead: job.model, current_lead: job.model },
    tokenizer: { status: "ok", family: "o200k_base", calls: 12, match: true },
  };
  const state = {
    backend_history: {
      receipts: 4,
      with_id: 3,
      conflicts: 0,
      unassigned: 0,
      changes: 2,
      events: [
        {
          reply_id: job.reply_id,
          at: job.created_at,
          request: job.model,
          model: job.model,
          kind: "return",
          before: "73542ed2c8053d571c85d712aa4ac397",
          after: "bc19ba97cbe016479903222bb1578db6",
        },
      ],
    },
    bank: {
      version: "1.0",
      revision: "abcdef",
      models: digital.ranking.map((row) => row.model),
      reference_count: 11250,
      tokenizer_classes: 3,
    },
    config,
    jobs: [
      finished,
      {
        ...job,
        id: "f".repeat(32),
        model: "gpt-6.2-astra",
        reason: "text_screen",
        status: "complete",
        screen_method: "repeated",
        screen_result: "mismatch",
        calls: 3,
        digital,
      },
      job,
    ],
  };
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (r) => {
    if (!r.url().startsWith(url + "/"))
      errors.push("unexpected external request");
  });
  try {
    await page.route("**/api/probes**", async (route) => {
      const req = route.request();
      if (req.method() === "POST") {
        const action = new URL(req.url()).pathname.split("/").at(-1);
        const body = req.postDataJSON();
        writes.push({ action, body });
        if (action === "challenges")
          return route.fulfill({ json: { ticket, questions } });
        if (action === "score") return route.fulfill({ json: digital });
        if (action === "config") {
          await expect(
            page.locator(".probe-access button[aria-busy=true]"),
          ).toBeDisabled();
          Object.assign(config, body, { remaining: body.limit - config.used });
        }
        if (action === "run") {
          const area = body.job_id ? ".probe-jobs" : ".probe-manual-run";
          await expect(
            page.locator(area + " button[aria-busy=true]"),
          ).toBeDisabled();
          if (body.job_id) job.status = "scheduled";
        }
      }
      return route.fulfill({ json: state });
    });
    await page.addInitScript(() =>
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (value: string) => {
            (window as any).copied = value;
          },
        },
      }),
    );
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    const button = (name: string) =>
      page.getByRole("button", { name, exact: true });
    const checkWidths = async (...widths: number[]) => {
      for (const width of widths) {
        await page.setViewportSize({ width, height: 900 });
        expect(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
          "page width at " + width,
        ).toBe(true);
      }
    };
    const screenshot = async (name: string) => {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({
        path: info.outputPath(name + ".png"),
        fullPage: true,
        animations: "disabled",
      });
    };
    await button("连接观测台").click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    await button("数字指纹").click();
    await button("手动比对").click();
    const score = button("比对数字指纹");
    for (const [i, answer] of answers.entries()) {
      await expect(score).toBeDisabled();
      await button("复制第 " + (i + 1) + " 道数字题").click();
      expect(await page.evaluate(() => (window as any).copied)).toEqual(
        questions[i].prompt,
      );
      await page.locator("#digits-" + i).fill(answer);
    }
    await score.click();
    await expect(page.locator(".probe-ranking:visible")).toContainText("87.5%");
    expect(writes.splice(0)).toEqual([
      { action: "challenges", body: {} },
      { action: "score", body: { ticket, answers } },
    ]);
    await checkWidths(320, 375, 768, 980, 1440);
    await screenshot("digits");
    await button("复测队列").click();
    const access = page.locator(".probe-access");
    const queue = page.locator(".probe-jobs");
    const history = page.locator(".probe-history");
    await expect(history.locator("summary")).toContainText(
      "4 条终稿回执中，3 条有可用指纹",
    );
    await history.locator("summary").click();
    await expect(history).toContainText("回到已见指纹");
    await expect(history.getByRole("link")).toHaveAttribute(
      "href",
      "#reply/" + job.reply_id + "?view=detail",
    );
    await checkWidths(320, 768, 1440);
    await screenshot("backend-changes");
    await history.locator("summary").click();
    await expect(page.locator(".probe-receipt")).toContainText("托盘");
    await expect(queue).toContainText("分词器与请求型号相符");
    await expect(queue).toContainText("和上次一样，数字题最像 gpt-6.2-sol");
    await expect(queue).toContainText("12,452");
    await expect(queue.getByRole("link").first()).toHaveAttribute(
      "href",
      "#reply/" + job.reply_id + "?view=detail",
    );
    await expect(access.getByRole("checkbox").last()).toBeDisabled();
    await expect(page.locator("#probe-model")).toHaveCount(0);
    await access.getByRole("checkbox").first().check();
    const budget = page.locator(".probe-budget");
    await expect(budget).not.toContainText("今日自动复测");
    await expect(access.locator(".probe-warning")).toHaveCount(0);
    await access.getByLabel("发现异常时自动复测").check();
    const confirmFirst = access.getByLabel("先复测，再提醒");
    await expect(confirmFirst).not.toBeChecked();
    await confirmFirst.check();
    await expect(access).toContainText("只发 3 道数字题");
    await access.getByLabel("自动检测数字指纹").uncheck();
    await expect(access).toContainText("暂停筛查");
    await expect(confirmFirst).toBeChecked();
    await access.getByLabel("自动检测数字指纹").check();
    await expect(access).not.toContainText("暂停筛查");
    await access.locator("select").selectOption("2");
    await expect(access).toContainText("30 次请求");
    expect(writes).toEqual([]);
    await checkWidths(320, 375, 768, 980, 1440);
    await screenshot("consent");
    await button("确认自动复测").click();
    await expect(confirmFirst).toBeChecked();
    await expect(access).toContainText("今日已筛查 12 条回复");
    await expect(access).toContainText("缺少独立参照，跳过 1 次");
    const screenJob = queue.locator(".probe-job").filter({ hasText: "复测不符" });
    await screenJob.locator("summary").click();
    await expect(screenJob).toContainText("已调用 3 次");
    await expect(screenJob).toContainText("不能证明原回复换模");
    await expect(screenJob).toContainText("连续两条回复");
    await expect(screenJob.getByRole("button", { name: "复测此项" })).toHaveCount(0);
    await screenshot("screened-retest");
    await expect(page.locator(".probe-manual-run")).toContainText(
      "使用 Codex 订阅，最多发送 15 次请求。",
    );
    const model = page.locator("#probe-model");
    await model.fill("gpt-6.2-sol");
    await button("开始复测").click();
    await expect(budget).toContainText("今日自动复测");
    await expect(budget.locator("b")).toHaveText("0 / 2 组");
    await page.locator(".probe-job summary").last().click();
    await button("复测此项").click();
    await expect(model).toBeDisabled();
    await expect(queue).toContainText("已排期");
    await expect(budget.locator("b")).toHaveText("0 / 2 组");
    expect(writes).toEqual([
      {
        action: "config",
        body: {
          enabled: true,
          auto: true,
          digital: true,
          screening: true,
          tokenizer: true,
          limit: 2,
        },
      },
      { action: "run", body: { model: "gpt-6.2-sol" } },
      { action: "run", body: { job_id: job.id } },
    ]);
    await page.emulateMedia({ colorScheme: "dark" });
    await screenshot("queue");
    await page.getByLabel("语言").selectOption("en");
    await expect(queue).toContainText("Tokenizer check");
    await checkWidths(1440, 1000, 870, 768, 390, 320);
    await screenshot("queue-mobile");
    await button("Number fingerprint").click();
    await expect(page.locator("#digits-0")).toHaveValue(answers[0]);
    await checkWidths(1440, 1000, 870, 768, 390, 320);
    await screenshot("digits-mobile");
    await page.getByLabel("Language").selectOption("zh-CN");
    await checkWidths(1440);
    const partial = {
      status: "partial",
      error: "insufficient",
      tokenizer: {
        status: "insufficient",
        calls: 12,
        family: null,
        match: null,
      },
    };
    Object.assign(finished, partial);
    await button("复测队列").click();
    await expect(queue.locator(".probe-tokenizer").first()).toContainText(
      "前后对照未通过",
    );
    await expect(queue.locator(".probe-ranking").first()).toContainText(
      "87.5%",
    );
    await screenshot("drift");
    await button("数字指纹").click();
    Object.assign(finished.tokenizer, { reason: "invalid_count" });
    await button("复测队列").click();
    await expect(queue.locator(".probe-tokenizer").first()).toContainText(
      "未取得有效的输入 token 数",
    );
    await button("数字指纹").click();
    Object.assign(finished.tokenizer, { reason: "baseline_drift", calls: 10 });
    await button("复测队列").click();
    await expect(queue.locator(".probe-tokenizer").first()).toContainText(
      "前后对照未通过",
    );
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});

test("bundled bank generates and scores three prompts offline without any request to a model", async ({
  page,
  request,
}, info) => {
  test.setTimeout(60000);
  const { url, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    await page.route("**/api/probes**", async (route) => {
      const name = new URL(route.request().url()).pathname.split("/").at(-1);
      if (
        (["station", "web"].includes(name!) &&
          route.request().method() === "GET") ||
        name === "probes" ||
        name === "score" ||
        name === "challenges"
      )
        return route.continue();
      errors.push("unexpected probe request");
      return route.abort();
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await page.getByRole("link", { name: "模型体检站" }).click();
    const questions = page.waitForResponse(url + "/api/probes/challenges");
    await page.getByRole("button", { name: "数字指纹", exact: true }).click();
    await expect(page.locator(".probe-bank")).toContainText("Dubias");
    await page.getByRole("button", { name: "手动比对", exact: true }).click();
    const payload = await (await questions).json();
    expect(payload.questions).toHaveLength(3);
    await page.locator(".probe-bank summary").click();
    await expect(page.locator(".probe-bank")).toContainText("gpt-6.2-sol");
    await page.locator(".probe-bank summary").click();
    for (const [i, question] of payload.questions.entries()) {
      await expect(
        page.locator(".probe-question details textarea").nth(i),
      ).toHaveValue(question.prompt);
      await expect(page.locator(".probe-question label").nth(i)).toContainText(
        String(question.count),
      );
      await page.locator("#digits-" + i).fill("5 7");
    }
    const response = page.waitForResponse(url + "/api/probes/score");
    await page.getByRole("button", { name: "比对数字指纹" }).click();
    expect((await response).ok()).toBeTruthy();
    await expect(page.locator(".probe-ranking")).toContainText("有效样本不足");
    await expect(page.locator(".probe-ranking progress")).toHaveCount(0);
    const trace = page.locator(".probe-trace");
    await trace.locator("summary").click();
    await expect(trace).toContainText("11 款型号");
    await expect(page.locator("#trace-prompt")).toHaveValue(
      /^Return exactly one JSON array/,
    );
    await page.locator("#trace-response").fill("[]");
    await trace.getByRole("button", { name: "本机比对 TraceOne" }).click();
    await expect(trace.getByRole("status")).toContainText("无法解析答卷");
    await expect(trace).not.toContainText("已完成比对");
    await trace.getByRole("button", { name: "清空答卷" }).click();
    await expect(page.locator("#trace-response")).toHaveValue("");
    for (const width of [320, 1280]) {
      await page.setViewportSize({ width, height: 880 });
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth - innerWidth,
        ),
      ).toBeLessThanOrEqual(1);
    }
    await trace.screenshot({
      path: info.outputPath("trace-local.png"),
      animations: "disabled",
    });
    await page.getByRole("button", { name: "复测队列" }).click();
    await expect(page.locator(".probe-access")).toContainText("仅记录");
    await expect(
      page.locator(".probe-access input:checked:enabled"),
    ).toHaveCount(0);
    const traceToggle = page.getByRole("checkbox", {
      name: "自动检测 TraceOne",
    });
    await expect(traceToggle).toBeDisabled();
    await expect(traceToggle).not.toBeChecked();
    await expect(page.locator(".probe-manual-run")).toHaveCount(0);
    await page.screenshot({
      path: info.outputPath("local-queue.png"),
      fullPage: true,
      animations: "disabled",
    });
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});
