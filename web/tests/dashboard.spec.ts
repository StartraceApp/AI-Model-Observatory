import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { startLocalService } from "./local-service";

test("paired dashboard, real SQLite, live updates, review, settings, small viewport", async ({
  page,
  request,
}, info) => {
  const { url, env, python, run, stop } = await startLocalService(request);
  const errors: string[] = [];
  let rolloutRequests = 0;
  page.on("request", (r) => {
    if (r.url() === url + "/api/codex-rollouts") rolloutRequests++;
  });
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    await page.goto(url);
    await expect(page.getByLabel("语言")).toHaveValue("zh-CN");
    await page.getByLabel("语言").selectOption("en");
    await expect(
      page.getByRole("heading", { name: "Connect to your observatory" }),
    ).toBeVisible();
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.getByLabel("Pairing code")).toBeVisible();
    await page.getByLabel("Language").selectOption("zh-CN");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    await expect(page.getByRole("heading", { name: "监控概览" })).toBeVisible();
    const topbar = page.locator(".mh-topbar");
    const mainNav = topbar.locator(".mh-nav");
    const overviewLink = mainNav.getByRole("link", { name: "监控概览" });
    const timelineLink = mainNav.getByRole("link", { name: "会话时间线" });
    const analysisLink = mainNav.getByRole("link", { name: "详细分析" });
    const settings = page.locator('a[href="#analysis-settings"]');
    const analysisNav = page.locator(".analysis-nav");
    const originalTopbar = await topbar.elementHandle();
    const checkNavigation = async (name: string) => {
      const active = mainNav.locator('span[aria-current="page"]');
      await expect(active).toHaveText(name);
      await expect(mainNav.locator('[aria-current="page"]')).toHaveCount(1);
      await expect(mainNav.getByRole("link")).toHaveCount(3);
      await expect(mainNav.getByRole("link", {name: "模型体检站"})).toHaveAttribute("href", "#checkup");
      await expect(mainNav.getByRole("link", { name, exact: true })).toHaveCount(0);
      await expect(active).not.toHaveAttribute("href");
      await expect(active).toHaveJSProperty("tabIndex", -1);
      await expect(settings).toHaveCount(1);
      await expect(topbar.getByRole("link", { name: "数据与设置" })).toBeVisible();
      await expect(page.getByRole("button", { name: "数据与设置" })).toHaveCount(0);
      expect(await topbar.evaluate((bar, original) => bar === original, originalTopbar)).toBe(true);
    };
    const checkAnalysis = async (name: string) => {
      const current = analysisNav.locator('span[aria-current="page"]');
      await expect(current).toHaveText(name);
      await expect(current).toHaveJSProperty("tabIndex", -1);
      await expect(analysisNav.getByRole("button")).toHaveCount(4);
      await expect(analysisNav.getByRole("button", { name, exact: true })).toHaveCount(0);
    };
    await checkNavigation("监控概览");
    await expect(topbar.locator("span.orbit-brand")).toHaveCount(1);
    await expect(page.locator('a[href="#codex-monitor"]')).toHaveCount(0);
    await expect(page.locator('a[href="#analysis-timeline"]')).toHaveCount(1);
    await expect(page.locator('a[href="#analysis-monitor"]')).toHaveCount(0);
    await timelineLink.click();
    await expect(page).toHaveURL(/#analysis-timeline$/);
    await checkNavigation("会话时间线");
    await expect(page.locator(".nav")).toHaveCount(0);
    await expect(analysisNav).toHaveCount(0);
    await overviewLink.click();
    await checkNavigation("监控概览");
    await analysisLink.click();
    await checkNavigation("详细分析");
    await checkAnalysis("实时观测");
    await originalTopbar.dispose();
    await expect(page.getByText("等待第一条观测")).toBeVisible();
    await expect(page.getByText(/暂无完整的 Codex 任务记录/)).toBeVisible();
    const token = await page.evaluate(() => localStorage.getItem("amo"));
    const event = {
      event_id: "fixture",
      client: "chatgpt",
      source: "replay",
      conversation_id: "test",
      message_id: "reply",
      phase: "final",
      sequence: 1,
      observed_at: new Date().toISOString(),
      metadata: { model_slug: "fixture-only" },
      timing: { ttft_ms: 340, total_ms: 1100 },
      text: "Test fixture for viewing the dashboard.",
    };
    const res = await request.post(url + "/api/events", {
      headers: { Authorization: "Bearer " + token },
      data: event,
    });
    expect(res.status()).toBe(200);
    await expect(page.getByText("fixture-only").first()).toBeVisible();
    await page.screenshot({
      path: info.outputPath("replay.png"),
      fullPage: true,
    });
    await page.getByText("查看完整证据 →").click();
    await page.getByText("审核纳入候选").click();
    await expect(page.getByText("已审核")).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByLabel("语言").selectOption("en");
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "Live monitor", exact: true }),
    ).toBeVisible();
    await page.getByText("View full evidence →").click();
    const drawer = page.getByRole("dialog");
    await expect(drawer.locator("pre").first()).toContainText("fixture-only");
    await drawer
      .getByRole("button", { name: "Freeze this group’s baseline" })
      .click();
    const notice = drawer.getByRole("status");
    await expect(notice).toContainText(
      "This group needs more approved samples.",
    );
    await expect(notice).toBeInViewport();
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 1080, height: 365 });
    await page
      .getByRole("button", { name: "Performance and drift", exact: true })
      .click();
    await expect(
      page.getByRole("img", { name: "Response time · seconds" }),
    ).toBeVisible();
    await checkAnalysis("Performance and drift");
    await expect(settings).toBeInViewport();
    await page.getByRole("link", { name: "Data and settings", exact: true }).click();
    await expect(
      page.getByRole("heading", { name: "Data and settings", exact: true }),
    ).toBeInViewport();
    await expect(settings).toHaveCount(0);
    await expect(analysisNav).toHaveCount(0);
    await expect(mainNav.getByRole("link", { name: "Detailed analysis" })).toBeVisible();
    await expect(page.getByLabel("Enable active diagnostics")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByLabel("Language").selectOption("zh-CN");
    await timelineLink.click();
    await expect(page.getByRole("heading", { name: "会话时间线", exact: true })).toBeVisible();
    await analysisLink.click();
    await checkAnalysis("实时观测");
    for (const name of [
      "指纹分析",
      "性能与漂移",
      "事件中心",
      "数据与设置",
    ]) {
      if (name === "数据与设置") {
        await page.getByRole("link", { name, exact: true }).click();
      } else {
        await analysisNav.getByRole("button", { name, exact: true }).click();
        await checkAnalysis(name);
      }
      if (name === "指纹分析") {
        await page.getByRole("button", { name: "核查最近24小时" }).click();
        await expect(
          page.getByText("没有在线样本，网页链路待验证。"),
        ).toBeVisible();
        await expect(
          page.getByRole("heading", { name: "全库指纹覆盖" }),
        ).toBeVisible();
        await expect(page.getByText("未收到完整样本")).toBeVisible();
      }
      await expect(
        page.getByRole("heading", { name, exact: true }),
      ).toBeVisible();
    }
    await expect(page.getByText("全部筛选结果 · 特征和证据 · 不含原文")).toBeVisible();
    await expect(page.getByText(/原文开关只影响/)).toHaveCount(0);
    const checkConfirmation = async (text: string, control: () => Promise<void>) => {
      const prompt = page.waitForEvent("dialog");
      const pending = control();
      const dialog = await prompt;
      const message = dialog.message();
      await dialog.dismiss();
      await pending;
      expect(message).toContain(text);
    };
    const rawText = page.getByLabel("保存过滤后的问答原文");
    await expect(rawText).not.toBeChecked();
    await checkConfirmation("已有记录不受影响", () => rawText.click());
    await expect(rawText).not.toBeChecked();
    await checkConfirmation("独立备份和训练产物将保留", () =>
      page.getByRole("button", { name: "清空观测数据库" }).click(),
    );
    await page.getByLabel("启用主动诊断").click();
    await expect(page.getByLabel("启用主动诊断")).toBeChecked();
    await analysisLink.click();
    await page.getByRole("button", { name: "能力诊断", exact: true }).click();
    await page.getByText("生成题目").click();
    await expect(page.getByText("请求预算")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "实时观测" }).click();
    await expect(page.getByText("fixture-only").first()).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    // Display-only fixtures exercise long names and the eight-axis chart.
    // Do not insert synthetic scores into the diagnostics database.
    await page.route("**/api/state?*", async (route) => {
      const response = await route.fetch();
      const state = await response.json();
      state.diagnostics = Array.from({ length: 5 }, (_, index) =>
        [
          "math",
          "logic",
          "coding",
          "instruction",
          "context",
          "planning",
          "robustness",
          "tools",
        ].map((dimension, i) => ({
          client: "local",
          target: "未知来源 · fixture with a long display name " + index,
          dimension,
          difficulty: 2,
          split: "train",
          score: ((index + i) % 5) / 4,
          created: event.observed_at,
        })),
      ).flat();
      await route.fulfill({ response, json: state });
    });
    await page.reload();
    await page.getByLabel("语言").selectOption("en");
    await page
      .getByRole("button", { name: "Diagnostics", exact: true })
      .click();
    await expect(
      page.getByRole("cell", { name: /未知来源 · fixture/ }).first(),
    ).toBeAttached();
    const radar = page.getByRole("img", {
      name: "Mean scores across eight skills",
    });
    await expect(radar.locator("canvas")).toBeVisible();
    await radar.screenshot({ path: info.outputPath("radar-en-mobile.png") });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    // Only synthetic events and a deliberately invalid local grade are used.
    // Restore the real API after the chart-only fixture above.
    await page.unroute("**/api/state?*");
    await page.reload();
    await page.getByRole("button", { name: "Live monitor", exact: true }).click();
    const study = page.getByRole("region", {
      name: "Codex model monitor",
      exact: true,
    });
    const sendCodex = async (
      id: string,
      metadata: Record<string, unknown>,
      source = "live",
    ) => {
      const response = await request.post(url + "/api/events", {
        headers: { Authorization: "Bearer " + token },
        data: {
          ...event,
          client: "codex",
          source,
          event_id: id,
          message_id: id,
          observed_at: new Date().toISOString(),
          metadata,
          tools: [{ name: "command", status: "failed" }],
        },
      });
      expect(response.status()).toBe(200);
    };
    await sendCodex(
      "replayed",
      { configured_model: "excluded-replay" },
      "replay",
    );
    await sendCodex(
      "first",
      {
        configured_model: "configured-A",
        reasoning_effort: "high",
        client_version: "test-version",
        requested_model_slug: "requested",
        resolved_model_slug: "reported-B",
        input_tokens: 100,
        cached_input_tokens: 20,
        reasoning_output_tokens: 24,
        output_tokens: 60,
        tests_passed: 3,
        tests_failed: 0,
        tests_after_change_passed: 2,
        tests_after_change_failed: 0,
        assisted: true,
        mixed_configuration: true,
        reroute_count: 1,
      },
      "import",
    );
    await expect(study.getByText("reported-B", { exact: true })).toBeVisible({
      timeout: 10000,
    });
    await expect(study.getByText(/Subagent activity observed/)).toBeVisible();
    const groups = study.getByRole("table", { name: "Compare configurations" });
    await expect(groups).toContainText("configured-A");
    await expect(groups).toContainText("high · test-version");
    await expect(groups).toContainText("20%");
    await expect(groups).toContainText("24 / 60");
    await expect(groups).not.toContainText("excluded-replay");
    await study
      .getByText("Commands, file changes and tests", { exact: true })
      .click();
    await expect(
      study.getByRole("table", { name: "Commands, file changes and tests" }),
    ).toContainText("2 / 0");
    await sendCodex("second", {
      configured_model: "configured-only",
      reasoning_effort: "low",
    });
    await expect(study.getByText("No report observed")).toBeVisible({
      timeout: 10000,
    });
    await expect(groups.getByRole("row")).toHaveCount(3);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    await page.setViewportSize({ width: 1280, height: 850 });
    await study.screenshot({ path: info.outputPath("codex-study-en.png") });
    await expect(page.getByRole("button", { name: /diagnostics/i })).toHaveCount(1);
    await analysisNav.getByRole("button", { name: "Diagnostics", exact: true }).click();
    await checkAnalysis("Diagnostics");
    await page.getByRole("button", { name: "Generate item" }).click();
    await expect(page.getByLabel("Diagnostic client")).toHaveValue("codex");
    await page
      .getByPlaceholder("Model and settings for this run")
      .fill("fixture-manual-target");
    await page
      .getByPlaceholder("Paste the reply for this test")
      .fill("invalid");
    const graded = page.waitForResponse(
      (r) => r.url() === url + "/api/diagnostics/score",
    );
    await page.getByRole("button", { name: "Score locally" }).click();
    expect((await graded).status()).toBe(200);
    await page
      .getByRole("button", { name: "Live monitor", exact: true })
      .click();
    await study
      .getByRole("button", { name: /Active diagnostic scores/ })
      .click();
    const currentStudy = study.locator('.study-switch span[aria-current="true"]');
    await expect(currentStudy).toContainText("Active diagnostic scores");
    await expect(currentStudy).toHaveJSProperty("tabIndex", -1);
    await expect(study.getByRole("button", { name: /Active diagnostic scores/ })).toHaveCount(0);
    const grades = study.getByRole("table", {
      name: "Active diagnostic scores",
    });
    await expect(grades).toContainText("fixture-manual-target");
    await expect(grades).toContainText("0%");
    await expect(grades).not.toContainText("configured-A");
    await page.getByLabel("Language").selectOption("zh-CN");
    await expect(
      page.getByRole("table", { name: "主动诊断成绩" }),
    ).toContainText("fixture-manual-target");
    // Seed the isolated SQLite database to exercise the real desktop trial projection.
    const trial = {
      created: event.observed_at,
      configured: "desktop-fixture",
      effort: "high",
      client_version: "fixture-version",
      reported: null,
      dimension: "coding",
      seed: 7512,
      score: 0.75,
      status: "graded",
      elapsed_ms: 3210,
      ttft_ms: 0,
      input_tokens: 2048,
      cached_input_tokens: 1024,
      output_tokens: 256,
      reasoning_tokens: 128,
      tool_count: 0,
      passed: 3,
      total: 4,
    };
    const trialsFixture = [
      trial,
      {
        ...trial,
        dimension: "math",
        reported: "report-only",
        passed: true,
        total: 1,
        score: 1,
      },
      {
        ...trial,
        dimension: "coding",
        seed: 0,
        ttft_ms: null,
        output_tokens: null,
        reasoning_tokens: null,
        score: null,
        status: "sandbox_required",
        passed: null,
        total: null,
      },
    ];
    execFileSync(
      python,
      [
        "-c",
        `
import json,sys
from amo.storage import Store,dump
with Store().db(True) as db:
    for row in json.load(sys.stdin):
        row.update(source="desktop_trial",client="codex",target="desktop-fixture",difficulty=2,split="validation",version=1,
                   details={"passed":row.pop("passed"),"total":row.pop("total")})
        db.execute("INSERT INTO diagnostics(created,result) VALUES (?,?)",(row.pop("created"),dump(row)))
`,
      ],
      { env, input: JSON.stringify(trialsFixture) },
    );
    await page.reload();
    await page.getByRole("button", { name: /主动诊断成绩/ }).click();
    const trials = page.getByRole("table", { name: "逐题用量与耗时" });
    const coding = trials.getByRole("row").filter({ hasText: "编程 · 7512" });
    await expect(coding).toContainText("desktop-fixture");
    await expect(coding.getByRole("cell").nth(1)).toHaveText("—");
    await expect(coding).toContainText("75%");
    await expect(coding).toContainText("3 / 4");
    await expect(coding).toContainText("0 / 3,210");
    await expect(coding).toContainText("2,048 / 1,024");
    await expect(coding).toContainText("256 / 128");
    await expect(coding.getByRole("cell").last()).toHaveText("0");
    const math = trials.getByRole("row").filter({ hasText: "数学 · 7512" });
    await expect(math).toContainText("report-only");
    await expect(math.getByRole("cell").nth(3)).toHaveText("—");
    await expect(trials).toContainText("需要隔离评分");
    await trials.screenshot({ path: info.outputPath("codex-trials-zh.png") });
    await page.getByLabel("语言").selectOption("en");
    await expect(
      page.getByRole("table", { name: "Usage and timing by item" }),
    ).toContainText("Sandbox required");
    await page.setViewportSize({ width: 390, height: 844 });
    // The chart ResizeObserver redraws its canvas after the viewport changes.
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
      )
      .toBeLessThanOrEqual(0);
    expect(rolloutRequests).toBe(0);
    // Exercise the real endpoint against the temporary DB before using
    // response fixtures for client error states and malformed digest lengths.
    const auth = { Authorization: "Bearer " + token };
    const noSignal = await request.get(url + "/api/codex-rollouts", {
      headers: auth,
    });
    expect(noSignal.status()).toBe(200);
    const initialReport = await noSignal.json();
    expect(initialReport.summary.explicit_turns).toBe(0);
    expect(initialReport.model_behavior).toMatchObject({
      status: "insufficient",
      tested_groups: 0,
      flagged_groups: 0,
    });
    const sourceField =
      "thread/started.params.thread.daybreakProgramPropagationEnrolled";
    for (let i = 0; i < 2; i++) {
      const when = new Date(
        Date.parse(event.observed_at) + 10000 + i * 1000,
      ).toISOString();
      const observation = await request.post(url + "/api/events", {
        headers: auth,
        data: {
          ...event,
          client: "codex",
          source: "import",
          event_id: "rollout-fixture-" + i,
          conversation_id: "dedicated-rollout-fixture",
          message_id: "rollout-message-" + i,
          observed_at: when,
          timing: {
            started_at: new Date(Date.parse(when) - 500).toISOString(),
            ttft_ms: 20,
            total_ms: 500,
          },
          metadata: {
            configured_model: "fixture-configuration",
            reasoning_effort: "high",
            client_version: "fixture-v",
            rollout_audited: true,
            compaction_config_tag: (i ? "b" : "a").repeat(32),
            rollout_signals: [
              {
                kind: "assignment",
                experiment: "daybreak_program_propagation",
                value: i ? "enrolled" : "not_enrolled",
                source_field: sourceField,
                observed_at: when,
              },
            ],
          },
        },
      });
      expect(observation.status()).toBe(200);
    }
    await study
      .getByRole("button", { name: "Rollout evidence", exact: true })
      .click();
    await expect(
      study.getByRole("table", { name: "Explicit evidence timeline" }),
    ).toContainText(sourceField);
    const weekly = study.locator(".rollout-verdict + .weekly-behavior");
    await expect(weekly).toContainText(
      "Insufficient evidence for a weekly comparison",
    );
    await expect(weekly.locator("+ h4")).toHaveText(
      "Product experiments in observed turns",
    );
    await expect(
      study.getByText("Insufficient evidence of a model rollout"),
    ).toBeVisible();
    await expect(
      study.getByRole("table", { name: "Compatibility marker changes" }),
    ).toContainText("b".repeat(12));
    await study.getByRole("button", { name: /Everyday tasks/ }).click();
    await expect(currentStudy).toContainText("Everyday tasks");
    expect(rolloutRequests).toBe(1);
    const context = {
      configured: "fixture-config",
      effort: "high",
      version: "fixture-v",
      time: event.observed_at,
    };
    const signal = {
      ...context,
      experiment: "fixture-product-feature",
      previous: "off",
      value: "on",
      source_field: "fixture.assignment",
      kind: "assignment_change",
    };
    let scenario:
      "markers" | "explicit" | "no_difference" | "paused" | "unavailable" =
      "markers";
    await page.route("**/api/codex-rollouts", async (route) => {
      if (scenario === "paused") {
        await route.fulfill({ json: { enabled: false } });
        return;
      }
      if (scenario === "unavailable") {
        await route.fulfill({ status: 503, json: { detail: "unavailable" } });
        return;
      }
      const explicit = scenario === "explicit";
      await route.fulfill({
        json: {
          summary: {
            observed_turns: 6,
            explicit_turns: explicit ? 2 : 0,
            changes: explicit ? 1 : 0,
            first_seen: explicit ? context.time : null,
            coverage_start: context.time,
          },
          coverage: { eligible_turns: 6, audited_turns: 5 },
          signals: explicit
            ? [
                signal,
                {
                  ...signal,
                  kind: "assignment_observed",
                  previous: null,
                  value: false,
                },
                {
                  ...signal,
                  kind: "explicit_rollout",
                  previous: null,
                  value: 0,
                },
              ]
            : [],
          behavior: { suspected: 3, reported_switches: 2 },
          model_behavior: {
            reason: scenario === "markers" ? "panel_changed" : null,
            status: explicit
              ? "difference_observed"
              : scenario === "no_difference"
                ? "no_detected_difference"
                : "insufficient",
            prior_start: "2026-11-23T00:00:00Z",
            recent_start: "2026-11-30T00:00:00Z",
            week_end: "2026-12-07T00:00:00Z",
            prior_threads: 11,
            recent_threads: 13,
            tested_groups: scenario === "markers" ? 0 : 1,
            flagged_groups: explicit ? 1 : 0,
          },
          thread_notifications: {
            threads: 3,
            enrolled_threads: 2,
            not_enrolled_threads: 2,
            conflicting_threads: 1,
            source_field: "fixture.thread.enrolled",
            experiment: "fixture-notification-name",
          },
          markers: {
            audited_turns: 5,
            present_turns: 2,
            comparable_pairs: 1,
            changes: 1,
            items: [
              { ...context, previous: "deafbeeffeed", value: "a".repeat(64) },
            ],
          },
          limits: ["incomplete_parser_coverage", "absence_is_not_control"],
        },
      });
    });
    await study
      .getByRole("button", { name: "Rollout evidence", exact: true })
      .click();
    await expect(
      study.getByText("Insufficient evidence of a model rollout"),
    ).toBeVisible();
    const threads = study.locator(".rollout-notifications");
    await expect(
      study.getByText("Insufficient evidence for a weekly comparison"),
    ).toBeVisible();
    await expect(
      study.getByText(/Samples for a previously tested week changed/),
    ).toBeVisible();
    await expect(threads.getByRole("heading")).toHaveText(
      "Daybreak thread notifications",
    );
    await expect(
      threads.getByText("Threads with both values").locator("+dd"),
    ).toHaveText("1");
    await expect(threads).toContainText("fixture.thread.enrolled");
    const markerTable = study.getByRole("table", {
      name: "Compatibility marker changes",
    });
    await expect(markerTable).toContainText("deafbeeffeed");
    await expect(study).not.toContainText("a".repeat(64));
    await expect(
      study.getByText("Turns with a suspected behavioral change"),
    ).toContainText("3");
    expect(rolloutRequests).toBe(2);
    scenario = "explicit";
    await study.getByRole("button", { name: "Refresh evidence" }).click();
    await expect(
      study.getByText("Explicit assignment change recorded"),
    ).toBeVisible();
    await expect(
      study.getByText("Insufficient evidence of a model rollout"),
    ).toBeVisible();
    const explicitTimeline = study.getByRole("table", {
      name: "Explicit evidence timeline",
    });
    await expect(
      study.getByText(
        "Behavior distributions differed under the same configuration",
      ),
    ).toBeVisible();
    await expect(
      study.getByText("Distinct threads in the earlier window").locator("+dd"),
    ).toHaveText("11");
    await expect(
      study.getByText("Distinct threads in the later window").locator("+dd"),
    ).toHaveText("13");
    await expect(study.locator(".weekly-behavior")).toContainText(
      "Dec 7, 2026",
    );
    await expect(explicitTimeline).toContainText("Assignment changed");
    await expect(explicitTimeline).toContainText("Assignment observed");
    await expect(explicitTimeline).toContainText("Explicit rollout event");
    await expect(explicitTimeline).toContainText("false");
    expect(rolloutRequests).toBe(3);
    await page.getByLabel("Language").selectOption("zh-CN");
    const zhStudy = page.getByRole("region", {
      name: "Codex 模型观测",
      exact: true,
    });
    await expect(
      zhStudy.getByRole("table", { name: "按时间查看显式证据" }),
    ).toContainText("fixture-product-feature");
    await zhStudy.getByText("证据范围与限制").click();
    await expect(zhStudy.locator(".rollout-panel details li")).toHaveText([
      "部分轮次未由支持实验字段的解析器检查。",
    ]);
    expect(rolloutRequests).toBe(3);
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
      )
      .toBeLessThanOrEqual(0);
    await page.setViewportSize({ width: 1280, height: 850 });
    await zhStudy
      .locator(".rollout-panel")
      .screenshot({ path: info.outputPath("codex-rollouts-zh.png") });
    scenario = "no_difference";
    await zhStudy.getByRole("button", { name: "刷新线索" }).click();
    await expect(zhStudy.getByText("未检出同配置行为分布变化")).toBeVisible();
    await expect(zhStudy.getByText("模型灰测证据不足")).toBeVisible();
    scenario = "unavailable";
    await zhStudy.getByRole("button", { name: "刷新线索" }).click();
    await expect(
      zhStudy.locator(".rollout-panel").getByRole("alert"),
    ).toContainText("未能刷新");
    scenario = "paused";
    await zhStudy.getByRole("button", { name: "刷新线索" }).click();
    await expect(zhStudy.getByText("Codex 灰测线索检测已暂停。")).toBeVisible();
    await expect(zhStudy.locator(".rollout-verdict")).toHaveCount(0);
    await expect(zhStudy.locator(".rollout-panel table")).toHaveCount(0);
    await expect(zhStudy.locator(".rollout-panel dd")).toHaveCount(0);
    await page.getByRole("link", { name: "数据与设置", exact: true }).click();
    await expect(page.getByLabel("检测 Codex 灰测线索")).toBeChecked();
    await page.getByLabel("检测 Codex 灰测线索").click();
    await expect(page.getByLabel("检测 Codex 灰测线索")).not.toBeChecked();
    await analysisLink.click();
    await checkAnalysis("实时观测");
    const beforePausedView = rolloutRequests;
    await zhStudy
      .getByRole("button", { name: "灰测线索", exact: true })
      .click();
    await expect(zhStudy.getByText("Codex 灰测线索检测已暂停。")).toBeVisible();
    expect(rolloutRequests).toBe(beforePausedView);
    expect(errors).toEqual([]);
  } finally {
    await stop();
  }
});
