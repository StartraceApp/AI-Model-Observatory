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
      (route) =>
        route.fulfill({
          json: { ...row, caption_models: preview, caption_weak: true },
        }),
    );
    await page.goto(url + "/#reply/" + id);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const nearby = page.locator(".caption-nearby");
    const modes = page.locator(".score-switch");
    const chat = modes.getByRole("button", { name: "即时结果", exact: true });
    const ranking = modes.getByRole("button", {
      name: "完整分析",
      exact: true,
    });
    const list = page.locator(".match-list");
    const back = page.locator(".reply-tools button").first();
    const expectCaption = async () => {
      await expect(chat).toHaveAttribute("aria-pressed", "true");
      await expect(ranking).toHaveAttribute("aria-pressed", "false");
      await expect(title).toContainText(preview[0].name + "【灰测】");
      await expect(title).toContainText("41.7%");
      await expect(
        page.getByText(/难以区分，仅凭排名无法判断模型是否切换/),
      ).toBeVisible();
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
    const inChat = modes.getByRole("button", { name: "Instant result", exact: true });
    const finalRanking = modes.getByRole("button", {
      name: "Full analysis",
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
    await page.unrouteAll({ behavior: "wait" });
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
  let flags = {};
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
      (route) => route.fulfill({ json: { ...row, caption_models: caption, ...flags } }),
    );
    const link = url + "/#reply/" + id;
    await page.goto(link + "?view=detail");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const title = page.locator(".match-main-title");
    const modes = page.locator(".score-switch");
    const chat = modes.getByRole("button", { name: "即时结果", exact: true });
    const ranking = modes.getByRole("button", {
      name: "完整分析",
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

    // Equal scores can still have different send-time and final assessments.
    caption = final;
    flags = {
      caption_weak: true,
      caption_tentative: true,
      behavior_summary: { ...row.behavior_summary, weak: true },
    };
    await page.reload();
    await expect(chat).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".match-panel")).toContainText("弱倾向。几种评分");
    await expect(page.locator(".identity-check")).toContainText("弱倾向");
    await page.locator(".go-reply").click();
    const report = page.locator(".match-report");
    await expect(report).toContainText("弱倾向。几种评分");
    await ranking.click();
    await expect(report).toContainText("难以区分，仅凭排名");
    await expect(report).not.toContainText("弱倾向");
    await expect(title).toContainText("56.1%");
    await chat.click();
    await page.getByLabel("语言").selectOption("en");
    await expect(report).toContainText("Tentative. The scoring methods");
  } finally {
    await page.unrouteAll({ behavior: "wait" });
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
    response_model: "fixture-01",
    probe_check: {
      kind: "both", model: "fixture-01", at: new Date(Date.now() - 3600000).toISOString(),
      automatic: false, changed: true, rank: 2, top: "fixture-01",
    },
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
    let stale = false;
    await page.route(
      (address) => address.pathname === "/api/records/" + id,
      (route) => {
        const model = new URL(route.request().url()).searchParams.get("explain") || "fixture-00";
        if (stale) return route.fulfill({json: row});
        const share = shares[model];
        const structure = model === "fixture-01" ? -0.003 : 0;
        const score = {
          baseline: 1 / 34, classes: 34, share,
          rank: 1 + Object.values(shares).filter(x => x > share).length,
          without_bias: model === "fixture-00" ? {share: 0.053, rank: 1}
            : model === "fixture-01" ? {share: 0.037, rank: 11}
            : {share: 0.0018, rank: 34},
          parts: [
            {key:"prior",delta:0.01,alone:0.04},
            {key:"wording",delta:share-1/34-0.01-structure,alone:0.02},
            ...(structure ? [{key:"structure",delta:structure,alone:0.023}] : []),
          ]
        };
        return route.fulfill({json:{...row,match_explanation:{
          ...row.match_explanation, scope:"catalog", model, score,
        }}});
      },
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
    await expect(page.locator(".id-probe")).toContainText("两项专测都支持第 2 名");
    await expect(page.locator(".id-probe")).toContainText("fixture-01");
    await expect(list.getByRole("button", { name: /fixture-01/ })).toContainText("综合参考");
    await expect(list.locator("li").first()).toContainText("fixture-00");
    await page.locator(".go-reply").click();
    await expect(page.locator(".score-reason h3")).toContainText("5.7%");
    await expect(page.locator(".score-without-bias")).toContainText("5.3%，仍排第 1。");
    await expect(page.locator(".report-disagreement")).toContainText("fixture-01");
    await expect(page.locator(".id-probe")).toContainText("数字指纹与 TraceOne");
    await page.locator(".reply-tools button").first().click();
    await expect(list.locator("li")).toHaveCount(34);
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
    const why = page.locator('.score-reason[data-catalog="true"]');
    await expect(page.locator(".report-disagreement")).toHaveCount(0);
    await expect(why.locator("h3")).toContainText("0.2%");
    const method = why.locator(".score-method");
    const total = method.locator(".score-total");
    await expect(why.locator(".score-line")).toHaveCount(2);
    await expect(why.locator(".score-line.start")).toHaveCount(0);
    await expect(total).toBeHidden();
    await expect(why.locator(".score-without-bias")).toHaveCount(0);
    await method.locator("summary").click();
    await expect(total).toBeVisible();
    await expect(total).toContainText("34 款平分的参考值");
    await expect(total.locator("dd")).toHaveText(["2.94%", "-2.77 个百分点", "0.2%"]);
    await expect(method).toContainText("与本条文字无关");
    await expect(method).toContainText("不影响排名");
    await expect(why.locator('[data-dir="negative"]')).toContainText("用词习惯");
    await expect(page.locator(".reply-reference")).toHaveCount(0);
    await page.locator(".reply-tools button").first().click();
    await expect(last).toHaveAttribute("aria-pressed", "true");
    await expect(last).toBeInViewport();
    await list.getByRole("button", { name: /fixture-01/ }).click();
    await page.locator(".go-reply").click();
    await expect(title).toContainText("5.5%");
    await expect(why.locator("h3")).toContainText("5.5%");
    await expect(total).toBeHidden();
    await expect(why.locator(".score-line")).toHaveCount(3);
    await expect(why.locator("[data-dir=negative]")).toContainText("句式与排版");
    await expect(why.locator("[data-dir=positive]")).toHaveCount(2);
    await expect(why.locator(".score-without-bias")).toBeVisible();
    await expect(why.locator(".score-without-bias")).toContainText("3.7%，改排第 11。");
    await method.locator("summary").click();
    await expect(total.locator("dd")).toHaveText(["2.94%", "+2.61 个百分点", "5.5%"]);
    await expect(method).toContainText("同时去掉全部候选主评分中的固定偏移");
    await expect(page.locator(".reply-document")).not.toContainText("组内匹配度");
    await expect(page.locator(".reply-reference")).toHaveCount(0);
    await expect(infoPanel).toContainText("fixture-00");
    await page.screenshot({ path: info.outputPath("separate-models.png") });
    await page.setViewportSize({ width: 390, height: 820 });
    await page.getByLabel("语言").selectOption("en");
    await expect(why.locator("h3")).toContainText("5.5%");
    await expect(total).toContainText("Equal share across 34 models");
    await expect(total.locator("dd")).toHaveText(["2.94%", "+2.61 pp", "5.5%"]);
    await expect(why.locator("[data-dir=negative]")).toContainText("Phrasing and layout");
    await expect(why.locator(".score-without-bias")).toContainText("3.7% and move to #11.");
    await expect(method).toContainText("every candidate’s primary score");
    await expect(page.locator(".id-probe")).toContainText("Both checks favor text candidate #2");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      ),
    ).toBeLessThanOrEqual(1);
    await page.screenshot({ path: info.outputPath("separate-models-en.png") });
    stale = true;
    await page.reload();
    await expect(title).toContainText("5.5%");
    await expect(page.locator(".score-reason, .reply-reference")).toHaveCount(0);
  } finally {
    await page.unrouteAll({ behavior: "wait" });
    await stop();
  }
});

