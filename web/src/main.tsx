import {
  LanguageProvider,
  LanguagePicker,
  useI18n,
  errorMessage,
} from "./i18n";
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { CodexStudy } from "./codex-study";
import { CodexMonitor, type MonitorReport } from "./codex-monitor";
import { DashboardBar, MonitorHome } from "./monitor-home";
import { GrayLab, labMode } from "./gray-lab";
import { Preferences, QuickSetup } from "./preferences";
import { usePanelConnection } from "./connection";
import { InferenceReview } from "./inference";
import { catalogScope, Glyph, modelView, monitorHash, recordSummary, type ModelSummary } from "./reply-match";
import { IdentityCheck } from "./identity-check";
import { MatchReport } from "./match-report";
import { ModelInventory } from "./model-inventory";
import { useLinkedReply, type RecordLoader } from "./reply-record";
import { OrbitArt, OrbitBrand } from "./orbit";
import { ThemeProvider } from "./theme";
import "./style.css";
import "./monitor-home.css";
import "./workbench.css";
import "./match-report.css";
import "./theme.css";
import "./gray-lab.css";
import "./dubias-lab.css";
import "./station.css";
import "./model-inventory.css";
import "./preferences.css";

// Native activation covers mouse, touch, Enter and Space. A brief ink pulse
// acknowledges the press, independent of the operation's eventual outcome.
document.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const control = target.closest(
    'button:enabled, a[href], summary, [role="button"], input:is([type="checkbox"],[type="radio"]):enabled',
  );
  if (!control || control.closest('[inert],[aria-disabled="true"],:disabled')) return;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  control.animate?.([
    { boxShadow: "inset 0 0 0 2px color-mix(in srgb, var(--accent) 55%, currentColor 45%)" },
    { boxShadow: "inset 0 0 0 2px transparent" },
  ], { duration: reduced ? 120 : 340, easing: "ease-out" });
}, true);

// The local monitor, pairing and per-reply views don't use ECharts.
const Trends = React.lazy(() => import("./plots").then(m => ({ default: m.Trends })));
const Capability = React.lazy(() => import("./plots").then(m => ({ default: m.Capability })));
const Evaluation = React.lazy(() => import("./evaluation").then(m => ({ default: m.Evaluation })));

type Dict = Record<string, any>;
export type Row = Dict & {
  id: string;
  client: string;
  source: string;
  observed_at: string;
  metadata: Dict;
  timing: Dict;
  features: Dict;
  inference: Dict;
  catalog_shares?: Record<string, number> | null;
  catalog_scope?: ModelSummary["catalog_scope"];
  caption_models?: ModelSummary["models"];
  caption_weak?: boolean;
  caption_tentative?: boolean;
  probe_check?: {
    kind: "traceone" | "digital" | "both" | "conflict";
    model?: string;
    at: string;
    automatic: boolean;
    rank?: number;
    changed?: boolean;
  };
};
type State = {
  records: Row[];
  changes: Dict[];
  diagnostics: Dict[];
  settings: Dict;
  total: number;
  version: string;
  baselines: Dict[];
};
const reportedNames = (r: Row) =>
  r.reported_models?.join(" · ") || r.reported_model || r.response_header_model;
const requestNames = (r: Row) =>
  r.requested_models?.join(" · ") || r.metadata.requested_model_slug;
const matchesModel = (r: Row, search: string) =>
  [reportedNames(r), r.response_header_model, r.response_model, requestNames(r),
    r.metadata.requested_model_slug, r.metadata.selected_model, r.metadata.configured_model]
    .some(name => name?.toLowerCase().includes(search.toLowerCase()));
const duration = (v: number) =>
  v == null ? "—" : (v / 1000).toFixed(2) + " s";
const icons = [
  "M3 12h4l3-7 4 14 3-7h4",
  "M4 5h16M4 12h16M4 19h16",
  "M4 18V9m5 12V4m6 16V7m5 10v-6",
  "M12 3l9 6-9 6-9-6zM5 13v5l7 3 7-3v-5",
  "M3 19h18M4 15l5-6 4 3 7-8",
  "M12 3l10 17H2zM12 9v4m0 3v.3",
  "M4 6h7m4 0h5M4 12h3m4 0h9M4 18h10m4 0h2M11 4v4M7 10v4m7 2v4",
];
function Icon({ index }: { index: number }) {
  return (
    <svg
      width="19"
      height="19"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={icons[index]} />
    </svg>
  );
}
function Routing({
  value: q,
  compact = false,
}: {
  value?: Dict;
  compact?: boolean;
}) {
  const { t } = useI18n();
  const status =
    q?.status === "suspected"
      ? t("疑似变化，待核查")
      : q?.status === "monitoring"
        ? t("监控中")
        : q?.status === "recovered"
          ? t("已回到参考范围")
          : t("证据不足");
  if (compact) return <span>{status}</span>;
  return (
    <>
      <h3>
        {t("持续路由变化")} · {status}
      </h3>
      {q && (
        <dl>
          <dt>{t("候选方向")}</dt>
          <dd>{q.candidate ?? "—"}</dd>
          <dt>{t("参照 / 近期支持")}</dt>
          <dd>
            {q.reference_n ?? "—"} / {q.support_n ?? "—"}
          </dd>
          <dt>{t("序贯证据 / 告警阈值")}</dt>
          <dd>
            {q.e_value?.toPrecision(4) ?? "—"} /{" "}
            {q.threshold?.toPrecision(4) ?? "—"}
          </dd>
        </dl>
      )}
      {q?.reason && <small>{q.reason}</small>}
    </>
  );
}

function WebAudit() {
  const { t } = useI18n();
  const [result, set] = useState<Dict>();
  return (
    <section>
      <h2>{t("网页采集核查")}</h2>
      <button
        disabled={result?.pending}
        aria-busy={result?.pending}
        onClick={() => {
          set({ pending: true });
          api("web-audit")
            .then(set)
            .catch(() => set({ error: true }));
        }}
      >
        {t(result?.pending ? "正在核查…" : "核查最近24小时")}
      </button>
      {result?.error && <p role="alert">{t("核查失败")}</p>}
      {result?.messages === 0 && <p>{t("没有在线样本，网页链路待验证。")}</p>}
      {result?.messages > 0 && result && (
        <>
          <dl>
            {[
              [t("在线消息"), result.messages],
              [t("流与页面关联"), result.dom_sse_join],
              [t("流中有模型报告"), result.sse_reported],
              [
                t("完整关联且计时有序"),
                result.live_final_sse_with_report_and_ordered_timing,
              ],
              [t("存有原文"), result.privacy.rows_with_raw],
            ].map(([k, v]) => (
              <React.Fragment key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </React.Fragment>
            ))}
          </dl>
          <details>
            <summary>{t("脱敏字段与缺口")}</summary>
            <pre>{JSON.stringify(result, null, 2)}</pre>
          </details>
        </>
      )}
    </section>
  );
}

