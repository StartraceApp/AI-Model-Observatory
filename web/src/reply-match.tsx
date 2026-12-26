import { useI18n } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { OrbitArt } from "./orbit";
import { IdentityCheck } from "./identity-check";
import type { Row } from "./main";

const uiPaths = {
  copy: "M9 8h10a2 2 0 0 1 2 2v10a1 1 0 0 1-1 1H10a2 2 0 0 1-2-2V9a1 1 0 0 1 1-1ZM4 15a1 1 0 0 1-1-1V5a2 2 0 0 1 2-2h9a1 1 0 0 1 1 1",
  check: "m4 12 5 5L20 6",
  automatic: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Z",
  display:
    "M5 4h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM8 21h8M12 17v4",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3.6 2.3",
  monitor: "M2 12h5l3-7 4 14 3-7h5",
  arrow: "M5 12h14m-6-6 6 6-6 6",
  back: "M19 12H5m6-6-6 6 6 6",
  next: "m9 6 6 6-6 6",
  moon: "M20.6 13.8A9 9 0 0 1 10.2 3.4a9 9 0 1 0 10.4 10.4Z",
  sun: "M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  settings: "M4 6h7m4 0h5M4 12h3m4 0h9M4 18h10m4 0h2M11 4v4M7 10v4m7 2v4",
  refresh:
    "M19.5 8A8.2 8.2 0 0 0 5.7 6.6L3.5 9m0-5v5h5m-4 7a8.2 8.2 0 0 0 13.8 1.4l2.2-2.4m0 5v-5h-5",
  bell: "M5.5 10a6.5 6.5 0 0 1 13 0v3.2l1.6 3.2a.75.75 0 0 1-.7 1.1H4.6a.75.75 0 0 1-.7-1.1l1.6-3.2Zm4.1 10.2a3.3 3.3 0 0 0 4.8 0M12 2v1.5",
  history: "M3.5 10a8.8 8.8 0 1 1 .5 6M3 5v5h5m4-2v5l3 2",
  graph: "M4 20v-7m5 7V5m6 15V9m5 11V3",
  fingerprint:
    "M3.5 10a8.5 8.5 0 0 1 17 0M2.8 15.8c.6-1.1.7-2 .7-3.1M5 18.7c1.4-2 1.8-4.4 1.8-8.6a5.2 5.2 0 0 1 10.4 0c0 4.6-.5 7.9-1.6 10.8M8.3 20.7c1.2-2.3 1.9-5.3 1.9-10.6a1.8 1.8 0 1 1 3.6 0c0 2.2 0 3.4-.2 4.8m-.5 2.9L12 22m8.5-9-.7 4.2",
};
export function Glyph({
  name,
  size = 18,
}: {
  name: keyof typeof uiPaths;
  size?: number;
}) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={uiPaths[name]} />
      {name === "automatic" && (
        <path d="M12 3a9 9 0 0 1 0 18Z" fill="currentColor" stroke="none" />
      )}
    </svg>
  );
}

type Model = { name: string; percent: number | null; gray: boolean };
export type ModelSummary = {
  source:
    | "reported"
    | "inferred"
    | "configured"
    | "requested"
    | "reference"
    | "unknown";
  models: Model[];
  catalog_scope?: { reason: keyof typeof scopeCopy };
  multiple_reports?: boolean;
  candidate_count?: number;
  weak?: boolean;
  tentative?: boolean;
};

export function uncertaintyText(view: ModelSummary) {
  return view.tentative
    ? "弱倾向。几种评分的第一名相同，但领先幅度不足以确认型号。"
    : "难以区分，仅凭排名无法判断模型是否切换。";
}

const scopeCopy = {
  unlisted_receipt: ["终稿型号未收录", "终稿回执中的型号不在本机目录中，可能是新型号。"],
  unlisted_step: ["步骤型号未收录", "只有中间步骤回报了库外型号，终稿型号尚未确认。"],
  unlisted_target: ["目标型号未收录", "请求或配置中的型号不在本机目录中。缺少终稿回执，不能据此确定实际型号。"],
  unsupported: ["缺少文字样本", "目录中已有该型号，但缺少可供比对的文字样本。"],
  atypical: ["可能是库外模型", "这条回复的文字特征明显偏离已有样本，仅凭文字无法确认新型号。"],
  ambiguous: ["难以区分", "文字证据不足，无法确定是哪款模型。"],
} as const;

