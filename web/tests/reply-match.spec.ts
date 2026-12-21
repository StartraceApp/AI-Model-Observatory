import { test, expect } from "@playwright/test";
import { startLocalService } from "./local-service";

test("response body identifies its source without replacing the independent fingerprint", async ({
  page,
  request,
}) => {
  const { url, run, stop } = await startLocalService(request);
  const record = {
    id: "e".repeat(32),
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date().toISOString(),
    metadata: {
      selected_model: "selected-id",
      configured_model: "configured-id",
    } as Record<string, string>,
    requested_models: ["body-id"],
    response_model: "body-id",
    response_header_model: "",
    system_fingerprint: "fp_0123456789abcdefgh",
    fingerprint_conflict: false,
    routing_conflict: false,
    reported_model: null,
    reported_models: [],
    model_summary: {
      source: "inferred",
      models: [{ name: "fingerprint-id", percent: 77, gray: false }],
    },
    timing: {},
    features: {},
    inference: { status: "insufficient" },
    tools: [],
  };
  try {
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: [record], total: 1 } });
    });
    await page.route(
      (address) => address.pathname === "/api/records/" + record.id,
      (route) => route.fulfill({ json: record }),
    );
    await page.goto(url + "/#codex-monitor");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const identity = page.locator(".identity-check");
    const service = identity.getByText("服务端报告", { exact: true }).locator("..");
    const compare = identity.getByText("标识比较", { exact: true }).locator("..");
    const checkBody = async () => {
      await expect(service.locator("dd").first()).toHaveText("body-id");
      await expect(service.locator("dd").first()).toHaveAttribute("data-empty", "false");
      await expect(service).toContainText("来源 · 响应体");
      await expect(identity).not.toContainText("未捕获");
      await expect(identity).not.toContainText("无法核对");
      await expect(identity.getByText("独立指纹推测").locator("+dd")).toContainText("fingerprint-id");
      await expect(identity).toContainText("按回复特征独立比对");
      await expect(identity).toContainText("77%");
    };
    await checkBody();
    const backend = identity.locator(".id-fingerprint");
    await expect(backend.locator("summary")).toContainText("fp_01234…efgh");
    await backend.locator("summary").click();
    await expect(backend.locator("code")).toHaveText(record.system_fingerprint);
    await expect(backend).toContainText("单独变化不能证明换模");
    await expect(service).not.toContainText("未获取到后端指纹");
    await expect(compare).toContainText("与本轮请求一致");
    await expect(compare.locator('[data-warn="true"]')).toHaveText([
      "与用户选择不符", "与配置不符",
    ]);
    // The timeline must show the body-only receipt and the same independent
    // estimate as the drawer, even when the legacy classifier has no label.
    await page.route("**/api/timeline/behavior", async (route) => {
      expect(route.request().postDataJSON()).toEqual({ ids: [record.id] });
      await route.fulfill({ json: { [record.id]: record.model_summary } });
    });
    await page.goto(url + "/#analysis-timeline");
    const reply = page.locator(".reply-timeline tbody tr").first();
    await expect(reply.locator("td").nth(2)).toContainText("body-id");
    await expect(reply.locator("td").nth(2)).toContainText("响应体");
    await expect(reply.locator("td").nth(3)).toContainText("fingerprint-id");
    await expect(reply.locator("td").nth(3)).toContainText("77%");
    for (const term of ["CONFIGURED-ID", "body-id", "selected-id"]) {
      await page.getByLabel("按型号筛选").fill(term);
      await expect(reply).toBeVisible();
    }
    await reply.getByRole("button").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await checkBody();
    await page.keyboard.press("Escape");
    await page.goto(url + "/#reply/" + record.id + "?view=detail");
    await expect(page.locator(".match-report")).toBeVisible();
    await checkBody();
    record.fingerprint_conflict = true;
    await page.reload();
    await expect(service).toContainText("后端指纹存在冲突");
    await expect(backend).toHaveCount(0);
    await checkBody();
    record.fingerprint_conflict = false;
    record.system_fingerprint = "";
    await page.reload();
    await expect(service).toContainText("未获取到后端指纹");
    await checkBody();
    await page.getByLabel("语言").selectOption("en");
    await expect(identity).toContainText("Source · Response body");
    await expect(identity).toContainText("No backend fingerprint available");
    await expect(identity).toContainText("Matches request");
    await expect(identity).toContainText("Differs from selection");
    await page.getByLabel("Language").selectOption("zh-CN");

    record.metadata = { selected_model: "body-id", configured_model: "body-id" };
    record.requested_models = ["request-id"];
    await page.reload();
    await expect(compare).toContainText("与本轮请求不符");
    await expect(compare).toContainText("与用户选择一致");
    await expect(compare).toContainText("与配置一致");
    record.requested_models = ["request-id", "other-id"];
    await page.reload();
    await expect(compare).toContainText("本轮有多个请求型号");
    await expect(compare).not.toContainText("与本轮请求不符");
    record.routing_conflict = true;
    await page.reload();
    await checkBody();
    await expect(compare).toContainText("响应标识存在冲突");
    await expect(compare).not.toContainText("一致");
    record.routing_conflict = false;
    record.metadata = {};
    record.requested_models = [];
    await page.reload();
    await checkBody();
    await expect(compare).toContainText("缺少对照记录");
    record.response_header_model = "body-id";
    record.response_model = "";
    record.model_summary = {
      source: "reported",
      models: [{ name: "body-id", percent: 0, gray: false }],
    };
    await page.reload();
    await expect(service).toContainText("未获取到后端指纹");
    await expect(service.locator("dd").first()).toHaveText("body-id");
  } finally {
    await stop();
  }
});