function Catalog({ revision }: { revision: string }) {
  const { t, label } = useI18n();
  const [value, set] = useState<Dict>();
  useEffect(() => {
    let current = true;
    api("catalog")
      .then((v) => {
        if (current) set(v);
      })
      .catch(() => {
        if (current) set({ error: true });
      });
    return () => {
      current = false;
    };
  }, [revision]);
  const source: Record<string, string> = {
    reported: t("服务端报告"),
    configured: t("仅客户端配置"),
    dom: t("仅页面标识"),
    selected: t("仅用户选择"),
    unlabelled: t("无标签"),
  };
  return (
    <section>
      <h2>{t("全库指纹覆盖")}</h2>
      {value?.error && <p role="alert">{t("读取指纹库失败")}</p>}
      {value?.observations?.length === 0 && <p>{t("未收到完整样本")}</p>}
      {!!value?.observations?.length && (
        <div style={{ overflowX: "auto" }}>
          <table>
            <thead>
              <tr>
                <th>{t("来源与设置")}</th>
                <th>{t("标签依据")}</th>
                <th>{t("回复 / 对话")}</th>
                <th>{t("候选 / 隔离")}</th>
              </tr>
            </thead>
            <tbody>
              {value.observations.map((r: Dict, i: number) => (
                <tr key={i}>
                  <td>
                    {label(r.client)} · {label(r.source)}
                    <br />
                    {[r.label ?? "—", r.version, r.effort, r.extractor]
                      .filter(Boolean)
                      .join(" · ")}
                  </td>
                  <td>{source[r.provenance]}</td>
                  <td>
                    {r.n} / {r.conversations}
                  </td>
                  <td>
                    {r.eligible} / {r.quarantined}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {value?.public?.map((v: Dict) => (
        <details key={v.version}>
          <summary>
            {t("独立公开参考库")} ·{" "}
            {v.sources.reduce((a: number, b: Dict) => a + b.n, 0)} · {v.version}
            {v.descriptive_only && <> · {t("仅供描述性研究")}</>}
          </summary>
          {v.sources.map((s: Dict) => (
            <p key={s.label}>
              {s.label} · {s.n}
              {!v.descriptive_only && s.held_out && <> · {t("整类留出")}</>}
            </p>
          ))}
        </details>
      ))}
    </section>
  );
}

// Consume the launch fragment before mounting any route. Never keep an invite
// in history, persistent storage, a deep link or an HTTP request URL.
function takeInvite() {
  if (!location.hash.startsWith("#connect=")) return "";
  const match = /^#connect=(panel-[0-9a-f]{40})(&review=hooks)?$/.exec(location.hash);
  const landing = match?.[2] ? "#analysis-settings?section=system&review=hooks" : "";
  history.replaceState(null, "", location.pathname + landing);
  return match?.[1] ?? "";
}
let invite = takeInvite();
let token = localStorage.getItem("amo") || "";
async function request(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
) {
  // A timeout does not cancel work already accepted by the local service.
  // Never resubmit on the user's behalf. Allow extra time for Windows setup.
  const wait = path.startsWith("setup/") && method !== "GET" ? 180_000
    : method !== "GET" || path.startsWith("export/") ? 120_000 : 35_000;
  const timeout = AbortSignal.timeout(wait);
  const response = await fetch("/api/" + path, {
    signal: signal && AbortSignal.any ? AbortSignal.any([signal, timeout]) : signal ?? timeout,
    method,
    redirect: "error",
    headers: {
      Authorization: "Bearer " + token,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  }).catch((error) => {
    if (error?.name === "AbortError") throw error;
    throw new Error(method === "GET"
      ? "未能读取星鉴状态，请检查后台连接。"
      : "暂时无法确认结果，请先刷新状态，避免重复提交。");
  });
  if (!response.ok) {
    if (response.status === 401 && path !== "pair") {
      if (localStorage.getItem("amo") === token) localStorage.removeItem("amo");
      location.reload();
    }
    throw Object.assign(new Error(
      (await response.json().catch(() => ({}))).detail ||
        "操作失败 · " + response.status,
    ), { status: response.status });
  }
  return response;
}
async function api(path: string, method = "GET", body?: unknown) {
  return (await request(path, method, body)).json();
}
async function pairPanel(code: string) {
  const response = await request("pair", "POST", { code }, AbortSignal.timeout(12000));
  const data = await response.json();
  if (!data.token || typeof data.token !== "string") throw new Error();
  localStorage.setItem("amo", data.token);
  token = data.token;
}

function Login({ failed }: { failed: boolean }) {
  const { t, message } = useI18n();
  const [error, setError] = useState("");
  const [pairing, setPairing] = useState(false);
  useEffect(() => {
    // Start.cmd may have paired the same browser in a separate tab.
    const resume = (e: StorageEvent) => {
      if (e.storageArea === localStorage && e.key === "amo" && e.newValue) location.reload();
    };
    window.addEventListener("storage", resume);
    if (localStorage.getItem("amo")) location.reload();
    return () => window.removeEventListener("storage", resume);
  }, []);
  return (
    <main className="login pair-stage">
      <div className="pair-bar"><OrbitBrand/><LanguagePicker /></div>
      <div className="pair-body">
        <OrbitArt />
        <section>
        <h1>{t("连接本地观测台")}</h1>
        <p>
          {t(failed ? "自动连接未完成。请重新打开 Start.cmd，或在下方手动连接。" : "双击星鉴目录里的 Start.cmd，默认浏览器会自动连接。")}
        </p>
        <p>
          {t("手动连接时，双击 Pair.cmd 或运行 amo pair，输入五分钟内有效的配对码。")}
        </p>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (pairing) return;
            const code = String(new FormData(e.currentTarget).get("code") || "").trim();
            setPairing(true);
            setError("");
            try {
              await pairPanel(code);
              location.reload();
            } catch {
              setError("连接未完成。请确认星鉴正在运行，用 Pair.cmd 获取新配对码。");
              setPairing(false);
            }
          }}
        >
          <label>
            {t("配对码")}
            <input
              name="code"
              disabled={pairing}
              autoFocus
              required
              autoComplete="off"
              type="password"
            />
          </label>
          <button className="primary" disabled={pairing} aria-busy={pairing}>
            {t(pairing ? "正在连接本机星鉴…" : "连接观测台")}
          </button>
        </form>
        <p role="alert">{message(error)}</p>
      </section>
      </div>
    </main>
  );
}
function Badge({ value }: { value: string }) {
  const { label } = useI18n();
  return <span className={"badge " + value}>{label(value)}</span>;
}
function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>;
}
function Stats({ items }: { items: [string, React.ReactNode][] }) {
  return (
    <div className="stats">
      {items.map(([k, v]) => (
        <div key={k}>
          <small>{k}</small>
          <strong title={typeof v === "string" ? v : undefined}>{v}</strong>
        </div>
      ))}
    </div>
  );
}
function Probabilities({ r }: { r: Row }) {
  const { t, label } = useI18n();
  const pairs = Object.entries(r.inference.probabilities || {}) as [
    string,
    number,
  ][];
  return (
    <>
      <h3>
        {r.client === "codex" ? t("本地分类器") : t("独立行为归因")} <Badge value={r.inference.status} />
      </h3>
      {pairs.length ? (
        <>
          <p>
            {t("已登记类别内的条件概率")} ·{" "}
            {label(r.inference.calibration_scope)}
          </p>
          {pairs.map(([k, v]) => (
            <div key={k} className="prob">
              <span>{k}</span>
              <progress max={1} value={v} />
              <b>{(100 * v).toFixed(1)}%</b>
            </div>
          ))}
        </>
      ) : (
        <p>
          {t("当前没有适用的已校准结果。")}
          {r.inference.reason ? label(r.inference.reason) : ""}
        </p>
      )}
    </>
  );
}
type ReferenceMatch = {
  pool: "controlled_reference" | "public_reference" | "local_history";
  source_label?: string;
  version?: string;
  match_scope?: "same_task" | "same_language";
  method?: string;
  decision_kind?: "canberra_similarity" | "centroid_discriminant" | "logit" | "svm_margin" | "ensemble_logit";
  decision_value?: number;
  decision_gap?: number;
  candidate_shares?: Record<string, number>;
  runner_up_labels?: string[];
  labels: string[];
  score: number;
  samples_by_config: Record<string, number>;
  training_count?: number;
};

function ReplyReference({ match, onlyModel }: { match: ReferenceMatch | null; onlyModel?: string }) {
  const { t, locale } = useI18n();
  if (!match) return <>
    <h3>{t("回复结构对照")}</h3>
    <p>{t("这条回复暂无可用的结构对照。")}</p>
  </>;
  const source = {
    controlled_reference: t("Codex 受控采样"),
    public_reference: t("公开模型回复集"),
    local_history: t("本机历史回复"),
  }[match.pool];
  // Decision scores and the margin describe the winning prediction only.
  const showDecision = !onlyModel || match.labels[0] === onlyModel;
  const title = onlyModel ? t("本条匹配依据") : match.method ? t("回复风格排名") : t("回复结构对照");
  const sampleLabel = match.method === "style_ensemble" ? t("同语种结构样本") : t("参与比较的回复数");
  const points = (value: number) => value.toLocaleString(locale, { maximumSignificantDigits: 3 });
  const rankLabel = {
    default: t("排名分"),
    canberra_similarity: t("十维结构相似度"),
    centroid_discriminant: t("收缩质心判别分"),
    logit: t("逻辑回归原始分"),
    ensemble_logit: t("综合判别分"),
    svm_margin: t("线性 SVM 决策分"),
  }[match.decision_kind ?? "default"];
  return <section className="reply-reference" aria-label={title}>
    <h3>{title}</h3>
    {showDecision && (match.method ? <>
      {!onlyModel && <p>{match.labels.length > 1 ? t("风格推测并列首选") : t("风格推测首选")}
        {" · "}<strong>{match.labels.join("、")}</strong>
        {match.labels.length === 1 && !!match.runner_up_labels?.length &&
          <> · {t("次名")} {match.runner_up_labels.join("、")}</>}
      </p>}
      <p>{match.decision_value != null && <>{rankLabel} {points(match.decision_value)}{match.decision_kind === "canberra_similarity" ? "/1" : ""}</>}
        {match.decision_gap != null && <> · {t("前两名分差")} {points(match.decision_gap)}</>}
      </p>
      {match.decision_kind !== "canberra_similarity" &&
        <p>{t("首选候选与参考样本的十维结构相似度")} {points(match.score)}/1</p>}
    </> : <p>
      {!onlyModel && <>{match.labels.length > 1 ? t("并列最接近") : t("最接近")}
        {" · "}<strong>{match.labels.join("、")}</strong>{" · "}</>}
      {t("结构相似度 {score}/100", { score: (100 * match.score).toFixed(1) })}
    </p>)}
    <p>{t("参考来源")} · {source}
      {match.source_label && match.source_label !== source && <> · {match.source_label}</>}
      {match.version && <> · {match.version}</>}
      {match.match_scope === "same_language" && <> · {t("同语种，跨题型")}</>}
    </p>
    {onlyModel ? (
      <p>{sampleLabel} · {match.samples_by_config[onlyModel]?.toLocaleString(locale) ?? "—"}</p>
    ) : <table>
      <thead><tr>
        <th scope="col">{match.pool === "public_reference" ? t("样本标注的模型") : t("样本请求的模型")}</th>
        <th scope="col">{sampleLabel}</th>
      </tr></thead>
      <tbody>{Object.entries(match.samples_by_config).map(([name, count]) =>
        <tr key={name}><td>{name}</td><td>{count}</td></tr>
      )}</tbody>
    </table>}
  </section>;
}

// Receipts arrive with /state. Use the same independent scoring as the
// reply page for visible rows only, without downloading the raw feature set.
const scoreKey = (r: Row) => [r.id, r.phase, r.updated_at, r.review].join(":");

function useTimelineScores(rows: Row[]) {
  const body = React.useRef<HTMLTableSectionElement>(null);
  const [scores, setScores] = useState<Record<string, ModelSummary | null>>({});
  const revision = rows.map(scoreKey).join("|");
  useEffect(() => {
    if (!body.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    let work = Promise.resolve();
    const observer = new IntersectionObserver(entries => {
      const visible = entries.filter(entry => entry.isIntersecting).map(entry => {
        observer.unobserve(entry.target);
        return (entry.target as HTMLElement).dataset.scoreKey!;
      });
      work = work.then(async () => {
        while (visible.length && !signal.aborted) {
          const keys = visible.splice(0, 16);
          const ids = keys.map(key => key.split(":")[0]);
          let batch: Record<string, ModelSummary> = {};
          try {
            const response = await request("timeline/behavior", "POST", { ids }, signal);
            batch = await response.json();
          } catch {
            // Keep receipt and request fields visible even if scoring fails.
          }
          if (signal.aborted) return;
          const added = Object.fromEntries(keys.map((key, i) => [key, batch[ids[i]] ?? null]));
          setScores(current => ({ ...current, ...added }));
        }
      });
    }, { rootMargin: "120px 0px" });
    body.current.querySelectorAll("[data-score-key]").forEach(node => observer.observe(node));
    return () => {
      observer.disconnect();
      controller.abort();
    };
  }, [revision]);
  return { body, scores };
}

function TimelineRow({ row: r, score, open }: {
  row: Row;
  score?: ModelSummary | null;
  open: (id: string) => void;
}) {
  const { t, label, date } = useI18n();
  const requested = requestNames(r);
  const target = requested || r.metadata.selected_model || r.metadata.configured_model;
  const report = reportedNames(r);
  const response = r.response_model;
  const conflict = r.routing_conflict || (response && report && response !== report);
  const multiple = (r.reported_models?.length ?? 0) > 1;
  const compare = r.client === "codex" && r.phase === "final";
  const scope = score && catalogScope(score);
  const lead = score?.source === "inferred" ? score.models[0] : undefined;
  const related = score?.models.slice(1) ?? [];
  const absent = !compare ? r.inference.label || label(r.inference.status || "insufficient")
    : score === undefined ? t("正在比对指纹…")
    : score === null ? t("读取指纹失败")
    : score.source === "reference" ? t("仅一款参考模型") : t("证据不足");
  return (
    <tr onClick={() => open(r.id)} data-score-key={compare && score === undefined ? scoreKey(r) : undefined}>
      <td>
        <button className="link">{date(r.observed_at)}</button>
        <small>{label(r.client)} · {label(r.source)}</small>
      </td>
      <td>
        {target || t("未记录")}
        {target && <small>{requested ? t("本轮请求") :
          r.metadata.selected_model ? t("用户选择") : t("客户端配置")}</small>}
      </td>
      <td>
        {report || response || <span className="tl-missing">{r.phase === "partial" ? t("生成中") : t("未捕获")}</span>}
        {multiple || conflict ? <small className="tl-conflict">
          {multiple ? t("多个报告，无法确定") : t("响应标识存在冲突")}
        </small> : report ? <small>{t("报告标识")}</small> : response ? <small>{t("响应体")}</small> : null}
      </td>
      <td>
        {scope ? <span title={t(scope.note)}>{t(scope.title)}</span> : lead ? <>
          {lead.name}{lead.gray && t("【灰测】")}
          {lead.percent != null && <b>{lead.percent}%</b>}
          {related.length > 0 && <small title={related.map(m =>
            m.name + (m.percent == null ? "" : " " + m.percent + "%")).join(" · ")}>
            {t("另有 {count} 个相近候选", { count: related.length })}
          </small>}
        </> : <span className="tl-missing">{absent}</span>}
      </td>
      <td>{r.timing.ttft_ms == null ? t("未记录") : duration(r.timing.ttft_ms)}</td>
      <td>{r.timing.total_ms == null ? t("未记录") : duration(r.timing.total_ms)}</td>
      <td><Badge value={r.phase} /></td>
    </tr>
  );
}

function Table({ rows, open }: { rows: Row[]; open: (id: string) => void }) {
  const { t } = useI18n();
  const { body, scores } = useTimelineScores(rows);
  return rows.length ? (
    <div className="scroll">
      <table className="reply-timeline">
        <thead>
          <tr>
            {[
              t("观测时间"),
              t("目标型号"),
              t("服务端报告"),
              t("独立指纹推测"),
              t("首内容"),
              t("总耗时"),
              t("状态"),
            ].map((x) => (
              <th key={x}>{x}</th>
            ))}
          </tr>
        </thead>
        <tbody ref={body}>
          {rows.map((r) => (
            <TimelineRow key={r.id} row={r} open={open} score={scores[scoreKey(r)]} />
          ))}
        </tbody>
      </table>
    </div>
  ) : (
    <Empty>{t("当前筛选范围内没有回复")}</Empty>
  );
}
function ReplyBreakdown({ standalone, children }: { standalone: boolean; children: React.ReactNode }) {
  const { t } = useI18n();
  if (!standalone) return <>{children}</>;
  return <details>
    <summary>{t("查看匹配依据和技术详情")}</summary>
    {children}
  </details>;
}

function Details({
  r,
  feedback,
  close,
  action,
  pending = "",
  standalone = false,
  candidate = "",
  finalScores = false,
}: {
  r: Row;
  feedback: React.ReactNode;
  close: () => void;
  action?: (path: string, method: string, body?: unknown) => Promise<void>;
  pending?: string;
  standalone?: boolean;
  candidate?: string;
  finalScores?: boolean;
}) {
  const { t, label, date } = useI18n();
  const [drawerFinal, setDrawerFinal] = useState(false);
  const summary = standalone || (r.client === "codex" && (r.catalog_shares || r.catalog_scope))
    ? modelView(r, candidate, standalone ? finalScores : drawerFinal) : null;
  const origin = <p>{date(r.observed_at)} · {label(r.client)} · {label(r.source)}</p>;
  return (
    <div className={standalone ? "reply-page" : "shade"} onClick={standalone ? undefined : close}>
      <aside
        className={standalone ? "reply-document" : "drawer"}
        role={standalone ? "main" : "dialog"}
        aria-label={t("回复证据")}
        onClick={(e) => e.stopPropagation()}
      >
        {standalone ? <div className="reply-tools">
            <button className="mh-text-link" onClick={close}><Glyph name="back" size={17}/>{t("监控首页")}</button>
            <h1>{t("回复分析")}</h1>
            <time dateTime={r.observed_at}>{date(r.observed_at)}</time>
            <LanguagePicker />
        </div> : <>
          <button className="close" onClick={close}>{t("关闭 ×")}</button>
          <h2>{t("回复证据")}</h2>
        </>}
        {feedback}
        {!standalone && origin}
        {summary ? <>
          <MatchReport row={r} view={summary} onSelectFinal={standalone ? undefined : setDrawerFinal} />
          {!summary.sent && (r.review_mode || r.reader_scored) && <InferenceReview
            key={[r.id, r.review_mode, r.reader_scored].join("-")} api={api}
            rid={r.id} mode={r.review_mode} reader={r.reader_scored} />}
        </> : r.client === "codex" ?
          <IdentityCheck row={r} summary={recordSummary(r)} compact /> : <Stats
          items={[
            [t("用户选择"), r.metadata.selected_model || t("未记录")],
            [t("服务端报告"), reportedNames(r) || t("未捕获")],
            [t("客户端配置"), r.metadata.configured_model || t("未记录")],
            [t("标识比较"), label(r.comparison)],
          ]}
        />}
        {standalone && <dl className="reply-facts">
          {[[t("客户端"),label(r.client)],
            [t("推理强度"), r.metadata.reasoning_effort],[t("回复字符数"),r.features.length_chars?.toLocaleString()],
            [t("工具调用次数"),r.tools.length]].map(([key,value])=>
            <div key={key}><dt>{key}</dt><dd>{value ?? t("未提供")}</dd></div>)}
        </dl>}
        {!summary?.sent && <ModelInventory key={r.id} load={loadInventory} reply={r} />}
        <ReplyBreakdown standalone={standalone}>
        {standalone && origin}
        {!summary?.sent && !r.catalog_shares && summary?.source === "inferred" && summary.display?.name && r.reference_match &&
          <ReplyReference match={r.reference_match} onlyModel={summary.display.name} />}
        {!standalone && <>
          {!r.catalog_shares && r.reference_match !== undefined && <ReplyReference match={r.reference_match} />}
          {!r.catalog_shares && <Probabilities r={r} />}
          <Routing value={r.drift?.routing} />
        </>}
        {r.thread_evidence?.length > 0 && (
          <details>
            <summary>{t("同一对话的连续证据")}</summary>
            {r.thread_evidence.map((p: Dict) => (
              <p key={p.time}>
                {new Date(p.time).toLocaleString()} ·{" "}
                {(100 * p.reported_probability).toFixed(1)}% ·{" "}
                {p.candidate ?? t("证据不足")}
              </p>
            ))}
          </details>
        )}
        <h3>
          {t("样本与审核")} <Badge value={r.review} />
        </h3>
        <p>
          {t("{chars} 字符 · 约 {tokens} token · {tools} 次工具调用", {
            chars: r.features.length_chars ?? "—",
            tokens: r.features.estimated_tokens ?? "—",
            tools: r.tools.length,
          })}
        </p>
        {action && r.phase === "final" && (
          <div className="actions">
            <button
              disabled={!!pending}
              aria-busy={pending.endsWith("decision=approved")}
              onClick={() =>
                action("records/" + r.id + "/review?decision=approved", "POST")
              }
            >
              {t(pending.endsWith("decision=approved") ? "正在处理…" : "审核纳入候选")}
            </button>
            <button
              disabled={!!pending}
              aria-busy={pending.endsWith("decision=quarantined")}
              onClick={() =>
                action(
                  "records/" + r.id + "/review?decision=quarantined",
                  "POST",
                )
              }
            >
              {t(pending.endsWith("decision=quarantined") ? "正在处理…" : "隔离")}
            </button>
            <button disabled={!!pending} aria-busy={pending.startsWith("baselines/")} onClick={() => action("baselines/" + r.profile, "POST")}>
              {t(pending.startsWith("baselines/") ? "正在处理…" : "冻结同层基线")}
            </button>
          </div>
        )}
        {[
          "metadata",
          "timing",
          "tools",
          "drift",
          "inference",
          "milestones",
          "features",
        ].map((k, i) => (
          <details key={k} open={!standalone && i === 0}>
            <summary>
              {
                [
                  t("可见元数据"),
                  t("时间观测"),
                  t("工具顺序"),
                  t("漂移证据"),
                  t("分类依据"),
                  t("流式前缀判断"),
                  t("行为特征"),
                ][i]
              }
            </summary>
            <pre>{JSON.stringify(r[k], null, 2)}</pre>
          </details>
        ))}
        <p>
          {t("画像编号")} {r.profile}
        </p>
        {action && <button
          className="danger"
          disabled={!!pending}
          aria-busy={pending === "records/" + r.id}
          onClick={() => {
            if (confirm(t("删除这条回复并移除相关画像基线？")))
              void action("records/" + r.id, "DELETE");
          }}
        >
          {t(pending === "records/" + r.id ? "正在处理…" : "删除记录")}
        </button>}
        </ReplyBreakdown>
      </aside>
    </div>
  );
}
const loadRecord: RecordLoader = async (id, signal, candidate) => {
  const explain = candidate === undefined ? "" : "?explain=" + encodeURIComponent(candidate);
  return (await request("records/" + encodeURIComponent(id) + explain, "GET", undefined, signal)).json();
};
const loadCodexStudy = () => api("codex-study");
const loadInventory = async (signal: AbortSignal) =>
  (await request("model-inventory", "GET", undefined, signal)).json();
const loadCodexRollouts = () => api("codex-rollouts");
const loadCodexMonitor = async (signal: AbortSignal): Promise<MonitorReport> =>
  (await request("codex-monitor", "GET", undefined, signal)).json();
function Diagnostics({
  data,
  reload,
  initialClient,
}: {
  data: State;
  reload: () => void;
  initialClient: string;
}) {
  const { t, label, dimensions, message } = useI18n();
  const [pending, lock] = useState("");
  const [q, setQ] = useState({
    dimension: "math",
    difficulty: 2,
    seed: 1,
    variant: 0,
    split: "train",
  });
  const [preview, setPreview] = useState<Dict>(),
    [answer, setAnswer] = useState(""),
    [target, setTarget] = useState(""),
    [reasoning, setReasoning] = useState(""),
    [client, setClient] = useState(initialClient),
    [result, setResult] = useState<
      string | { score: number | string; next?: number }
    >("");
  function edit(p: Dict) {
    setQ({ ...q, ...p });
    setPreview(undefined);
    setResult("");
    setAnswer("");
  }
  return (
    <>
      <section>
        <h2>{t("手动能力诊断")}</h2>
        <p>{t("提交题目可能消耗客户端额度。编程题需在命令行隔离评分。")}</p>
        <div className="actions" inert={!!pending}>
          <select
            aria-label={t("能力维度")}
            value={q.dimension}
            onChange={(e) => edit({ dimension: e.target.value })}
          >
            {Object.entries(dimensions).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
          <select
            aria-label={t("数据分区")}
            value={q.split}
            onChange={(e) => edit({ split: e.target.value })}
          >
            <option value="train">{t("训练")}</option>
            <option value="validation">{t("验证")}</option>
            <option value="acceptance">{t("验收")}</option>
          </select>
          {(["difficulty", "seed", "variant"] as const).map((k, i) => (
            <label key={k}>
              {[t("难度"), t("种子"), t("变体")][i]}{" "}
              <input
                type="number"
                min={i === 0 ? 1 : 0}
                max={i === 0 ? 5 : undefined}
                value={q[k]}
                onChange={(e) => edit({ [k]: Number(e.target.value) })}
              />
            </label>
          ))}
          <button
            disabled={!data.settings.active_enabled || !!pending}
            aria-busy={pending === "preview"}
            className="primary"
            onClick={async () => {
              lock("preview");
              setResult("");
              try {
                setPreview(await api("diagnostics/preview", "POST", q));
              } catch (e) {
                setResult(errorMessage(e));
              } finally {
                lock("");
              }
            }}
          >
            {t(pending === "preview" ? "正在生成…" : "生成题目")}
          </button>
        </div>
        {!data.settings.active_enabled && (
          <p>{t("主动诊断已关闭，可在「数据与设置」启用。")}</p>
        )}
        {preview && (
          <>
            <pre>{preview.item.prompt}</pre>
            <details>
              <summary>{t("请求预算")}</summary>
              <pre>{JSON.stringify(preview.budget, null, 2)}</pre>
            </details>
            <div className="actions" inert={!!pending}>
              <select
                aria-label={t("诊断客户端")}
                value={client}
                onChange={(e) => setClient(e.target.value)}
              >
                {["chatgpt", "codex", "local"].map((k) => (
                  <option key={k} value={k}>
                    {label(k)}
                  </option>
                ))}
              </select>
              <input
                placeholder={t("本次模型及设置标识")}
                value={target}
                onChange={(e) => setTarget(e.target.value)}
              />
              <label>
                {t("可见推理 token（选填）")}{" "}
                <input
                  type="number"
                  min={0}
                  value={reasoning}
                  onChange={(e) => setReasoning(e.target.value)}
                />
              </label>
            </div>
            <textarea
              disabled={!!pending}
              placeholder={t("粘贴本次回答")}
              value={answer}
              onChange={(e) => setAnswer(e.target.value)}
            />
            <button
              disabled={!answer || !target || !!pending}
              aria-busy={pending === "score"}
              onClick={async () => {
                lock("score");
                setResult("");
                try {
                  const res = await api("diagnostics/score", "POST", {
                    item: q,
                    reasoning_tokens:
                      reasoning === "" ? null : Number(reasoning),
                    answer,
                    target,
                    client,
                  });
                  setResult({
                    score: res.result.score ?? res.result.status,
                    next: q.split === "train" ? res.next_difficulty : undefined,
                  });
                  setAnswer("");
                  setReasoning("");
                  reload();
                } catch (e) {
                  setResult(errorMessage(e));
                } finally {
                  lock("");
                }
              }}
            >
              {t(pending === "score" ? "评分中…" : "本地评分")}
            </button>
          </>
        )}
        <p role="status">
          {typeof result === "string" ? (
            message(result)
          ) : (
            <>
              {t("评分")}{" "}
              {typeof result.score === "number"
                ? result.score
                : label(result.score)}
              {result.next != null &&
                ` · ${t("建议下一题难度")} ${result.next}`}
            </>
          )}
        </p>
      </section>
      <React.Suspense><Capability rows={data.diagnostics} /></React.Suspense>
      <section>
        <h2>{t("验证题监控")}</h2>
        {[
          ...new Map(
            data.diagnostics
              .filter((r) => r.profile)
              .reverse()
              .map((r) => [r.profile, r]),
          ).values(),
        ].map((r) => (
          <div key={r.profile}>
            <h3>
              {label(r.client)} · {r.target} · {dimensions[r.dimension]} ·{" "}
              {t("难度")} {r.difficulty}
            </h3>
            <p>
              {r.drift?.status === "alert"
                ? t("出现变化")
                : r.drift?.status === "normal"
                  ? t("监控中")
                  : t("证据不足")}
            </p>
            <button
              disabled={!!pending}
              aria-busy={pending === r.profile}
              onClick={async () => {
                if (!confirm(t("确认该组历史验证样本适合作为稳定基线？")))
                  return;
                lock(r.profile);
                setResult("");
                try {
                  const b = await api("baselines/" + r.profile, "POST");
                  setResult(
                    b.calibrated ? "已冻结并校准" : "已冻结，独立校准窗口不足",
                  );
                  reload();
                } catch (e) {
                  setResult(errorMessage(e));
                } finally {
                  lock("");
                }
              }}
            >
              {t(pending === r.profile ? "正在处理…" : "审核并冻结该组基线")}
            </button>
            {r.drift && <pre>{JSON.stringify(r.drift, null, 2)}</pre>}
          </div>
        ))}
      </section>
    </>
  );
}
// The primary navigation and the analysis controls share a single hash router.
const viewHashes = [
  "#analysis", "#analysis-timeline", "#analysis-fingerprint", "#analysis-diagnostics",
  "#analysis-performance", "#analysis-events", "#analysis-settings",
];

function App({ hash, query }: { hash: string; query: URLSearchParams }) {
  const { t, label, dimensions, message, date } = useI18n();
  const pages = [
    t("实时观测"),
    t("会话时间线"),
    t("指纹分析"),
    t("能力诊断"),
    t("性能与漂移"),
    t("事件中心"),
    t("数据与设置"),
  ];
  const page = hash === "#analysis-monitor" ? 0 : viewHashes.indexOf(hash);
  const lab = labMode(hash);
  const [data, setData] = useState<State>(),
    [notice, setNotice] = useState(""),
    [detail, setDetail] = useState<Row>();
  const [pending, lock] = useState("");
  const latestDetail = React.useRef(0);
  const [opening, setOpening] = useState(false);
  function closeDetail() {
    latestDetail.current++;
    setOpening(false);
    setDetail(undefined);
  }
  // Timeline filters belong to that tab. They must never hide records in analysis.
  const [timeline, setTimeline] = useState({ client: "codex", source: "", model: "", offset: 0 });
  const [analysis, setAnalysis] = useState({ client: "", source: "", model: "", offset: 0 });
  const filters = page === 1 ? timeline : analysis;
  const setFilters = page === 1 ? setTimeline : setAnalysis;
  const { client, source, model } = filters;
  const offset = page < 0 ? 0 : filters.offset;
  const setOffset = (offset: number) => setFilters({ ...filters, offset });
  React.useLayoutEffect(() => {
    closeDetail();
    setNotice("");
    window.scrollTo(0, 0);
  }, [hash]);
  const latestRead = React.useRef(0);
  const readState = async () => {
    const id = ++latestRead.current;
    const response = await request("state?offset=" + offset, "GET", undefined, AbortSignal.timeout(12000));
    const state = await response.json();
    if (latestRead.current === id) setData(state);
  };
  const reload = () => readState().catch((e) => setNotice(errorMessage(e)));
  const { connected, polling, notice: connectionNotice } = usePanelConnection(token, offset, readState);
  const configured = (settings: State["settings"]) => {
    latestRead.current++;
    setData(current => current && ({ ...current, settings }));
  };
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeDetail();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  const open = async (id: string) => {
    const current = ++latestDetail.current;
    setOpening(true);
    try {
      const next = await api("records/" + id + "?explain=");
      if (current === latestDetail.current) setDetail(next);
    } catch (e) {
      if (current === latestDetail.current) setNotice(errorMessage(e));
    } finally {
      if (current === latestDetail.current) setOpening(false);
    }
  };
  async function action(path: string, method: string, body?: unknown) {
    if (pending) return;
    const current = latestDetail.current;
    lock(path);
    setNotice("");
    try {
      const result = await api(path, method, body);
      setNotice(
        result.calibrated === false ? "基线已冻结，校准证据不足。" : "已保存",
      );
      if (detail && latestDetail.current === current) {
        if (method === "DELETE") closeDetail();
        else await open(detail.id);
      }
      await reload();
    } catch (e) {
      setNotice(errorMessage(e));
    } finally {
      lock("");
    }
  }
  if (!data)
    return (
      <main className="login">{connectionNotice || message(notice) || t("正在连接本地服务…")}</main>
    );
  const rows = data.records.filter(
    (r) =>
      (!client || r.client === client) &&
      (!source || r.source === source) &&
      (!model || matchesModel(r, model)),
  );
  const latest = rows[0],
    ids = new Set(rows.map((r) => r.id)),
    events = data.changes.filter((c) => ids.has(c.reply_id));
  async function download(kind: string) {
    const res = await request(
      "export/" + kind + "?" + new URLSearchParams({ client, source, model }),
    );
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = "amo." + kind;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  const feedback = opening ? (
    <div role="status" className="notice opening-record">{t("正在读取…")}</div>
  ) : notice ? (
    <div role="status" className="notice">
      {message(notice)}
      <button onClick={() => setNotice("")}>{t("关闭")}</button>
    </div>
  ) : null;
  const modelNames = [
    ...new Set(rows.flatMap(r => [
      ...(r.reported_models ?? []), r.reported_model, r.response_model, r.response_header_model,
    ]).filter(Boolean)),
  ];
  return (
    <>
      <DashboardBar
        active={lab ? "lab" : page < 0 ? "overview" : page === 1 ? "timeline" : page === 6 ? "settings" : "analysis"}
        inert={!!detail}
      />
      {connectionNotice}
      {lab ? <GrayLab api={api} mode={lab} /> : page < 0 ? (<>
        {!query.has("reply") && <QuickSetup home api={api} settings={data.settings}
          connected={connected} onConfigured={configured} />}
        <MonitorHome
          key={String(data.settings.monitor_enabled)}
          query={query}
          load={loadCodexMonitor}
          loadRecord={loadRecord}
          records={data.records}
          total={data.total}
          connected={connected}
          refreshRecords={readState}
          remindersEnabled={data.settings.reminders_enabled !== false}
          desktopReminders={data.settings.desktop_reminders !== false}
          replyReminders={data.settings.reply_reminders !== false}
          onRemindersChange={async (enabled) => {
            await api("settings", "POST", { reminders_enabled: enabled });
            setData((current) => current && ({
              ...current,
              settings: { ...current.settings, reminders_enabled: enabled },
            }));
          }}
        />
      </>) : (
    <div className="shell">
      {page !== 1 && page !== 6 && (
        <nav className="analysis-nav" aria-label={t("详细分析")} inert={!!detail}>
          {pages.map((name, index) => {
            if (index === 1 || index === 6) return null;
            const label = <><Icon index={index} />{name}</>;
            return page === index ? (
              <span key={index} aria-current="page">{label}</span>
            ) : (
              <button key={index} onClick={() => { location.hash = viewHashes[index]; }}>
                {label}
              </button>
            );
          })}
        </nav>
      )}
      <main className="content" data-page={page} inert={!!detail}>
        <header>
          <h1>{pages[page]}</h1>
          <div className="instance-line">
            <small>{t("本地实例")} · v{data.version}</small>
            <span className={connected ? "online" : ""}>
              {polling ? t("定时刷新") : connected ? t("实时连接") : t("等待重连")}
            </span>
          </div>
        </header>
        {!detail && feedback}
        {page === 0 && (
          <CodexStudy
            monitor={
              <CodexMonitor
                load={loadCodexMonitor}
                openRequest={hash === "#analysis-monitor" ? 1 : 0}
                key={JSON.stringify([
                  data.settings.monitor_enabled,
                  data.settings.capture_enabled,
                  data.settings.codex_enabled,
                  data.settings.save_raw,
                  data.settings.store_vectors,
                  data.settings.features_enabled,
                ])}
              />
            }
            load={loadCodexStudy}
            loadRollouts={loadCodexRollouts}
            rolloutsEnabled={data.settings.rollouts_enabled !== false}
            revision={data}
          />
        )}
        {page === 2 && <ModelInventory load={loadInventory} />}
        {page !== 3 && page !== 6 && (
          <div className="filters">
            <select
              aria-label={t("客户端")}
              value={client}
              onChange={(e) => setFilters({ ...filters, client: e.target.value })}
            >
              <option value="">{t("全部客户端")}</option>
              {["chatgpt", "codex", "local"].map((k) => (
                <option key={k} value={k}>
                  {label(k)}
                </option>
              ))}
            </select>
            <select
              aria-label={t("来源")}
              value={source}
              onChange={(e) => setFilters({ ...filters, source: e.target.value })}
            >
              <option value="">{t("全部来源")}</option>
              {["live", "import", "controlled", "replay"].map((k) => (
                <option key={k} value={k}>
                  {label(k)}
                </option>
              ))}
            </select>
            <input
              placeholder={t("按型号筛选")}
              aria-label={t("按型号筛选")}
              value={model}
              onChange={(e) => setFilters({ ...filters, model: e.target.value })}
            />
            <small>
              {t("本页 {shown} 条 · 库内 {total} 条", {
                shown: rows.length,
                total: data.total,
              })}
            </small>
          </div>
        )}
        {page === 0 && (
          <>
            <Stats
              items={[
                [t("观测回复"), rows.length],
                [t("报告标识"), modelNames.length],
                [
                  t("正在生成"),
                  rows.filter((r) => r.phase === "partial").length,
                ],
                [
                  t("待核查"),
                  rows.filter((r) => r.review === "quarantined").length,
                ],
              ]}
            />
            <div className="grid">
              <section>
                <h2>{t("最近回复")}</h2>
                {latest ? (
                  <>
                    <p>
                      {label(latest.client)} · {label(latest.source)} ·{" "}
                      {date(latest.observed_at)}
                    </p>
                    <dl>
                      {[
                        [t("用户选择"), latest.metadata.selected_model || t("未记录")],
                        [t("本轮请求"), requestNames(latest) || t("未记录")],
                        [t("服务端报告"), reportedNames(latest) || (latest.response_model ?
                          latest.response_model + " · " + t("响应体") : t("未捕获"))],
                        [t("客户端配置"), latest.metadata.configured_model],
                        [t("推理强度"), latest.metadata.reasoning_effort],
                        [t("首内容延迟"), duration(latest.timing.ttft_ms)],
                        [
                          t("可见推理耗时"),
                          duration(latest.timing.reasoning_ms),
                        ],
                        [
                          t("输入 / 缓存 token"),
                          (latest.metadata.input_tokens ?? "—") +
                            " / " +
                            (latest.metadata.cached_input_tokens ?? "—"),
                        ],
                        [
                          t("输出 / 推理 token"),
                          (latest.metadata.output_tokens ?? "—") +
                            " / " +
                            (latest.metadata.reasoning_output_tokens ?? "—"),
                        ],
                        [t("上下文压缩"), latest.metadata.compact_count],
                        [
                          t("主窗口已用额度"),
                          latest.metadata.quota_used_pct != null
                            ? latest.metadata.quota_used_pct + "%"
                            : "—",
                        ],
                        [
                          t("可验证测试通过 / 失败"),
                          (latest.metadata.tests_passed ?? "—") +
                            " / " +
                            (latest.metadata.tests_failed ?? "—"),
                        ],
                        [t("工具调用"), latest.tools.length],
                        [t("行为偏移"), latest.drift?.score?.toFixed(3)],
                        [
                          t("持续路由变化"),
                          <Routing value={latest.drift?.routing} compact />,
                        ],
                      ].map(([k, v]) => (
                        <React.Fragment key={k}>
                          <dt>{k}</dt>
                          <dd>{v ?? "—"}</dd>
                        </React.Fragment>
                      ))}
                    </dl>
                    {!detail && <button onClick={() => open(latest.id)}>
                      {t("查看完整证据 →")}
                    </button>}
                  </>
                ) : (
                  <Empty>{t("等待第一条观测")}</Empty>
                )}
              </section>
              <section>
                {latest ? (
                  <Probabilities r={latest} />
                ) : (
                  <h2>{t("独立行为归因")}</h2>
                )}
                <hr />
                <h3>{t("近期能力测试")}</h3>
                {data.diagnostics.length ? (
                  <p>
                    {data.diagnostics[0].target} ·{" "}
                    {dimensions[data.diagnostics[0].dimension]} ·{" "}
                    {data.diagnostics[0].score ?? t("未评分")}
                  </p>
                ) : (
                  <p>{t("尚无可用成绩")}</p>
                )}
              </section>
            </div>
            <React.Suspense><Trends rows={rows} compact /></React.Suspense>
          </>
        )}
        {page === 1 && (
          <section>
            <h2>{t("回复记录")}</h2>
            <Table rows={rows} open={open} key={JSON.stringify([offset, data.settings])} />
          </section>
        )}
        {page === 2 && (
          <>
            <Catalog
              revision={JSON.stringify([
                data.total,
                rows.map((r) => [
                  r.id,
                  r.phase,
                  r.review,
                  r.phase === "final" ? r.updated_at : null,
                ]),
              ])}
            />
            <WebAudit />
            <React.Suspense><Evaluation load={() => api("evaluations")} /></React.Suspense>
            <details>
              <summary>{t("查看公开历史实验 · AlpacaEval")}</summary>
              <React.Suspense><Evaluation load={() => api("evaluations?public=true")} /></React.Suspense>
            </details>
            <React.Suspense><Trends rows={rows} fingerprint /></React.Suspense>
            <section>
              <h2>{t("冻结基线")}</h2>
              {data.baselines.length ? (
                data.baselines.map((b) => (
                  <p key={b.profile + b.version}>
                    {b.profile.slice(0, 12)} · v{b.version} · {date(b.created)}{" "}
                    <button
                      disabled={!!pending}
                      aria-busy={pending === "baselines/" + b.profile + "?restore=" + b.version}
                      onClick={() =>
                        action(
                          "baselines/" + b.profile + "?restore=" + b.version,
                          "POST",
                        )
                      }
                    >
                      {t(pending === "baselines/" + b.profile + "?restore=" + b.version ? "正在处理…" : "恢复为新版本")}
                    </button>
                  </p>
                ))
              ) : (
                <Empty>{t("暂无冻结基线")}</Empty>
              )}
            </section>
          </>
        )}
        {page === 3 && (
          <Diagnostics
            data={data}
            reload={reload}
            initialClient={client || latest?.client || "chatgpt"}
          />
        )}
        {page === 4 && <React.Suspense><Trends rows={rows} /></React.Suspense>}
        {page === 5 && (
          <section>
            <h2>{t("观测事件")}</h2>
            {events.length ? (
              events.map((c) => (
                <button
                  className="event"
                  key={c.id}
                  onClick={() => open(c.reply_id)}
                >
                  <small>{date(c.observed_at)}</small>
                  <b>{label(c.kind)}</b>
                  <code>{JSON.stringify(c.evidence)}</code>
                </button>
              ))
            ) : (
              <Empty>{t("没有匹配的事件")}</Empty>
            )}
          </section>
        )}
        {page === 6 && (
          <Preferences
            api={api}
            onConfigured={configured}
            settings={data.settings}
            connected={connected}
            download={download}
            clear={async () => {
              await api("data?confirm=CLEAR", "DELETE");
              await reload();
            }}
            save={async (patch) => {
              await api("settings", "POST", patch);
              setData((current) => current && ({
                ...current, settings: { ...current.settings, ...patch },
              }));
              await reload();
            }}
          />
        )}
        {data.total > 300 && page !== 3 && page !== 6 && (
          <div className="actions">
            <button disabled={!offset} onClick={() => setOffset(offset - 300)}>
              {t("上一页")}
            </button>
            <span>{t("第 {page} 页", { page: offset / 300 + 1 })}</span>
            <button
              disabled={offset + 300 >= data.total}
              onClick={() => setOffset(offset + 300)}
            >
              {t("下一页")}
            </button>
          </div>
        )}
      </main>
      {detail && (
        <Details
          key={detail.id}
          r={detail}
          feedback={feedback}
          close={closeDetail}
          pending={pending}
          action={action}
        />
      )}
    </div>
      )}
    </>
  );
}
function ReplyPage({ id, candidate, finalScores }: { id: string; candidate: string; finalScores: boolean }) {
  const { t } = useI18n();
  const [attempt, setAttempt] = useState(0);
  const { record, message, paused, readyToRetry } = useLinkedReply(id, loadRecord, loadCodexMonitor, attempt, candidate);
  if (record) return <Details
    r={record}
    feedback={null}
    standalone
    candidate={candidate}
    finalScores={finalScores}
    close={() => {
      const view = modelView(record, candidate, finalScores);
      const parent = monitorHash(record.id, view.picked, !!view.caption && !view.sent);
      if (history.state?.amoParent === parent) history.back();
      else location.replace(parent);
    }}
  />;
  return <main className="reply-page"><section className="reply-document">
    <h1>{t("这条回复的监控结果")}</h1>
    <p role="status">{t(message)}</p>
    <div className="actions">
      {readyToRetry && <button onClick={() => setAttempt(n => n + 1)}>{t("刷新")}</button>}
      {paused && <a href="#analysis-settings">{t("打开设置")}</a>}
      <a href="#codex-monitor">{t("监控首页")}</a>
    </div>
  </section></main>;
}

function DashboardRoute({ failed }: { failed: boolean }) {
  const [hash, setHash] = useState(location.hash);
  React.useLayoutEffect(() => {
    if (hash.startsWith("#reply/")) window.scrollTo(0, 0);
  }, [hash]);
  useEffect(() => {
    const update = () => setHash(location.hash);
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  if (!token) return <Login failed={failed} />;
  const [path, params] = hash.split("?", 2);
  const query = new URLSearchParams(params);
  // Bare #reply links are embedded in old and new chat footers. Only an
  // explicit drill-down (including existing model links) opens the report.
  if (path.startsWith("#reply/")) {
    const id = path.slice(7).toLowerCase();
    if (!id || query.has("model") || query.get("view") === "detail") {
      return <ReplyPage key={hash} id={id} candidate={query.get("model") ?? ""} finalScores={query.get("score") === "final"} />;
    }
    query.set("reply", id);
    return <App hash="#codex-monitor" query={query} />;
  }
  return <App hash={path || "#codex-monitor"} query={query} />;
}

function Panel() {
  const { t } = useI18n();
  const [state, setState] = useState(invite ? "connecting" : "ready");
  useEffect(() => {
    if (!invite) return;
    const code = invite;
    invite = "";
    pairPanel(code).then(() => setState("ready"), () => setState("failed"));
  }, []);
  if (state === "connecting") {
    return <main className="login pair-stage">
      <div className="pair-bar"><OrbitBrand /></div>
      <div className="pair-body"><OrbitArt /><section>
        <h1 role="status">{t("正在连接本机星鉴…")}</h1>
      </section></div>
    </main>;
  }
  return <DashboardRoute failed={state === "failed"} />;
}

createRoot(document.getElementById("root")!).render(
  <LanguageProvider><ThemeProvider><Panel /></ThemeProvider></LanguageProvider>,
);