export function catalogScope(
  row: Pick<ModelSummary, "catalog_scope">,
  view?: ReturnType<typeof modelView>,
) {
  const reason = row.catalog_scope?.reason;
  if (view?.sent || !reason || !Object.hasOwn(scopeCopy, reason)) return;
  const [title, note] = scopeCopy[reason];
  return { title, note, primary: view?.source === "inferred" && !view.picked };
}

export function ScopeNote({
  scope, similar,
}: {
  scope: NonNullable<ReturnType<typeof catalogScope>>;
  similar?: Model;
}) {
  const { t, locale } = useI18n();
  return (
    <div className="catalog-scope">
      <p>{t(scope.note)}</p>
      {scope.primary && similar?.percent != null && (
        <p>
          {t("库内相似度")} · <b>{similar.name}</b>
          {similar.gray && <span className="match-gray">{t("【灰测】")}</span>}
          {" "}{similar.percent.toLocaleString(locale, { maximumFractionDigits: 1 })}%
        </p>
      )}
    </div>
  );
}

export function recordSummary(r: Row): ModelSummary {
  const entry = (name: string): Model => ({ name, percent: null, gray: false });
  // /state has the raw IDs before /records supplies their rollout markers.
  // Treat conflicting requests as peers even if an old inference is present.
  const reported: Model[] =
    r.model_summary?.source === "reported" ? r.model_summary.models : [];
  const names = new Set<string>(reported.map((m) => m.name));
  if (Array.isArray(r.reported_models)) {
    for (const name of r.reported_models) {
      if (typeof name === "string" && name) names.add(name);
    }
  }
  if (r.reported_model) names.add(r.reported_model);
  if (names.size) {
    const gray = new Set(reported.filter((m) => m.gray).map((m) => m.name));
    return {
      source: "reported",
      multiple_reports: names.size > 1,
      models: Array.from(names, (name) => ({
        ...entry(name),
        gray: gray.has(name),
      })),
    };
  }
  if (r.model_summary) return r.model_summary;
  const match = r.reference_match;
  if (
    match?.labels?.length &&
    Object.keys(match.samples_by_config ?? {}).length > 1
  ) {
    return {
      source: "inferred",
      models: match.labels.map((name: string) => {
        const share = match.candidate_shares?.[name];
        return {
          ...entry(name),
          percent: share == null ? null : Math.round(1000 * share) / 10,
        };
      }),
    };
  }
  if (r.metadata.requested_model_slug)
    return {
      source: "requested",
      models: [entry(r.metadata.requested_model_slug)],
    };
  if (r.metadata.configured_model)
    return {
      source: "configured",
      models: [entry(r.metadata.configured_model)],
    };
  return { source: "unknown", models: [] };
}

// Compare the two displayed lists, never the model the user picked to inspect.
function changedCaption(row: Row, final?: ModelSummary) {
  const sent = row.caption_models;
  if (final?.source !== "inferred" || !final.models.length || !sent?.length)
    return;
  if (
    (row.caption_weak != null &&
      (row.caption_weak !== !!final.weak ||
        !!row.caption_tentative !== !!final.tentative)) ||
    sent.length !== final.models.length ||
    sent.some((model, i) => {
      const other = final.models[i];
      return (
        model.name !== other.name ||
        model.percent !== other.percent ||
        model.gray !== other.gray
      );
    })
  )
    return sent;
}

export function ScoreSwitch({
  id,
  view,
  detail = false,
  onSelectFinal,
}: {
  id: string;
  view: ReturnType<typeof modelView>;
  detail?: boolean;
  onSelectFinal?: (final: boolean) => void;
}) {
  const { t } = useI18n();
  if (!view.caption) return null;
  function select(final: boolean) {
    if (final === !view.sent) return;
    if (onSelectFinal) return onSelectFinal(final);
    location.replace(
      detail ? detailHash(id, "", final) : monitorHash(id, "", final),
    );
  }
  return (
    <div className="score-switch" role="group" aria-label={t("指纹来源")}>
      <button
        type="button"
        aria-pressed={view.sent}
        onClick={() => select(false)}
      >
        {t("即时结果")}
      </button>
      <button
        type="button"
        aria-pressed={!view.sent}
        onClick={() => select(true)}
      >
        {t("完整分析")}
      </button>
    </div>
  );
}

