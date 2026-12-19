import { expect, test } from "@playwright/test";
import { startLocalService } from "./local-service";

test("a changed send-time preview stays separate from the final ranking", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const id = "d".repeat(32);
  const final = [{ name: "final-model", percent: 53.5, gray: false }];
  const preview = [
    {
      name: "alternate-with-a-very-long-model-identifier-for-small-screens",
      percent: 41.7,
      gray: true,
    },
    { name: "final-model", percent: 39, gray: false },
  ];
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
    reported_model: "reported-model",
    behavior_summary: { source: "inferred", candidate_count: 2, models: final },
    catalog_shares: { "final-model": 0.535, [preview[0].name]: 0.465 },
  };
  try {
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: [row], total: 1 } });
    });
    await page.route(
      (address) => address.pathname === "/api/records/" + id,
      (route) => route.fulfill({ json: { ...row, caption_models: preview } }),
    );
    await page.goto(url + "/#reply/" + id);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const nearby = page.locator(".caption-nearby");
    const modes = page.locator(".score-switch");
    const chat = modes.getByRole("button", { name: "回复旁", exact: true });
    const ranking = modes.getByRole("button", {
      name: "终稿排名",
      exact: true,
    });
    const list = page.locator(".match-list");
    const back = page.locator(".reply-tools button").first();
    const expectCaption = async () => {
      await expect(chat).toHaveAttribute("aria-pressed", "true");
      await expect(ranking).toHaveAttribute("aria-pressed", "false");
      await expect(title).toContainText(preview[0].name + "【灰测】");
      await expect(title).toContainText("41.7%");
      await expect(nearby).toContainText("final-model");
      await expect(nearby).toContainText("39%");
      await expect(list).toBeHidden();
      await expect(
        page.locator(".match-kind, .report-source"),
      ).not.toContainText(/第 \d+ \/ \d+ 名/);
    };
    await expectCaption();
    const selected = page.locator('.mh-preview[aria-current="true"]');
    await expect(selected).toContainText(preview[0].name + "【灰测】");
    await expect(selected).toContainText("41.7%");
    await page.locator(".match-panel").screenshot({
      path: info.outputPath("sent-home.png"),
      animations: "disabled",
    });
    await page.locator(".go-reply").click();
    await expect(page.locator(".match-report")).toBeVisible();
    await expectCaption();
    await page.screenshot({
      path: info.outputPath("sent-details.png"),
      animations: "disabled",
    });
    await page.setViewportSize({ width: 360, height: 780 });
    await page.getByLabel("语言").selectOption("en");
    const inChat = modes.getByRole("button", { name: "In chat", exact: true });
    const finalRanking = modes.getByRole("button", {
      name: "Final ranking",
      exact: true,
    });
    await expect(inChat).toHaveAttribute("aria-pressed", "true");
    await expect(finalRanking).toHaveAttribute("aria-pressed", "false");
    await expect(title).toContainText(preview[0].name);
    await expect(title).toContainText("41.7%");
    await expect(nearby).toContainText("39%");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      ),
    ).toBeLessThanOrEqual(1);
    await finalRanking.click();
    await expect(finalRanking).toHaveAttribute("aria-pressed", "true");
    await expect(title).toContainText("final-model");
    await expect(title).toContainText("53.5%");
    await expect(nearby).toBeHidden();
    await back.click();
    await expect(finalRanking).toHaveAttribute("aria-pressed", "true");
    await expect(list.locator("li")).toHaveCount(2);
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByLabel("Language").selectOption("zh-CN");

    // The chat leader is only second in the full distribution.
    const alternate = list.getByRole("button", { name: /alternate-with/ });
    await alternate.click();
    await expect(alternate).toHaveAttribute("aria-pressed", "true");
    await expect(title).toContainText(preview[0].name);
    await expect(title).toContainText("46.5%");
    await expect(selected).toContainText("final-model");
    await expect(selected).toContainText("53.5%");
    await page.locator(".go-reply").click();
    await expect(page.locator(".report-source")).toContainText("第 2 / 2 名");
    await expect(title).toContainText("46.5%");
    await expect(ranking).toHaveAttribute("aria-pressed", "true");
    await back.click();
    await expect(alternate).toHaveAttribute("aria-pressed", "true");
    await expect(title).toContainText("46.5%");
    await chat.click();
    await expectCaption();
  } finally {
    await stop();
  }
});