test("fingerprint ranking, close candidates and service report precedence", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const row = {
    id: "a".repeat(32),
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date().toISOString(),
    metadata: { configured_model: "gpt-6.2-sol" },
    timing: {},
    features: {},
    inference: { status: "insufficient" },
    tools: [],
  };
  const candidates = {
    "gpt-6.2-sol": 0.2,
    "gpt-6.3-astra": 0.228,
    "gpt-6.1": 0.184,
    "gpt-6.1-mini": 0.21,
    "fixture/gpt-6.2+beta": 0.178,
  };
  const models = Object.entries(candidates)
    .sort(([, a], [, b]) => b - a)
    .map(([name, score], index) => ({
      name,
      percent: Math.round(1000 * score) / 10,
      gray: index < 2,
    }));
  let reported = false;
  let multiple = false;
  const reports = [
    { name: "reported-alpha", percent: null, gray: false },
    { name: "reported-beta", percent: null, gray: true },
  ];
  const older = {
    ...row,
    id: "b".repeat(32),
    observed_at: new Date(Date.parse(row.observed_at) - 60_000).toISOString(),
    reported_model: "previous-model",
  };
  const newer = {
    ...row,
    id: "c".repeat(32),
    observed_at: new Date(Date.parse(row.observed_at) + 60_000).toISOString(),
    reported_model: "next-model",
  };
  let advanced = false;
  await page.route("**/api/state?*", async (route) => {
    const state = await (await route.fetch()).json();
    const records = advanced ? [newer] : [row, older];
    await route.fulfill({ json: { ...state, records, total: advanced ? 3 : 2 } });
  });
  for (const item of [older, newer]) {
    await page.route(
      (address) => address.pathname === "/api/records/" + item.id,
      (route) => route.fulfill({ json: item }),
    );
  }
  const recordQueries: string[] = [];
  await page.route((address) => address.pathname === "/api/records/" + row.id, (route) => {
    const address = new URL(route.request().url());
    recordQueries.push(address.search);
    const requested = address.searchParams.get("explain");
    const model = models.find((entry) => entry.name === requested) ?? models[0];
    const share = candidates[model.name as keyof typeof candidates];
    return route.fulfill({
      json: {
        ...row,
        metadata: reported ? { ...row.metadata, selected_model: "requested-model" } : row.metadata,
        requested_models: reported ? ["requested-model"] : [],
        response_model: reported ? "response-body-model" : null,
        routing_conflict: multiple,
        behavior_summary: reported ? { source: "inferred", models: models.slice(0, 4) } : undefined,
        model_summary: multiple
          ? { source: "reported", multiple_reports: true, models: reports }
          : { source: "inferred", models: models.slice(0, 4) },
        reported_model: reported && !multiple ? "reported-model" : null,
        reported_models: multiple ? reports.map((m) => m.name) : undefined,
        match_explanation: requested !== null && !reported ? {
          model: model.name,
          samples: 16,
          language: "zh",
          score: {
            baseline: 0.2,
            structure: model === models[0] ? -0.02 : share - 0.2,
            wording: model === models[0] ? share - 0.2 + 0.02 : null,
            classes: 5,
            share,
          },
          traits: [
            { key: "sentence_chars_mean", value: 21, low: 18, high: 26, median: 22, similar: true, at_median: 0.231 },
            { key: "newlines", value: 0.04, low: 0.01, high: 0.02, median: 0.015, similar: false, at_median: 0.231 },
          ],
        } : undefined,
        reference_match: {
          method: "style_ensemble",
          decision_kind: "ensemble_logit",
          decision_value: 0.41,
          score: 0.84,
          pool: "controlled_reference",
          labels: [models[0].name],
          runner_up_labels: [models[1].name],
          training_count: 240,
          samples_by_config: Object.fromEntries(
            models.map((m) => [m.name, 16]),
          ),
          candidate_shares: candidates,
        },
      },
    });
  });
  try {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto(url + "/#codex-monitor");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const list = page.locator(".match-list li");
    const identity = page.locator(".identity-check");
    const independent = identity.getByText("独立指纹推测").locator("+dd");
    await expect(title).toContainText("gpt-6.3-astra");
    await expect(identity.getByText("客户端配置").locator("+dd")).toHaveText("gpt-6.2-sol");
    await expect(identity.getByText("服务端报告").locator("+dd")).toHaveText("未捕获");
    await expect(identity).not.toContainText("未获取到后端指纹");
    await expect(identity).toContainText("无法核对");
    await expect(independent).toContainText("22.8%");
    await expect(title).toContainText("灰测");
    await expect(title).toContainText("22.8%");
    await expect(list).toHaveCount(5);
    expect(recordQueries).toEqual([""]);
    await expect(list.first()).toContainText("gpt-6.3-astra");
    await expect(page.locator('[data-rank="near"]')).toHaveCount(3);
    await expect(list.last()).toHaveAttribute("data-rank", "other");
    await expect(page.locator(".match-cap")).toContainText("参考库共 240 条");
    await expect(page.locator(".match-message, .match-explanation, .mh-history .mh-section-head small")).toHaveCount(0);
    const guide = page.locator("details.mh-about");
    await expect(guide).toHaveCount(1);
    const guideToggle = guide.locator(":scope > summary");
    const scoreGuide = guide.locator("details").filter({ hasText: "匹配度怎么算" });
    await expect(guideToggle).toHaveText("使用与结果说明");
    await expect(scoreGuide).toBeHidden();
    await guideToggle.click();
    await scoreGuide.locator("summary").click();
    await expect(scoreGuide.getByText(/候选之间的相似程度/)).toBeVisible();
    await page.locator(".mh-actions select").selectOption("en");
    await expect(guideToggle).toHaveText("Monitor guide");
    await expect(guide.locator("details[open] p").first()).toContainText("candidates");
    await page.locator(".mh-actions select").selectOption("zh-CN");
    await guideToggle.click();
    await expect(scoreGuide).toBeHidden();
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
    const art = page.locator(".match-panel .orbit-art");
    const canvas = art.locator("canvas");
    const motionControl = page.locator(".orbit-control");
    const readout = art.locator(".orbit-readout");
    const legacyMotion = () =>
      page.evaluate(() => localStorage.getItem("amo-motion"));
    await expect(motionControl).toHaveCount(0);
    expect(await legacyMotion()).toBeNull();
    await expect(art).toHaveAttribute("data-running", "true");
    await expect(canvas).toBeInViewport();
    // Sample a narrow slice in the browser. Don't export the entire animation.
    const frame = () =>
      canvas.evaluate((surface: HTMLCanvasElement) => {
        const ctx = surface.getContext("2d")!;
        const pixels = ctx.getImageData(
          0,
          Math.floor(surface.height / 2),
          surface.width,
          1,
        );
        return pixels.data.reduce(
          (hash, value) => Math.imul(hash, 31) + value,
          0,
        );
      });
    const firstFrame = await frame();
    await expect.poll(frame).not.toBe(firstFrame);
    // Read only the parallax offset, independent of the orbit's own rotation.
    const probe = await canvas.evaluateHandle((surface: HTMLCanvasElement) => {
      const ctx = surface.getContext("2d")!;
      const translate = ctx.translate;
      let x = 0, frames = 0, centered = false;
      ctx.translate = (dx, dy) => {
        if (centered && Math.abs(dx) <= 4) {
          x = dx;
          frames++;
        }
        centered = dx > 4 && dy > 4;
        translate.call(ctx, dx, dy);
      };
      return {
        read: () => ({ x, frames }),
        restore: () => Reflect.deleteProperty(ctx, "translate"),
      };
    });
    try {
      const offset = () => probe.evaluate((p) => p.read().x);
      const { width } = page.viewportSize()!;
      // Both points are outside the canvas and above the candidate controls.
      await page.mouse.move(8, 8);
      await expect.poll(offset).toBeLessThan(-0.5);
      await page.mouse.move(width - 24, 8);
      await expect.poll(offset).toBeGreaterThan(0.5);
      await page.locator("html").dispatchEvent("pointerleave", {
        pointerType: "mouse", bubbles: false,
      });
      await expect.poll(async () => Math.abs(await offset())).toBeLessThan(0.05);
      const beforeTouch = await probe.evaluate((p) => p.read().frames);
      await page.locator("html").dispatchEvent("pointermove", {
        pointerType: "touch", clientX: 8, clientY: 8,
      });
      await expect.poll(() => probe.evaluate((p) => p.read().frames))
        .toBeGreaterThan(beforeTouch + 2);
      expect(Math.abs(await offset())).toBeLessThan(0.05);
    } finally {
      await probe.evaluate((p) => p.restore());
      await probe.dispose();
    }
    // A preference from a previous version must be ignored and left untouched.
    await page.evaluate(() => localStorage.setItem("amo-motion", "paused"));
    await page.reload();
    await expect(art).toHaveAttribute("data-running", "true");
    await expect(motionControl).toHaveCount(0);
    const resumedFrame = await frame();
    await expect.poll(frame).not.toBe(resumedFrame);
    await expect(list).toHaveCount(5);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(art).toHaveAttribute("data-running", "false");
    const root = page.locator("html");
    const light = page.getByRole("radio", { name: "浅色模式" });
    const dark = page.getByRole("radio", { name: "深色模式" });
    await light.click();
    await expect(root).toHaveAttribute("data-theme", "light");
    await expect(art).toHaveAttribute("data-running", "false");
    await dark.click();
    await expect(root).toHaveAttribute("data-theme", "dark");
    await expect(art).toHaveAttribute("data-running", "false");
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await expect(art).toHaveAttribute("data-running", "true");
    expect(await legacyMotion()).toBe("paused");

    const reply = page.locator(".reply-document");
    const link = page.locator(".go-reply");
    const base = "#reply/" + row.id;
    const detail = (id: string) => "#reply/" + id + "?view=detail";
    const checkPinnedUrl = (id: string) =>
      expect(page).toHaveURL(({ hash }) =>
        ["#reply/" + id, "#codex-monitor?reply=" + id].includes(hash),
      );
    const selected = (name: string) => base + "?model=" + encodeURIComponent(name);
    const home = page.getByRole("button", { name: "监控首页" });
    const checkReport = async (percent: RegExp, hasWording = true) => {
      await expect(page.locator(".orbit-art")).toHaveCount(0);
      await expect(reply.locator(".match-report .trait-row").nth(1)).toBeVisible();
      const takeaway = reply.locator(".report-takeaway");
      await expect(takeaway).toContainText("平均句长在常见范围内");
      await expect(takeaway).toContainText("换行占比高于常见范围");
      await expect(reply.locator('[data-similar="true"]')).toContainText("21 字符");
      await expect(reply.locator('[data-similar="false"]')).toContainText("1–2%");
      const reason = reply.locator(".score-reason");
      await expect(reason).toContainText(percent);
      await expect(reply.locator(".comparison-heading")).toContainText("16 条中文样本");
      await expect(reply.locator(".trait-note, .score-reason > p, .mh-about")).toHaveCount(0);
      await expect(reply).not.toContainText(/不能确认真实型号|点开一行|色带是|百分比表示/);
      await expect(reason).toContainText("回复结构");
      await expect(reason).toContainText("用词习惯");
      await expect(reason.locator(".score-line.start")).toHaveCount(0);
      const total = reason.locator(".score-total");
      await expect(total).toBeHidden();
      await reason.locator(".score-method summary").click();
      await expect(total).toContainText("5 款平分的参考值");
      await expect(total.locator("dd").first()).toHaveText("20%");
      await expect(total.locator("dd").last()).toHaveText(percent);
      await reason.locator(".score-method summary").click();
      if (hasWording) await expect(reason).not.toContainText("未参与");
      else await expect(reason).toContainText("未参与");
    };
    const checkStickyReturn = async () => {
      await page.evaluate(() => window.scrollTo({
        top: document.documentElement.scrollHeight,
        behavior: "instant",
      }));
      await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
      await expect(home).toBeInViewport({ ratio: 0.95 });
      await expect(home).toBeEnabled();
      await expect.poll(() => page.evaluate(() =>
        document.documentElement.scrollWidth - document.documentElement.clientWidth,
      )).toBeLessThanOrEqual(0);
    };
    const checkDefault = async () => {
      await expect(title).toContainText("gpt-6.3-astra");
      await expect(title).toContainText("22.8%");
      await expect(link).toHaveAttribute("href", detail(row.id));
    };
    const checkManual = async (name: string, percent: RegExp, gray: boolean) => {
      await expect(title).toContainText(name);
      await expect(title).toContainText(percent);
      if (gray) await expect(title).toContainText("灰测");
      else await expect(title).not.toContainText("灰测");
      await expect(title).not.toContainText("gpt-6.3-astra");
    };
    const openManual = async (name: string, percent: RegExp, gray: boolean) => {
      await checkManual(name, percent, gray);
      await expect(link).toHaveAttribute("href", selected(name));
      const start = recordQueries.length;
      const query = "?explain=" + encodeURIComponent(name);
      await link.click();
      await expect(page).toHaveURL(url + "/" + selected(name));
      await expect(home).toBeVisible();
      await expect(root).toHaveAttribute("data-theme", "dark");
      await checkManual(name, percent, gray);
      await checkReport(percent, false);
      expect(recordQueries.slice(start)).toEqual([query]);
      await page.reload();
      await expect(home).toBeVisible();
      await expect(root).toHaveAttribute("data-theme-mode", "dark");
      await expect(root).toHaveAttribute("data-theme", "dark");
      await checkManual(name, percent, gray);
      await checkReport(percent, false);
      expect(recordQueries.slice(start)).toEqual([query, query]);
      await reply.locator(":scope > details > summary").click();
      await expect(reply).not.toContainText("综合判别分");
      await expect(reply.locator(".report-result")).not.toContainText("gpt-6.3-astra");
      await expect(independent).toContainText("gpt-6.3-astra");
      await expect(reply.locator(".match-list, .match-others, .match-breakdown")).toHaveCount(0);
      await checkStickyReturn();
      await home.click();
      await expect(list).toHaveCount(5);
      await expect(dark).toBeChecked();
      expect(recordQueries.at(-1)).toBe("");
      await checkManual(name, percent, gray);
      await expect(link).toHaveAttribute("href", selected(name));
    };
    const candidate = list.nth(1).getByRole("button");
    await candidate.hover();
    await expect(readout).toContainText("gpt-6.1-mini");
    await expect(readout).toContainText(/21(?:\.0)?%/);
    await checkDefault();
    await candidate.click();
    await expect(candidate).toHaveAttribute("aria-pressed", "true");
    await title.hover();
    await expect(readout).toContainText("gpt-6.1-mini");
    await openManual("gpt-6.1-mini", /21(?:\.0)?%/, true);
    await expect(candidate).toHaveAttribute("aria-pressed", "true");
    await candidate.press("Enter");
    await expect(candidate).toHaveAttribute("aria-pressed", "false");
    await checkDefault();
    await title.hover();
    const keyboardCandidate = list.nth(2).getByRole("button");
    await keyboardCandidate.focus();
    await expect(readout).toContainText("gpt-6.2-sol");
    await expect(readout).toContainText(/20(?:\.0)?%/);
    await checkDefault();
    await dark.focus();
    await expect(readout).toHaveCount(0);

    // This candidate has a share, but is outside the close-match summary.
    const lower = list.last().getByRole("button");
    await lower.click();
    await openManual("fixture/gpt-6.2+beta", /17\.8%/, false);
    await lower.focus();
    await page.keyboard.press("Escape");
    await expect(lower).toHaveAttribute("aria-pressed", "false");
    await checkDefault();
    await candidate.click();
    await expect(candidate).toHaveAttribute("aria-pressed", "true");
    await candidate.click();
    await checkDefault();

    // History previews switch the single details target within the overview.
    const history = page.locator(".mh-history");
    const previews = history.locator("li");
    const details = page.locator('a[href^="#reply/"]');
    await expect(details).toHaveCount(1);
    await expect(details).toHaveAttribute("href", detail(row.id));
    await expect(history.getByRole("link")).toHaveCount(0);
    await expect(previews).toHaveCount(2);
    await expect(previews.first().getByRole("button")).toHaveCount(0);
    await previews.last().getByRole("button").click();
    await expect(title).toHaveText("previous-model");
    await checkPinnedUrl(older.id);
    await expect(details).toHaveAttribute("href", detail(older.id));
    await expect(previews.last().getByRole("button")).toHaveCount(0);
    await previews.first().getByRole("button").click();
    await expect(page).toHaveURL(url + "/#codex-monitor");
    await expect(title).toContainText("gpt-6.3-astra");
    await expect(details).toHaveAttribute("href", detail(row.id));

    for (const width of [1440, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      await expect(list.last()).toBeInViewport();
      const overflow = await page.evaluate(
        () =>
          document.documentElement.scrollWidth >
          document.documentElement.clientWidth,
      );
      expect(overflow).toBe(false);
      await page.locator(".match-panel").screenshot({
        path: info.outputPath("fixture-" + width + ".png"),
      });
    }
    const defaultStart = recordQueries.length;
    await page.getByRole("link", { name: "查看本条详情" }).click();
    await expect(page).toHaveURL(url + "/" + detail(row.id));
    await expect(page.getByRole("button", { name: "监控首页" })).toBeVisible();
    await expect(page.locator('a[href="#codex-monitor"]')).toHaveCount(0);
    const checkSingleResult = async () => {
      await expect(motionControl).toHaveCount(0);
      await expect(page.locator(".orbit-art")).toHaveCount(0);
      await expect(reply.locator(".match-list, .match-others, .match-breakdown")).toHaveCount(0);
      await expect(reply).not.toContainText("gpt-6.1-mini");
      await expect(reply).not.toContainText("候选模型分布");
    };
    await expect(title).toContainText("gpt-6.3-astra");
    await expect(title).toContainText("22.8%");
    await expect(title).toContainText("灰测");
    await checkSingleResult();
    await checkReport(/22\.8%/);
    const trait = reply.locator(".match-report .trait-row").first();
    await trait.click();
    await expect(trait.getByText(/中位数/).first()).toBeVisible();
    await expect(trait.locator(".trait-detail")).toContainText("22.8% 变为 23.1%");
    expect(recordQueries.slice(defaultStart)).toEqual(["?explain="]);
    await page.locator(".reply-document > details > summary").click();
    const reference = reply.locator(".reply-reference");
    await expect(reference).toBeVisible();
    await expect(reference).toContainText("综合判别分");
    await expect(reference).toContainText("同语种结构样本");
    await expect(reference.locator("tbody tr:nth-child(n+2)")).toHaveCount(0);
    await checkSingleResult();
    await checkStickyReturn();
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.reload();
    await expect(title).toContainText("gpt-6.3-astra");
    await checkReport(/22\.8%/);
    await checkSingleResult();
    await page.goto(url + "/" + selected("not-a-candidate"));
    await page.reload();
    await expect(title).toContainText("gpt-6.3-astra");
    await expect(title).toContainText("22.8%");
    await expect(reply).not.toContainText("not-a-candidate");
    await checkReport(/22\.8%/);
    await checkSingleResult();

    // Old chat footers have no query string. Start cold and show the linked
    // reply's overview before drilling into that same reply.
    const latest = page.getByRole("button", { name: "回到最新回复" });
    const checkOrigin = async () => {
      await checkPinnedUrl(older.id);
      await expect(title).toHaveText("previous-model");
      await expect(reply).toHaveCount(0);
      await expect(link).toHaveAttribute("href", detail(older.id));
      await expect(latest).toBeVisible();
    };
    await page.goto("about:blank");
    await page.goto(url + "/#reply/" + older.id);
    await checkOrigin();
    await page.getByRole("link", { name: "查看本条详情" }).click();
    await expect(page).toHaveURL(url + "/" + detail(older.id));
    await expect(reply.locator(".match-main-title")).toHaveText("previous-model");
    await home.click();
    await checkOrigin();
    await expect(history.locator('[aria-current="true"]')).toContainText("previous-model");

    await link.click();
    await expect(reply.locator(".match-main-title")).toHaveText("previous-model");
    await page.goBack();
    await checkOrigin();

    // The newest reply at click time may no longer be the newest on Back.
    await latest.click();
    await checkDefault();
    await link.click();
    await checkReport(/22\.8%/);
    advanced = true;
    await page.goBack();
    await checkDefault();
    await checkPinnedUrl(row.id);
    await expect(history).toContainText("next-model");
    await page.goto(url + "/#reply/" + older.id);
    await checkOrigin();
    await page.getByRole("button", { name: "刷新", exact: true }).click();
    await expect(history).toContainText("next-model");
    await checkOrigin();
    await page.reload();
    await checkOrigin();
    await latest.click();
    await expect(page).toHaveURL(url + "/#codex-monitor");
    await expect(title).toHaveText("next-model");
    await expect(link).toHaveAttribute("href", detail(newer.id));

    // An incomplete chat turn must not silently display the latest reply.
    const waiting = "d".repeat(32);
    await page.route("**/api/records/" + waiting, route =>
      route.fulfill({ status: 404, json: { detail: "pending" } }),
    );
    await page.goto(url + "/#reply/" + waiting);
    await expect(page.locator(".mh-blank")).toContainText(/正在等待|尚无这条回复/);
    await expect(title).toHaveCount(0);
    await expect(link).toHaveCount(0);
    await latest.click();
    await expect(title).toHaveText("next-model");

    // An inferred reply outside the feed must also keep its own ranking.
    await page.goto(url + "/" + base);
    await checkDefault();
    await checkPinnedUrl(row.id);
    await link.click();
    await checkReport(/22\.8%/);
    await home.click();
    await checkDefault();
    await checkPinnedUrl(row.id);
    await candidate.click();
    await openManual("gpt-6.1-mini", /21(?:\.0)?%/, true);
    await page.reload();
    await checkManual("gpt-6.1-mini", /21(?:\.0)?%/, true);
    await candidate.click();
    await checkDefault();
    await latest.click();
    await expect(page).toHaveURL(url + "/#codex-monitor");
    await expect(title).toHaveText("next-model");
    await expect(link).toHaveAttribute("href", detail(newer.id));

    reported = true;
    await page.goto(url + "/" + selected("gpt-6.1-mini"));
    await page.reload();
    await expect(title).toHaveText("reported-model");
    await checkSingleResult();
    await expect(reply.locator(".trait-row, .score-reason")).toHaveCount(0);
    await expect(reply.locator(".report-result")).not.toContainText("gpt-6.3-astra");
    await expect(identity.getByText("用户选择", { exact: true }).locator("+dd")).toHaveText("requested-model");
    await expect(identity.getByText("服务端报告", { exact: true }).locator("+dd")).toHaveText("reported-model");
    await expect(identity).toContainText("响应体 · response-body-model");
    await expect(identity).toContainText("响应标识存在冲突");
    await expect(identity).toContainText("与用户选择不符");
    await expect(independent).toContainText("gpt-6.3-astra【灰测】");
    await expect(independent).toContainText("22.8%");
    expect(await legacyMotion()).toBe("paused");

    // A previously selected candidate cannot override conflicting service IDs.
    multiple = true;
    await page.reload();
    await expect(page).toHaveURL(url + "/" + selected("gpt-6.1-mini"));
    const checkReports = async () => {
      const ids = title.locator(".reported-names > span");
      await expect(ids).toHaveText(["reported-alpha", "reported-beta【灰测】"]);
      await expect(title).not.toContainText("%");
      await expect(page.getByText("本轮服务端报告了多个型号")).toBeVisible();
      await expect(page.getByText("无法确定哪个型号生成了最终回复。")).toBeVisible();
      await expect(identity).toContainText("多个报告，无法确定");
      await expect(identity).toContainText("响应标识存在冲突");
      await expect(independent).toContainText("22.8%");
      await expect(page.locator(".match-list, .match-others, .score-reason, .trait-row")).toHaveCount(0);
    };
    await checkReports();
    await expect(reply).not.toContainText("gpt-6.1-mini");
    await expect(reply.locator(".report-result")).not.toContainText("gpt-6.3-astra");
    await page.getByLabel("语言").selectOption("en");
    await expect(reply).toContainText("The service reported multiple models this turn");
    await expect(reply).toContainText("It is unclear which model generated the final reply.");
    await expect(identity).toContainText("Independent fingerprint estimate");
    await expect(title).toContainText("reported-beta [Limited rollout]");
    await page.getByLabel("Language").selectOption("zh-CN");
    await home.click();
    await checkPinnedUrl(row.id);
    await checkReports();
    await expect(link).toHaveAttribute("href", detail(row.id));
    await link.click();
    await expect(reply).toBeVisible();
    await checkReports();
  } finally {
    await stop();
  }
});
