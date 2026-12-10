import { test, expect } from "@playwright/test";
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { createServer } from "node:net";
import { once } from "node:events";

test("paired dashboard, real SQLite, live updates, review, settings, small viewport", async ({
  page,
  request,
}, info) => {
  const home = mkdtempSync(join(tmpdir(), "amo-view-"));
  const sock = createServer().listen(0, "127.0.0.1");
  await once(sock, "listening");
  const addr = sock.address();
  if (!addr || typeof addr === "string") throw Error("port");
  const url = "http://127.0.0.1:" + addr.port;
  sock.close();
  const env = {
    ...process.env,
    AMO_HOME: home,
    AMO_PORT: String(addr.port),
    PYTHONUTF8: "1",
  };
  const python =
    process.env.AMO_PYTHON || resolve("../.venv/Scripts/python.exe");
  const run = (...args: string[]) =>
    execFileSync(python, ["-m", "amo", ...args], {
      env,
      encoding: "utf8",
    }).trim();
  const child = spawn(python, ["-m", "amo", "serve"], { env, stdio: "ignore" });
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    await expect
      .poll(
        async () =>
          request
            .get(url + "/api/health")
            .then((r) => r.status())
            .catch(() => 0),
        { timeout: 12000 },
      )
      .toBe(200);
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
    await page
      .getByRole("button", { name: "Data and settings", exact: true })
      .click();
    await expect(
      page.getByRole("button", { name: "Data and settings", exact: true }),
    ).toBeInViewport();
    await expect(page.getByLabel("Enable active diagnostics")).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByLabel("Language").selectOption("zh-CN");
    for (const name of [
      "会话时间线",
      "指纹分析",
      "性能与漂移",
      "事件中心",
      "数据与设置",
    ]) {
      await page.getByRole("button", { name, exact: true }).click();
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
    await page.getByLabel("启用主动诊断").click();
    await expect(page.getByLabel("启用主动诊断")).toBeChecked();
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
    await study
      .getByRole("button", { name: "Open Codex diagnostics →" })
      .click();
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
    expect(errors).toEqual([]);
  } finally {
    if (child.exitCode === null) {
      try {
        run("stop");
      } catch {
        child.kill();
      }
    }
    rmSync(home, { recursive: true, force: true, maxRetries: 5 });
  }
});