test("same model keeps the chat percentage until final ranking is selected", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const id = "c".repeat(32);
  const model = "gpt-6.2-astra";
  const final = [{ name: model, percent: 56.1, gray: false }];
  let caption: typeof final | undefined = [{ ...final[0], percent: 37.5 }];
  const row = {
    id,
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date().toISOString(),
    metadata: { configured_model: "gpt-6.3-astra" },
    response_model: "gpt-6.3-astra",
    features: {},
    timing: {},
    tools: [],
    inference: { status: "insufficient" },
    behavior_summary: {
      source: "inferred",
      candidate_count: 34,
      models: final,
    },
    catalog_shares: {
      [model]: 0.561,
      ...Object.fromEntries(
        Array.from({ length: 33 }, (_, i) => ["fixture-" + i, 0.439 / 33]),
      ),
    },
  };
  try {
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: [row], total: 1 } });
    });
    await page.route(
      (address) => address.pathname === "/api/records/" + id,
      (route) => route.fulfill({ json: { ...row, caption_models: caption } }),
    );
    const link = url + "/#reply/" + id;
    await page.goto(link + "?view=detail");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const modes = page.locator(".score-switch");
    const chat = modes.getByRole("button", { name: "回复旁", exact: true });
    const ranking = modes.getByRole("button", {
      name: "终稿排名",
      exact: true,
    });
    const list = page.locator(".match-list");
    await expect(page.locator(".match-report")).toBeVisible();
    await expect(chat).toHaveAttribute("aria-pressed", "true");
    await expect(title).toContainText(model);
    await expect(title).toContainText("37.5%");
    await expect(title).not.toContainText("56.1%");
    await expect(page.locator(".report-source")).not.toContainText(
      "第 1 / 34 名",
    );
    await expect(page.locator(".caption-nearby")).toBeHidden();
    await page.goto(link);
    await expect(page.locator(".match-panel")).toBeVisible();
    await expect(title).toContainText("37.5%");
    await expect(page.locator(".match-panel")).not.toContainText("56.1%");
    const currentScore = page.locator(
      '.mh-preview[aria-current="true"] .mh-value',
    );
    await expect(currentScore).toHaveText("37.5%");
    await page.locator(".match-panel").screenshot({
      path: info.outputPath("in-chat.png"),
      animations: "disabled",
    });
    await expect(list).toBeHidden();
    await ranking.click();
    await expect(ranking).toHaveAttribute("aria-pressed", "true");
    await expect(title).toContainText(model);
    await expect(title).toContainText("56.1%");
    await expect(currentScore).toHaveText("56.1%");
    await expect(list.locator("li")).toHaveCount(34);
    await page.locator(".go-reply").click();
    await expect(page.locator(".report-source")).toContainText("第 1 / 34 名");
    await expect(title).toContainText("56.1%");
    await page.locator(".reply-tools button").first().click();
    await expect(ranking).toHaveAttribute("aria-pressed", "true");
    await expect(title).toContainText("56.1%");
    await chat.click();
    await expect(title).toContainText("37.5%");
    await expect(currentScore).toHaveText("37.5%");
    await expect(list).toBeHidden();

    // Identical or absent caption data must never restrict the full ranking.
    for (const sameOrMissing of [final, undefined]) {
      caption = sameOrMissing;
      await page.reload();
      await expect(title).toContainText("56.1%");
      await expect(modes).toBeHidden();
      await expect(list.locator("li")).toHaveCount(34);
    }
  } finally {
    await stop();
  }
});

