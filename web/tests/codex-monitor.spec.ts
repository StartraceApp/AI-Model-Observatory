import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { startLocalService } from "./local-service";

test("background monitor opens and refreshes local alert evidence from a paired deep link", async ({
  page,
  request,
}, info) => {
  const service = await startLocalService(request);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const stamp = "2026-12-06T09:00:00Z";
  let failed = false;
  const normal = {
    enabled: true,
    running: true,
    state: "running",
    reason: null as string | null,
    started_at: stamp,
    last_scan_at: stamp,
    interval_seconds: 60,
    coverage: { threads: 12, turns: 24, background_turns: 4 },
    delivery: {
      mode: "windows_toast",
      available: true,
      last_error: null as string | null,
    },
    alerts: [
      {
        id: "weekly",
        time: stamp,
        kind: "difference_observed",
        source: "weekly_behavior",
        evidence: {
          weekly_alpha: 0.0002,
          tested_groups: 3,
          flagged_groups: 1,
          prior_start: "2026-11-16T00:00:00Z",
          recent_start: "2026-11-23T00:00:00Z",
          week_end: "2026-11-30T00:00:00Z",
          groups: [
            {
              configured_model: "fixture-model",
              client_version: "fixture-v",
              reasoning_effort: "high",
              used_per_week: 42,
              p_value: 0.0001,
              alpha: 0.0002,
              energy: 0.88,
            },
          ],
          unknown_nested: { secret: "do-not-render-this-fixture" },
        },
      },
      {
        id: "classifier",
        time: stamp,
        kind: "suspected_routing_change",
        source: "behavior_classifier",
        evidence: {
          candidate: "fixture-candidate",
          support_n: 7,
          reference_n: 17,
          e_value: 52,
          threshold: 50,
        },
      },
      {
        id: "event",
        time: stamp,
        kind: "reported_reroute",
        source: "codex_event",
        evidence: {
          from_model: "fixture-requested",
          to_model: "fixture-resolved",
          reroute_count: 1,
        },
      },
      {
        id: "switch",
        time: stamp,
        kind: "reported_switch",
        source: "codex_event",
        evidence: { from_model: "fixture-old", to_model: "fixture-next" },
      },
      {
        id: "mismatch",
        time: stamp,
        kind: "reported_mismatch",
        source: "codex_event",
        evidence: { requested: "asked", reported: "served", basis: "requested" },
      },
      {
        id: "response",
        time: stamp,
        kind: "response_mismatch",
        source: "codex_event",
        evidence: { requested: "configured", response_model: "body-id", basis: "configured" },
      },
      {
        id: "fingerprint",
        time: stamp,
        kind: "suspected_fingerprint_mismatch",
        source: "reply_fingerprint",
        evidence: { requested: "asked", candidate: "other", min_share: 0.48, min_margin: 0.124 },
      },
      {
        id: "gray",
        time: stamp,
        kind: "gray_model_observed",
        source: "model_catalog",
        evidence: { model: "rollout-fixture", basis: "configured" },
      },
      {
        id: "catalog-add",
        time: stamp,
        kind: "gray_catalog_added",
        source: "model_catalog",
        evidence: { model: "catalog-fixture", basis: "is_gray_test" },
      },
      {
        id: "early-fixed",
        time: stamp,
        kind: "same_name_change",
        source: "fixed_probe",
        evidence: { model: "fixture-model", risk: "early" },
      },
      {
        id: "numeric-change",
        time: stamp,
        kind: "digital_preference_change",
        source: "numeric_probe",
        evidence: { model: "gpt-6.2-astra", prior_lead: "gpt-6.2-astra", current_lead: "gpt-6.2-sol" },
      },
      {
        id: "numeric-retarget",
        time: stamp,
        kind: "digital_retest_mismatch",
        source: "numeric_probe",
        evidence: { requested: "gpt-6.2-astra", current_lead: "gpt-6.2-sol" },
      },
      {
        id: "backend-return",
        time: stamp,
        kind: "backend_fingerprint_change",
        source: "response_metadata",
        evidence: {
          model: "fixture-model",
          returning: true,
          from_fingerprint: "7".repeat(64),
          to_fingerprint: "b".repeat(64),
        },
      },
      {
        id: "catalog-release",
        time: stamp,
        kind: "gray_catalog_released",
        source: "model_catalog",
        evidence: { model: "released-fixture", basis: "release_stage" },
      },
    ],
  };
  let snapshot = structuredClone(normal),
    reads = 0;
  await page.route("**/api/codex-monitor", async (route) => {
    reads++;
    await route.fulfill(
      failed ? { status: 503, json: { detail: "test" } } : { json: snapshot },
    );
  });
  try {
    await page.goto(service.url + "/#codex-monitor");
    expect(reads).toBe(0);
    await page.getByLabel("语言").selectOption("en");
    await page.locator("input[name=code]").fill(service.run("pair"));
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(page).toHaveURL(/#codex-monitor$/);
    const evidence = page.locator('a[href="#analysis-monitor"]');
    await expect(evidence).toHaveCount(1);
    await expect(evidence).toHaveAccessibleName("See alert evidence");
    await evidence.click();
    const panel = page.getByRole("region", {
      name: "Codex background monitor",
      exact: true,
    });
    await expect(panel).toBeInViewport();
    await expect(page).toHaveURL(/#analysis-monitor$/);
    await expect(
      panel.getByRole("button", { name: /Recent alerts/ }),
    ).toHaveAttribute("aria-expanded", "true");
    const weekly = panel.getByRole("table", {
      name: "Test evidence by matched group",
    });
    await expect(weekly).toContainText("fixture-model");
    await expect(
      panel.getByText("Main threads observed").locator("+dd"),
    ).toHaveText("12");
    await expect(
      panel
        .getByText("Background turns with features since enabling")
        .locator("+dd"),
    ).toHaveText("4");
    await expect(panel).not.toContainText("do-not-render-this-fixture");
    await panel.getByRole("button", { name: /Text behavior suggests/ }).click();
    await expect(panel).toContainText("fixture-candidate");
    await expect(
      panel.getByText("Sequential e-value").locator("+dd"),
    ).toHaveText("52");
    await panel
      .getByRole("button", { name: /Client reported a reroute/ })
      .click();
    await expect(panel).toContainText("fixture-resolved");
    await panel
      .getByRole("button", { name: /Client reported a change in model ID/ })
      .click();
    await expect(panel).toContainText("fixture-next");
    await panel.getByRole("button", { name: /The same model behaved differently/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("Two successive fixed-test answers");
    await panel.getByRole("button", { name: /leading match changed/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("gpt-6.2-sol");
    await expect(panel.locator(".monitor-evidence")).toContainText("cannot confirm a model switch");
    await panel.getByRole("button", { name: /Numeric retest differs/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("gpt-6.2-astra");
    await expect(panel.locator(".monitor-evidence")).toContainText("gpt-6.2-sol");
    await expect(panel.locator(".monitor-evidence")).toContainText("cannot verify which model");
    await panel.getByRole("button", { name: /The backend ID changed/ }).click();
    const backend = panel.locator(".monitor-evidence");
    await expect(backend).toContainText("This backend ID has appeared before");
    await expect(backend).toContainText("cannot establish model substitution");
    await expect(backend).toContainText("b".repeat(64));
    expect(await backend.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThan(2);
    await panel.getByRole("button", { name: /Reported ID differs from request/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("served");
    await panel.getByRole("button", { name: /Response body ID differs/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("body-id");
    await expect(panel.locator(".monitor-evidence")).toContainText("Client configuration");
    await panel.getByRole("button", { name: /Repeated fingerprints suggest/ }).click();
    await expect(panel).toContainText("48%");
    await expect(panel).toContainText("12.4 percentage points");
    await panel.getByRole("button", { name: /Limited-rollout model first observed/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("Client configuration");
    await panel.getByRole("button", { name: /Local catalog added/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("Catalog rollout flag");
    await panel.getByRole("button", { name: /Local catalog shows/ }).click();
    await expect(panel.locator(".monitor-evidence")).toContainText("Catalog release stage");
    await expect(panel.locator(".monitor-evidence")).toContainText("released-fixture");
    await panel.getByText("Worker and notification details").click();
    await expect(
      panel.getByText("Notification channel", { exact: true }).locator("+dd"),
    ).toHaveText("Windows system notification (toast)");
    snapshot = {
      ...normal,
      delivery: { ...normal.delivery, mode: "windows_desktop" },
    };
    await panel.getByRole("button", { name: "Check monitor status" }).click();
    await expect(
      panel.getByText("Notification channel", { exact: true }).locator("+dd"),
    ).toHaveText("Windows desktop card");
    await expect(
      panel.getByText(/Check delivery on this computer/),
    ).toHaveCount(0);
    await panel.screenshot({
      path: info.outputPath("monitor-evidence-en.png"),
    });
    await page.getByLabel("Language").selectOption("zh-CN");
    const zh = page.getByRole("region", {
      name: "Codex 后台监控",
      exact: true,
    });
    await expect(zh).toContainText("客户端报告模型标识切换");
    await expect(zh.getByText("通知方式").locator("+dd")).toHaveText(
      "Windows 桌面卡片",
    );
    await expect(zh.getByText(/送达情况请在本机核对/)).toHaveCount(0);
    snapshot = {
      ...normal,
      delivery: { mode: "dashboard", available: false, last_error: "not_registered" },
    };
    await zh.getByRole("button", { name: "检查后台状态" }).click();
    await expect(zh.getByText("桌面通知暂不可用，请在这里查看提醒。")).toBeVisible();
    await page.getByRole("link", { name: "数据与设置", exact: true }).click();
    await expect(page.getByLabel("启用 Codex 后台监控")).not.toBeChecked();
    // A fragment navigation in an already open dashboard must return to the
    // evidence panel without requiring a new pairing or document navigation.
    await page.evaluate(() => {
      location.hash = "analysis-monitor";
    });
    await expect(
      zh.getByRole("table", { name: "匹配组的检验依据" }),
    ).toBeVisible();
    snapshot = {
      ...snapshot,
      state: "paused",
      reason: "privacy_settings",
      alerts: [],
      coverage: { threads: 0, turns: 0, background_turns: 0 },
    };
    await zh.getByRole("button", { name: "检查后台状态" }).click();
    await expect(zh).toContainText("扫描已暂停");
    await expect(zh).toContainText("后台采集要求关闭原文和语义向量保存。");
    await expect(zh).toContainText("当前主会话样本不足。");
    snapshot = {
      ...snapshot,
      state: "degraded",
      reason: "source_unavailable",
      delivery: {
        mode: "dashboard",
        available: false,
        last_error: "unsupported_platform",
      },
    };
    await zh.getByRole("button", { name: "检查后台状态" }).click();
    await expect(zh).toContainText("后台检查异常");
    await expect(zh).toContainText("会话来源当前不可用。");
    await zh.getByText("运行与通知详情").click();
    await expect(zh.getByText("通知方式").locator("+dd")).toHaveText(
      "仅在面板显示",
    );
    await expect(zh.getByText(/送达情况请在本机核对/)).toHaveCount(0);
    await expect(zh.getByText("当前平台未提供 Windows 通知。")).toBeVisible();
    snapshot = {
      ...snapshot,
      delivery: {
        mode: "dashboard",
        available: false,
        last_error: "quiet_mode",
      },
    };
    await zh.getByRole("button", { name: "检查后台状态" }).click();
    await expect(
      zh.getByText("系统当前暂停桌面提醒，可能处于勿扰或全屏状态。"),
    ).toBeVisible();
    failed = true;
    await zh.getByRole("button", { name: "检查后台状态" }).click();
    await expect(zh.getByRole("alert")).toContainText("无法读取后台状态");
    await expect(zh).not.toContainText("后台检查异常");
    failed = false;
    snapshot = { ...normal };
    await zh.getByRole("button", { name: "检查后台状态" }).click();
    await expect(zh).toContainText("检查正常");
    const before = reads;
    await page.clock.install();
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: true,
      });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.clock.fastForward(125000);
    expect(reads).toBe(before);
    await page.evaluate(() => {
      delete (document as unknown as { hidden?: boolean }).hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.clock.fastForward(61000);
    await expect.poll(() => reads).toBeGreaterThan(before);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
      )
      .toBeLessThanOrEqual(0);
    expect(errors).toEqual([]);
  } finally {
    await service.stop();
  }
});

test("settings, retained alerts and pause states agree with the local monitor API", async ({
  page,
  request,
}) => {
  const service = await startLocalService(request);
  try {
    await page.goto(service.url + "/#analysis-monitor");
    await page.locator("input[name=code]").fill(service.run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const panel = page.getByRole("region", {
      name: "Codex 后台监控",
      exact: true,
    });
    await expect(panel).toContainText("后台监控已关闭");
    const token = await page.evaluate(() => localStorage.getItem("amo"));
    const read = async () => {
      const result = await request.get(service.url + "/api/codex-monitor", {
        headers: { Authorization: "Bearer " + token },
      });
      expect(result.ok()).toBeTruthy();
      return result.json();
    };
    expect(await read()).toMatchObject({
      enabled: false,
      running: false,
      state: "disabled",
      coverage: { threads: 0, turns: 0, background_turns: 0 },
      alerts: [],
    });
    // Add one previously delivered fixture to this test's private SQLite database.
    // The monitor stays off or paused for the whole test.
    execFileSync(
      service.python,
      [
        "-c",
        [
          "import json, os, sqlite3",
          "from pathlib import Path",
          "with sqlite3.connect(Path(os.environ['AMO_HOME']) / 'amo.sqlite3') as db:",
          "    db.execute('INSERT INTO monitor_alerts (id,kind,time,title,source,evidence,epoch,delivery_status) VALUES (?,?,?,?,?,?,?,?)', ('retained-test','reported_reroute','2026-10-01T09:00:00Z','fixture','codex_event',json.dumps(dict(from_model='fixture-a',to_model='fixture-b',reroute_count=1)),'test','delivered'))",
        ].join("\n"),
      ],
      { env: service.env, windowsHide: true },
    );
    expect((await read()).alerts).toMatchObject([
      { kind: "reported_reroute", evidence: { to_model: "fixture-b" } },
    ]);
    await panel.getByRole("button", { name: "检查后台状态" }).click();
    await expect(panel.getByText("fixture-b", { exact: true })).toBeVisible();

    await page.getByRole("link", { name: "数据与设置", exact: true }).click();
    const features = page.getByLabel("提取行为特征");
    await features.click();
    await expect(features).not.toBeChecked();
    const monitor = page.getByLabel("启用 Codex 后台监控");
    await monitor.click();
    await expect(monitor).toBeChecked();
    await expect.poll(read).toMatchObject({
      enabled: true,
      running: false,
      state: "paused",
      reason: "features_paused",
    });
    await page.evaluate(() => {
      location.hash = "analysis-monitor";
    });
    await expect(panel).toContainText("行为特征提取已暂停。");
    await expect(panel.getByText("fixture-b", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: "数据与设置", exact: true }).click();
    await monitor.click();
    await expect
      .poll(read)
      .toMatchObject({ enabled: false, running: false, state: "disabled" });
  } finally {
    await service.stop();
  }
});