export function CaptionNearby({ models }: { models: Model[] }) {
  const { t, locale } = useI18n();
  return (
    <aside className="caption-context" aria-label={t("发送时预览")}>
      {models.length > 1 && (
        <ol className="caption-nearby">
          {models.slice(1).map(({ name, percent, gray }) => (
            <li key={name}>
              <span>
                {name}
                {gray && <span className="match-gray">{t("【灰测】")}</span>}
              </span>
              {percent != null && (
                <b>
                  {percent.toLocaleString(locale, { maximumFractionDigits: 1 })}
                  %
                </b>
              )}
            </li>
          ))}
        </ol>
      )}
      <span>{t("即时结果与聊天中显示的分数一致。完整分析会按最终收到的正文重新计算，分数可能变化。")}</span>
    </aside>
  );
}

// Resolve selections against this reply's ranking, never against the URL alone.
export function modelView(row: Row, requested = "", finalScores = false) {
  const identity = recordSummary(row);
  const behavior: ModelSummary | undefined = row.behavior_summary;
  const catalog = Boolean(
    row.catalog_shares &&
    behavior?.source === "inferred" &&
    behavior.candidate_count &&
    behavior.candidate_count === Object.keys(row.catalog_shares).length,
  );
  const summary = catalog && behavior ? behavior : identity;
  const { source, models } = summary;
  const shares: Record<string, number> =
    (catalog ? row.catalog_shares : row.reference_match?.candidate_shares) ??
    {};
  const scores = Object.entries(shares)
    .filter(
      ([name, value]) =>
        name && Number.isFinite(value) && value >= 0 && value <= 1,
    )
    .sort(([a, x], [b, y]) => y - x || (a < b ? -1 : a > b ? 1 : 0));
  // The classifier and the reference library may use different rankings.
  const comparable =
    source === "inferred" &&
    scores.length > 1 &&
    (!catalog ||
      (scores.length === summary.candidate_count &&
        Math.abs(scores.reduce((total, [, n]) => total + n, 0) - 1) < 1e-6)) &&
    models.length > 0 &&
    models.every(
      (m) =>
        m.percent != null &&
        Object.hasOwn(shares, m.name) &&
        Math.abs(m.percent - shares[m.name] * 100) < 0.051,
    );
  const ranked = comparable ? scores : [];
  const index = ranked.findIndex(([name]) => name === requested);
  const picked = index >= 0 ? requested : "";
  const display: Model | undefined = summary.multiple_reports
    ? undefined
    : picked
      ? (models.find((m) => m.name === picked) ?? {
          name: picked,
          percent: Math.round(shares[picked] * 1000) / 10,
          gray: false,
        })
      : models[0];
  const position = display
    ? ranked.findIndex(([, score]) => score === shares[display.name]) + 1
    : 0;
  const caption =
    source === "inferred" ? changedCaption(row, behavior) : undefined;
  // Only the short, rounded list actually displayed in chat was collected.
  // It has no complete distribution, positions, or per-feature explanation.
  if (caption && !picked && !finalScores) {
    return {
      ...summary,
      identity,
      catalog,
      models: caption,
      weak: row.caption_weak === true,
      tentative: row.caption_tentative === true,
      ranked: [],
      display: caption[0],
      picked: "",
      position: 0,
      caption,
      sent: true,
    };
  }
  return {
    ...summary,
    identity,
    catalog,
    ranked,
    display,
    picked,
    position,
    caption,
    sent: false,
  };
}

export function ReportedNames({ models }: { models: Model[] }) {
  const { t } = useI18n();
  return (
    <span className="reported-names">
      {models.map((model, index) => (
        <span key={model.name}>
          {index > 0 && <br />}
          {model.name}
          {model.gray && <span className="match-gray">{t("【灰测】")}</span>}
        </span>
      ))}
    </span>
  );
}

export function monitorHash(id: string, model = "", finalScores = false) {
  if (!id) return "#codex-monitor";
  return (
    "#codex-monitor?reply=" +
    id +
    (model
      ? "&model=" + encodeURIComponent(model)
      : finalScores
        ? "&score=final"
        : "")
  );
}

function detailHash(id: string, model: string, finalScores: boolean) {
  return (
    "#reply/" +
    id +
    (model
      ? "?model=" + encodeURIComponent(model)
      : "?view=detail" + (finalScores ? "&score=final" : ""))
  );
}