const emptyAudit = {
  version: "fixture",
  total: 0,
  missing: 0,
  excluded: 0,
  unscored: 0,
  n: 0,
  hits: 0,
  alt_hits: 0,
  pooled: 0,
  top3: 0,
  weak: 0,
  weak_hits: 0,
  models: 0,
  threads: 0,
  preview_n: 0,
  preview_hits: 0,
  rows: [],
};

test("daily audit compares the same replies, including weak results, without a new model call", async ({
  page,
  request,
}, info) => {
  const { url, run, stop } = await startLocalService(request);
  const daily = { n: 23, hits: 7, pair_n: 3, pair_hits: 1 };
  const trial = { n: 7, hits: 5, base_hits: 4, gained: 2, lost: 1 };
  const short = { n: 2, hits: 1, base_hits: 0, gained: 1, lost: 0, used: 1 };
  const first = {
    ...emptyAudit,
    total: 17,
    missing: 2,
    excluded: 1,
    unscored: 2,
    n: 12,
    hits: 8,
    alt_hits: 9,
    pooled: 5,
    top3: 10,
    weak: 7,
    weak_hits: 4,
    threads: 3,
    models: 1,
    preview_n: 8,
    preview_hits: 5,
    lengths: [
      { band: "short", n: 2, hits: 0 },
      { band: "medium", n: 3, hits: 2 },
      { band: "long", n: 7, hits: 6 },
    ],
    rows: [
      {
        model: "synthetic-model-with-a-long-identifier",
        n: 12,
        hits: 8,
        alt_hits: 9,
        weak: 7,
      },
    ],
  };
  type RankingTrial = typeof trial & {
    model: string;
    short_n: number;
    short_base_hits: number;
    short_hits: number;
  };
  let audit: Omit<typeof first, "lengths"> & {
    lengths?: typeof first.lengths;
    channels?: Record<string, Record<string, number>>;
    preview_changed?: number;
    preview_final_hits?: number;
    calibration?: typeof trial;
    short_context?: typeof short;
    zh_offset?: (typeof trial & { model: string })[];
    balanced?: RankingTrial[];
    signature?: RankingTrial[];
    recent?: RankingTrial[];
  } = emptyAudit;
  let offline = false;
  const posts: string[] = [];
  try {
    await page.clock.install();
    await page.route("**/api/model-inventory", (route) =>
      offline
        ? route.fulfill({ status: 503, json: {} })
        : route.fulfill({ json: { models: [], daily, audit } }),
    );
    await page.goto(url + "/#analysis-fingerprint");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    page.on("request", (req) => {
      if (req.method() === "POST" && /\/api\/(probes|gray-lab)/.test(req.url()))
        posts.push(req.url());
    });
    const panel = page.locator(".inventory-audit");
    const history = page.locator(".inventory-daily");
    const capture = async (width: number, name: string) => {
      await page.setViewportSize({ width, height: 920 });
      expect(
        await panel.evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth - innerWidth,
        ),
      ).toBeLessThanOrEqual(1);
      await panel.screenshot({
        path: info.outputPath(name + ".png"),
        animations: "disabled",
      });
    };
    await expect(panel).toContainText("暂时没有可核对的回复");
    const signature = panel.locator('[data-trial="signature"]');
    await expect(signature).toHaveCount(0);
    await expect(panel.locator("progress")).toHaveCount(0);
    await expect(history).toContainText("历史回放");
    await expect(history).toContainText("指纹首位命中 7 条");
    await expect(history).not.toContainText("二选一");
    audit = {
      ...first, calibration: trial, short_context: short,
      channels: {
        all: { n: 11, primary: 6, auxiliary: 4, combined: 7, gained: 2, lost: 1, both_wrong: 3 },
        zh_short: { n: 2, primary: 0, auxiliary: 1, combined: 0, gained: 0, lost: 0, both_wrong: 1 },
        confusions: [
          { reported: first.rows[0].model, first: "other-long-synthetic-model-name", n: 3,
            short_n: 2, primary: 2, auxiliary: 1, both: 1 },
        ],
      },
      preview_changed: 3,
      preview_final_hits: 6,
      recent: [{
        model: first.rows[0].model, n: 5, base_hits: 2, hits: 3, gained: 2, lost: 1,
        short_n: 3, short_base_hits: 1, short_hits: 2,
      }],
      zh_offset: [{ model: first.rows[0].model, n: 2, base_hits: 0, hits: 1, gained: 1, lost: 0 }],
      balanced: [{
        model: first.rows[0].model, n: 9, base_hits: 6, hits: 5, gained: 1, lost: 2,
        short_n: 2, short_base_hits: 0, short_hits: 1,
      }],
      signature: [{
        ...trial, model: first.rows[0].model, hits: 3, gained: 0, lost: 1,
        short_n: 1, short_base_hits: 0, short_hits: 0,
      }],
    };
    await page.clock.fastForward(31000);
    await expect(panel).toContainText("可核对 12/17 条");
    await expect(history).toHaveCount(0);
    await expect(panel.locator(".audit-ranks strong")).toHaveText([
      "66.7%",
      "75%",
    ]);
    await expect(panel).toContainText("5/12 条结合了同一会话");
    await expect(panel).toContainText("正式版前三命中 10/12");
    await expect(panel).toContainText("难以区分 7/12，其中正式版命中 4 条");
    await expect(panel).toContainText("含弱倾向，按当时判定");
    await expect(panel).toContainText("暂时无法判断能否区分不同模型");
    const lengths = panel.locator(".audit-lengths");
    const calibration = panel.locator(".audit-calibration");
    const context = panel.locator(".audit-short-context");
    const offset = panel.locator(".audit-offset");
    const balanced = panel.locator('[data-trial="balanced"]');
    await expect(signature).toBeHidden();
    await expect(balanced).toBeHidden();
    await expect(offset).toBeHidden();
    await expect(lengths).toBeHidden();
    await expect(calibration).toBeHidden();
    await expect(context).toBeHidden();
    await panel.locator("summary").click();
    await expect(panel).toContainText("不影响即时结果");
    await expect(signature).toContainText("34 款指纹排名 · 候选版对照");
    const recent = panel.locator('[data-trial="recent"]');
    await expect(recent).toContainText("近期专测有帮助吗？");
    await expect(recent).toContainText("全部回复 2/5 → 3/5");
    await expect(recent).toContainText("中文短答 1/3 → 2/3");
    await expect(recent).toContainText("改对 2 条 · 改错 1 条");
    await expect(signature).toContainText("按终稿响应体回报的型号分组");
    await expect(signature).toContainText("只做对照，不改变正式排名");
    await expect(signature).toContainText("样本少时无法判断优劣");
    await expect(signature.locator("strong")).toHaveText(first.rows[0].model);
    await expect(signature).toContainText("全部回复 4/7 → 3/7");
    await expect(signature).toContainText("中文短答 0/1 → 0/1");
    await expect(signature.locator("em")).toHaveText("少认对 1 条");
    await expect(balanced).toContainText("按语种和长度平衡训练 · 实验");
    await expect(balanced).toContainText("正式版 → 实验版");
    await expect(balanced.locator("strong")).toHaveText(first.rows[0].model);
    await expect(balanced).toContainText("全部回复 6/9 → 5/9");
    await expect(balanced).toContainText("中文短答 0/2 → 1/2");
    await expect(balanced.locator("em")).toHaveText("少认对 1 条");
    await expect(balanced).toContainText("改对 1 条 · 改错 2 条");
    await expect(offset).toContainText("中文短回复 · 固定偏移核对");
    await expect(offset.locator("strong")).toHaveText(first.rows[0].model);
    await expect(offset.locator("span")).toHaveText([
      "正式版 0/2", "去掉偏移 1/2", "改对 1 条 · 改错 0 条",
    ]);
    await expect(context).toContainText("短回复实验");
    await expect(context).toContainText("同批 2 条新短回复中，1 条用了前文");
    await expect(context.locator("span")).toHaveText([
      "正式版 0/2",
      "结合前文 1/2",
      "改对 1 条 · 改错 0 条",
    ]);
    await expect(calibration).toContainText("Codex 校正实验");
    await expect(calibration).toContainText("同批 7 条回复的首位命中");
    await expect(calibration.locator("span")).toHaveText([
      "正式版 4/7",
      "校正后 5/7",
      "改对 2 条 · 改错 1 条",
    ]);
    await expect(panel.locator(".audit-ranks")).toContainText("三轮首位命中");
    await expect(lengths).toBeVisible();
    await expect(lengths).toContainText("按回复长度 · 正式版首位命中");
    await expect(lengths.locator("span")).toHaveText([
      "短回复 0/2 0%",
      "中等长度 2/3 66.7%",
      "长回复 6/7 85.7%",
    ]);
    await expect(lengths.locator("span").nth(1)).toHaveAttribute(
      "title",
      "本机估算长度 256–511 单位",
    );
    await expect(panel.locator("li")).toHaveCount(1);
    await expect(panel).toContainText("预览首位命中 5 条");
    await expect(panel).toContainText("同一批终稿命中 6 条，页脚与终稿首位不同的有 3 条");
    const channels = panel.locator(".audit-channels");
    await expect(channels.locator("tbody td")).toHaveText(["6/11", "4/11", "7/11", "0/2", "1/2", "0/2"]);
    await expect(channels).toContainText("合并后改对 2 条、改错 1 条");
    await expect(channels).toContainText("3 条，其中普通中文短答 2 条");
    await expect(channels).toContainText("两路都选它的有 1 条");
    await expect(panel).not.toContainText("二选一");
    await expect(panel).toContainText(
      "缺少回执 2 条 · 已排除 1 条 · 未评分 2 条",
    );
    await capture(1440, "audit");
    await capture(320, "audit-narrow");
    await page.getByLabel("语言").selectOption("en");
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(panel).toContainText("Only one model reported");
    await expect(channels).toContainText("Short Chinese replies");
    await expect(channels).toContainText("primary 2, auxiliary 1, both 1");
    await expect(panel).toContainText("The first choice changed on 3.");
    await expect(signature).toContainText("final response body");
    await expect(recent).toContainText("Did recent checks help?");
    await expect(signature).toContainText("current → candidate");
    await expect(signature).toContainText("All replies 4/7 → 3/7");
    await expect(signature).toContainText("Short Chinese replies 0/1 → 0/1");
    await expect(context).toContainText("Short reply trial");
    await expect(balanced).toContainText("current → trial");
    await expect(balanced).toContainText("All replies 6/9 → 5/9");
    await expect(balanced).toContainText("Short Chinese replies 0/2 → 1/2");
    await expect(balanced.locator("em")).toHaveText("1 fewer");
    await expect(balanced).toContainText("1 corrected · 2 new errors");
    await expect(offset).toContainText("Chinese short replies");
    await expect(offset.locator("span")).toHaveText([
      "Current 0/2", "Without bias 1/2", "1 corrected · 0 new errors",
    ]);
    await expect(context).toContainText(
      "Context used for 1/2 new short replies",
    );
    await expect(context.locator("span")).toHaveText([
      "Current 0/2",
      "With context 1/2",
      "1 corrected · 0 new errors",
    ]);
    await expect(calibration).toContainText(
      "Top matches on the same 7 replies",
    );
    await expect(calibration.locator("span")).toHaveText([
      "Current 4/7",
      "Calibrated 5/7",
      "2 corrected · 1 new error",
    ]);
    await expect(lengths).toContainText("Current top matches by reply length");
    await expect(lengths.locator("span")).toHaveText([
      "Short 0/2 0%",
      "Medium 2/3 66.7%",
      "Long 6/7 85.7%",
    ]);
    await capture(320, "audit-narrow-en");
    await capture(1440, "audit-wide-en");
    audit = {
      ...first,
      lengths: first.lengths.slice(1),
      balanced: [],
      signature: [{
        model: "no-valid-scores", n: 0, hits: 0, base_hits: 0, gained: 0, lost: 0,
        short_n: 0, short_base_hits: 0, short_hits: 0,
      }],
      calibration: { n: 0, hits: 0, base_hits: 0, gained: 0, lost: 0 },
      short_context: {
        n: 0,
        hits: 0,
        base_hits: 0,
        gained: 0,
        lost: 0,
        used: 0,
      },
    };
    await page.clock.fastForward(31000);
    await expect(lengths.locator("span")).toHaveCount(2);
    await expect(channels).toHaveCount(0);
    await expect(signature).toHaveCount(0);
    await expect(offset).toHaveCount(0);
    await expect(balanced).toHaveCount(0);
    await expect(calibration).toContainText("Waiting for new replies");
    await expect(calibration).not.toContainText("0/0");
    await expect(context).toContainText("Waiting for new short replies");
    await expect(context).not.toContainText("0/0");
    offline = true;
    await page.clock.fastForward(31000);
    await expect(page.locator(".model-inventory")).toContainText(
      "Refresh failed",
    );
    await expect(panel.locator("li")).toHaveCount(1);
    offline = false;
    audit = {
      ...first,
      models: 2,
      lengths: undefined,
      signature: [
        { ...trial, model: "synthetic-a", short_n: 2, short_base_hits: 1, short_hits: 1 },
        { model: "synthetic-b", n: 2, hits: 1, base_hits: 1, gained: 0, lost: 0,
          short_n: 0, short_base_hits: 0, short_hits: 0 },
      ],
      balanced: [
        {
          model: "synthetic-a", n: 7, base_hits: 4, hits: 5, gained: 2, lost: 1,
          short_n: 2, short_base_hits: 1, short_hits: 0,
        },
        {
          model: "synthetic-b", n: 3, base_hits: 2, hits: 2, gained: 1, lost: 1,
          short_n: 0, short_base_hits: 0, short_hits: 0,
        },
      ],
      rows: [
        { model: "synthetic-a", n: 8, hits: 5, alt_hits: 5, weak: 5 },
        { model: "synthetic-b", n: 4, hits: 3, alt_hits: 4, weak: 2 },
      ],
    };
    await page.clock.fastForward(31000);
    await expect(panel.locator("li")).toHaveCount(2);
    await expect(signature.locator("strong")).toHaveText(["synthetic-a", "synthetic-b"]);
    await expect(signature.locator(".audit-trial").last()).toContainText("No samples");
    await expect(signature).not.toContainText("0/0");
    await expect(balanced.locator("strong")).toHaveText(["synthetic-a", "synthetic-b"]);
    await expect(balanced.locator(".audit-trial").first()).toContainText("All replies 4/7 → 5/7");
    await expect(balanced.locator(".audit-trial").first()).toContainText("Short Chinese replies 1/2 → 0/2");
    await expect(balanced.locator(".audit-trial").first().locator("em")).toHaveText("1 fewer");
    await expect(balanced.locator(".audit-trial").last()).toContainText("No samples");
    await expect(balanced).not.toContainText("0/0");
    await expect(lengths).toHaveCount(0);
    await expect(calibration).toHaveCount(0);
    await expect(context).toHaveCount(0);
    await expect(panel.locator(".audit-limit")).toHaveCount(0);
    await expect(page.locator(".model-inventory")).not.toContainText(
      "Refresh failed",
    );
    await capture(960, "audit-two-models");
    expect(posts).toEqual([]);
  } finally {
    await page.unrouteAll({ behavior: "wait" });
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
    let audit: typeof emptyAudit | undefined;
    await page.route("**/api/model-inventory", (route) =>
      failed
        ? route.fulfill({ status: 503, json: {} })
        : route.fulfill({ json: { models, daily, audit } }),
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
    await expect(check).not.toContainText("二选一");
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
    await expect(check).not.toContainText("8/11 correct");
    await expect(check).toContainText("Before the update");
    await checkLayout(320, "catalog-en");
    await page.getByLabel("Language").selectOption("zh-CN");
    await checkLayout(1440, "catalog");
    audit = emptyAudit;
    await page.goto(url + "/#reply/" + row.id + "?view=detail");
    await catalog.locator("summary").click();
    await expect(catalog).toContainText("在 4 款模型中的相对匹配度");
    await expect(catalog.locator(".inventory-audit")).toHaveCount(0);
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
    await page.unrouteAll({ behavior: "wait" });
    await stop();
  }
});