test("all 34 scored models stay selectable beside a receipt and in details", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const id = "e".repeat(32);
  const shares = Object.fromEntries(
    Array.from({ length: 34 }, (_, i) => [
      "fixture-" + String(i).padStart(2, "0"),
      (34 - i) / 595,
    ]),
  );
  const row = {
    id,
    client: "codex",
    source: "live",
    phase: "final",
    observed_at: new Date().toISOString(),
    metadata: { configured_model: "fixture-01" },
    features: {},
    tools: [],
    timing: {},
    inference: { status: "insufficient" },
    reported_model: "fixture-01",
    model_summary: {
      source: "reported",
      models: [{ name: "fixture-01", percent: null, gray: false }],
    },
    behavior_summary: {
      source: "inferred",
      candidate_count: 34,
      models: [{ name: "fixture-00", percent: 5.7, gray: true }],
    },
    catalog_shares: shares,
    reference_match: {
      labels: ["fixture-01"],
      samples_by_config: { "fixture-01": 15, "fixture-10": 15 },
      candidate_shares: { "fixture-01": 0.8, "fixture-10": 0.2 },
      score: 0.8,
      method: "style_ensemble",
      pool: "controlled_reference",
    },
    match_explanation: {
      model: "fixture-01",
      samples: 15,
      language: "zh",
      score: {
        baseline: 0.5,
        structure: 0.3,
        wording: null,
        classes: 2,
        share: 0.8,
      },
      traits: [],
    },
  };
  try {
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: [row], total: 1 } });
    });
    await page.route(
      (address) => address.pathname === "/api/records/" + id,
      (route) => route.fulfill({ json: row }),
    );
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto(url + "/#reply/" + id);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const list = page.locator(".match-list");
    const title = page.locator(".match-main-title");
    const infoPanel = page.locator(".identity-check");
    await expect(list.locator("li")).toHaveCount(34);
    await expect(title).toContainText("fixture-00【灰测】");
    await expect(title).toContainText("5.7%");
    await expect(infoPanel).toContainText("fixture-01");
    await expect(page.locator(".match-cap")).toContainText("34 款参与排名");
    expect(await list.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(
      true,
    );
    await page.screenshot({ path: info.outputPath("all-models.png") });
    const last = list.getByRole("button", { name: /fixture-33/ });
    await last.click();
    await expect(title).toContainText("fixture-33");
    await expect(title).toContainText("0.2%");
    await page.locator(".go-reply").click();
    await expect(page.locator(".match-report")).toContainText("第 34 / 34 名");
    await expect(title).toContainText("0.2%");
    await expect(page.locator(".score-reason, .reply-reference")).toHaveCount(
      0,
    );
    await page.locator(".reply-tools button").first().click();
    await expect(last).toHaveAttribute("aria-pressed", "true");
    await expect(last).toBeInViewport();
    await list.getByRole("button", { name: /fixture-01/ }).click();
    await page.locator(".go-reply").click();
    await expect(title).toContainText("5.5%");
    await expect(page.locator(".trait-comparison")).toContainText(
      "2 款模型的独立结构对照",
    );
    await expect(page.locator(".trait-comparison")).toContainText(
      "组内匹配度 80%",
    );
    await expect(infoPanel).toContainText("fixture-00");
    await page.screenshot({ path: info.outputPath("separate-models.png") });
    await page.setViewportSize({ width: 390, height: 820 });
    await page.getByLabel("语言").selectOption("en");
    await expect(page.locator(".trait-comparison")).toContainText(
      "Separate structural comparison",
    );
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      ),
    ).toBeLessThanOrEqual(1);
    await page.screenshot({ path: info.outputPath("separate-models-en.png") });
  } finally {
    await stop();
  }
});