export function MatchPanel({
  row,
  home = false,
  view = modelView(row),
  onPick,
  selected = false,
  pending = false,
  failed = false,
}: {
  row: Row;
  home?: boolean;
  view?: ReturnType<typeof modelView>;
  onPick?: (name: string) => void;
  selected?: boolean;
  pending?: boolean;
  failed?: boolean;
}) {
  const { t, locale, date } = useI18n();
  const { source, models, ranked, display, picked, position } = view;
  const multiple = view.multiple_reports;
  const inferred = source === "inferred";
  const scope = catalogScope(row, view);
  const lead = models[0];
  const nearby = models.slice(1);
  const kind = picked
    ? t("所选模型")
    : {
        reported: multiple
          ? t("本轮服务端报告了多个型号")
          : t("服务端报告的模型"),
        inferred: scope?.primary
          ? t("文字识别")
          : view.sent
            ? t("发送时预览")
            : view.caption
              ? t("终稿指纹")
              : t("指纹推测"),
        configured: t("Codex 配置的模型"),
        requested: t("本轮请求的模型"),
        reference: t("参考模型"),
        unknown: t("证据不足"),
      }[source];
  const canCompare = home && ranked.length > 1;
  const counts: Record<string, number> =
    row.reference_match?.samples_by_config ?? {};
  const samples = Object.values(counts).reduce((a, b) => a + b, 0);
  const training = view.catalog ? 0 : row.reference_match?.training_count;
  const percent = (n: number) =>
    n.toLocaleString(locale, { maximumFractionDigits: 1 }) + "%";
  const grayLabel = (model?: Model) =>
    model?.gray ? <span className="match-gray">{t("【灰测】")}</span> : null;
  const message = failed
    ? t("指纹比对暂不可用，稍后可刷新重试。")
    : pending
      ? t("正在比对指纹…")
      : multiple
        ? t("无法确定哪个型号生成了最终回复。")
        : source === "reference"
          ? t("目前仅有一种参考配置，无法比较。")
          : source === "unknown"
            ? t("没有足够的模型信息。")
            : source === "configured" || source === "requested"
              ? t("暂无指纹评分")
              : null;
  const [hover, setHover] = useState("");
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    setHover("");
    if (list.current) list.current.scrollTop = 0;
  }, [row.id]);
  useEffect(() => {
    // Reveal a restored deep selection without moving the whole page.
    const el = list.current;
    const item = el?.querySelector<HTMLElement>(
      'li[data-current-model="true"]',
    );
    if (!el || !item || ranked.length <= 6) return;
    if (item.offsetTop < el.scrollTop) el.scrollTop = item.offsetTop;
    else if (
      item.offsetTop + item.offsetHeight >
      el.scrollTop + el.clientHeight
    )
      el.scrollTop = item.offsetTop + item.offsetHeight - el.clientHeight;
  }, [row.id, picked, ranked.length]);
  useEffect(() => {
    if (!picked || !onPick) return;
    const cancel = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setHover("");
      onPick("");
    };
    window.addEventListener("keydown", cancel);
    return () => window.removeEventListener("keydown", cancel);
  }, [picked, onPick]);
  const choice = picked || hover;
  const preview = canCompare
    ? ranked.find(([name]) => name === choice)
    : undefined;
  const focus = preview ? { name: preview[0], score: preview[1] } : undefined;
  const finalScores = !!view.caption && !view.sent;
  const detailLink = detailHash(row.id, picked, finalScores);
  return (
    <section
      className="match-panel"
      aria-label={inferred && !picked && !scope ? t("推测模型") : kind}
      data-shares={canCompare}
    >
      <div className="match-main" key={row.id + source}>
        <ScoreSwitch id={row.id} view={view} />
        <div className="match-eyeline">
          <span className="match-kind">
            <Glyph name={inferred ? "fingerprint" : "monitor"} size={19} />
            {kind}
            {picked &&
              t("第 {rank} / {count} 名", {
                rank: position,
                count: ranked.length,
              })}
          </span>
          {home &&
            (selected ? (
              <span className="match-origin">
                {t("已选回复")}{" "}
                <time dateTime={row.observed_at}>{date(row.observed_at)}</time>
              </span>
            ) : (
              <span>{t("最新回复")}</span>
            ))}
          {!home && inferred && training > 0 && (
            <span>
              {t("参考库共 {count} 条", {
                count: training.toLocaleString(locale),
              })}
            </span>
          )}
        </div>
        <h2 className="match-main-title" aria-live="polite" aria-atomic="true">
          {scope?.primary ? t(scope.title) : multiple ? (
            <ReportedNames models={models} />
          ) : (
            <span>
              {display?.name || "—"}
              {grayLabel(display)}
            </span>
          )}
          {!scope?.primary && display?.percent != null && (
            <strong key={display.percent} data-label={scope ? t("库内相似度") : t("相对匹配度")}>
              {display.percent.toLocaleString(locale, {
                maximumFractionDigits: 1,
              })}
              <em>%</em>
            </strong>
          )}
        </h2>
        {view.sent && <CaptionNearby models={models} />}
        {scope && <ScopeNote scope={scope} similar={view.catalog ? display : undefined} />}
        {!scope && inferred && view.weak && !picked && (
          <p className="match-message">{t(uncertaintyText(view))}</p>
        )}
        {message && (
          <p className="match-message" role="status">
            {message}
          </p>
        )}
        {home &&
          !multiple &&
          !canCompare &&
          !view.sent &&
          nearby.length > 0 && (
            <div className="match-others">
              {nearby.map((m) => (
                <span key={m.name}>
                  {m.name}
                  {grayLabel(m)} {m.percent != null && percent(m.percent)}
                </span>
              ))}
            </div>
          )}
        {home && (
          <a
            className="go-reply"
            href={detailLink}
            onClick={(event) => {
              if (
                event.button !== 0 ||
                event.metaKey ||
                event.ctrlKey ||
                event.shiftKey ||
                event.altKey
              )
                return;
              event.preventDefault();
              // Pin even a live overview before entering details. Browser Back
              // must still land on this reply if another one arrives meanwhile.
              const parent = monitorHash(row.id, picked, finalScores);
              if (!selected) history.replaceState(history.state, "", parent);
              history.pushState({ amoParent: parent }, "", detailLink);
              window.dispatchEvent(new HashChangeEvent("hashchange"));
            }}
          >
            {t("查看本条详情")} <Glyph name="arrow" size={18} />
          </a>
        )}
      </div>
      <OrbitArt
        signature={home ? row.id : row.id + picked}
        share={inferred && display?.percent != null ? display.percent / 100 : 0}
        focus={focus}
      />
      {home &&
        (canCompare ? (
          <div className="match-breakdown">
            <div className="match-cap">
              <h3>{t("候选模型分布")}</h3>
              <small>
                {view.catalog
                  ? t("{count} 款参与排名", { count: ranked.length })
                  : training > 0
                    ? t("参考库共 {count} 条", {
                        count: training.toLocaleString(locale),
                      })
                    : samples > 0
                      ? t("共 {count} 条参考回复", {
                          count: samples.toLocaleString(locale),
                        })
                      : t("相对匹配度")}
              </small>
            </div>
            <ol
              ref={list}
              className="match-list"
              data-scroll={ranked.length > 6}
              aria-label={t("选择模型，同步查看匹配度和详情")}
            >
              {ranked.map(([name, score], i) => {
                const candidate = models.find((m) => m.name === name);
                const rank =
                  lead?.name === name ? "lead" : candidate ? "near" : "other";
                return (
                  <li
                    key={name}
                    data-rank={rank}
                    data-focused={choice === name}
                    data-current-model={display?.name === name}
                  >
                    <button
                      type="button"
                      onPointerEnter={() => setHover(name)}
                      onPointerLeave={() => setHover("")}
                      onFocus={() => setHover(name)}
                      onBlur={() => setHover("")}
                      aria-pressed={picked === name}
                      onClick={() => {
                        onPick?.(picked === name ? "" : name);
                        setHover("");
                      }}
                    >
                      <span className="match-candidate">
                        <span>
                          {name}
                          {grayLabel(candidate)}
                        </span>
                        {row.probe_check?.changed && row.probe_check.model === name
                          ? <small>{locale === "en" ? "Combined" : "综合参考"}</small>
                          : rank === "near" && <small>{t("接近")}</small>}
                      </span>
                      <b>{percent(100 * score)}</b>
                      <span className="match-track" aria-hidden="true">
                        <span
                          style={{
                            transform: "scaleX(" + score + ")",
                            animationDelay: Math.min(i, 5) * 0.06 + "s",
                          }}
                        />
                      </span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </div>
        ) : (
          <div className="match-breakdown">
            <div className="match-cap">
              <h3>{t("模型信息")}</h3>
            </div>
            <IdentityCheck
              row={row}
              summary={view.identity}
              sentLead={view.sent ? display : undefined}
              compact
              pending={pending}
            />
          </div>
        ))}
      {canCompare && (
        <IdentityCheck row={row} summary={view.identity} pending={pending} />
      )}
    </section>
  );
}