test("catalog coverage, independent ranking and unscored replies", async ({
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
    metadata: {},
    features: {},
    timing: {},
    tools: [],
    inference: { status: "insufficient" },
    model_summary: {
      source: "reported",
      models: [{ name: "reported-id", percent: null, gray: false }],
    },
    reported_model: "reported-id",
    catalog_shares: { alpha: 0.12, beta: 0.44, gamma: 0.44, delta: 0 } as
      Record<string, number> | undefined,
  };
  const model = {
    api: true,
    codex: null,
    kind: "text",
    base: "demo",
    canonical: null,
    samples: 50,
    state: "ready",
  };
  const models = [
    ...["alpha", "beta", "gamma", "delta", "without-score"].map((id) => ({
      ...model,
      id,
    })),
    {
      ...model,
      id: "gamma-preview",
      state: "alias",
      canonical: "gamma",
      codex: "list",
    },
    {
      ...model,
      id: "newcomer",
      api: false,
      codex: "hide",
      samples: 1,
      state: "low",
    },
    {
      ...model,
      id: "demo-audio-preview-with-an-extraordinarily-long-model-name",
      kind: "special",
      samples: 0,
      state: "unsupported",
    },
    { ...model, id: "deferred", state: "unverified", samples: 0 },
    { ...model, id: "failed", state: "unavailable", samples: 0 },
  ];
  try {
    let failed = true;
    const observed = { n: 60, hits: 47, pair_n: 11, pair_hits: 8 };
    let daily: typeof observed | undefined;
    await page.route("**/api/model-inventory", (route) =>
      failed
        ? route.fulfill({ status: 503, json: {} })
        : route.fulfill({ json: { models, daily } }),
    );
    await page.route(
      (address) => address.pathname === "/api/records/" + row.id,
      (route) => route.fulfill({ json: row }),
    );
    await page.route("**/api/state?*", async (route) => {
      const state = await (await route.fetch()).json();
      await route.fulfill({ json: { ...state, records: [row], total: 1 } });
    });
    await page.goto(url + "/#analysis-fingerprint");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const catalog = page.locator(".model-inventory");
    const rows = catalog.locator("tbody tr");
    const filters = catalog.getByRole("combobox");
    const query = catalog.getByRole("searchbox");
    await expect(catalog).toContainText("无法读取模型目录");
    failed = false;
    await catalog.getByRole("button", { name: "重新读取" }).click();
    await expect(rows).toHaveCount(models.length);
    const check = catalog.locator(".inventory-daily");
    await expect(check).toHaveCount(0);
    daily = { n: 0, hits: 0, pair_n: 0, pair_hits: 0 };
    await page.reload();
    await expect(check).toHaveText("新版本还没有可核对的本机回复");
    daily = { ...daily, n: 4 };
    await page.reload();
    await expect(check).toContainText("指纹首位命中 0 条");
    await expect(check).not.toContainText("二选一");
    daily = observed;
    await page.reload();
    await expect(check).toContainText(
      "本机最近 60 条有回报的回复，指纹首位命中 47 条",
    );
    await expect(check).toContainText("两款 6.2 二选一命中 8/11");
    await filters.selectOption("codex");
    await expect(rows).toHaveCount(2);
    await expect(catalog).toContainText("Codex 隐藏");
    await expect(catalog).toContainText("→ gamma");
    await filters.selectOption("ready");
    await expect(rows).toHaveCount(5);
    await query.fill("MISSING");
    await expect(catalog).toContainText("没有符合条件的型号");
    await query.clear();
    await filters.selectOption("");
    await expect(catalog).toContainText("实测未完成");
    await expect(catalog).toContainText("尚未实测");
    await expect(catalog).toContainText("非通用文本");

    const checkLayout = async (width: number, label: string) => {
      await page.setViewportSize({ width, height: 900 });
      await expect(catalog.locator("table")).toBeVisible();
      expect(
        await catalog
          .locator(".inventory-scroll")
          .evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth - innerWidth,
        ),
      ).toBeLessThanOrEqual(1);
      await catalog.screenshot({
        path: info.outputPath(label + "-" + width + ".png"),
      });
    };
    await checkLayout(320, "catalog");
    await page.getByLabel("语言").selectOption("en");
    await expect(check).toContainText("47 of the latest 60");
    await expect(check).toContainText("8/11 correct");
    await checkLayout(320, "catalog-en");
    await page.getByLabel("Language").selectOption("zh-CN");
    await checkLayout(1440, "catalog");
    await page.goto(url + "/#reply/" + row.id + "?view=detail");
    await catalog.locator("summary").click();
    await expect(catalog).toContainText("在 4 款模型中的相对匹配度");
    await expect(catalog).not.toContainText("与主评分不同");
    await expect(check).toHaveCount(0);
    await expect(page.locator(".match-main-title")).toContainText(
      "reported-id",
    );
    await expect(rows.locator("td:last-child small")).toHaveText([
      "#1",
      "#1",
      "#3",
      "#4",
    ]);
    await expect(rows.filter({ hasText: "delta" })).toContainText("0%");
    await expect(rows.filter({ hasText: "without-score" })).toContainText("—");
    await expect(rows.filter({ hasText: "gamma-preview" })).toContainText("—");
    await checkLayout(1440, "reply");
    await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await checkLayout(320, "reply");
    await query.fill("ALPHA");
    await expect(rows).toHaveCount(1);
    await expect(rows).toContainText("#3");
    await query.clear();
    await filters.selectOption("ranked");
    await expect(rows).toHaveCount(4);
    await filters.selectOption("");
    await page.getByLabel("语言").selectOption("en");
    await expect(catalog).toContainText(
      "Relative match shares across 4 models",
    );
    await checkLayout(320, "reply-en");
    await checkLayout(768, "reply-en");
    await page.getByLabel("Language").selectOption("zh-CN");
    row.catalog_shares = undefined;
    await page.goto(url + "/#analysis-timeline");
    await page
      .locator(".reply-timeline tbody tr")
      .first()
      .getByRole("button")
      .click();
    await catalog.locator("summary").click();
    await expect(catalog).toContainText("没有全型号评分");
    await expect(check).toHaveCount(0);
    await expect(rows).toHaveCount(models.length);
    await expect(catalog.locator("thead th")).toHaveCount(2);
    await checkLayout(390, "drawer");
  } finally {
    await stop();
  }
});
