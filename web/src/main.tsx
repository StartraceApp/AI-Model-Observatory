import {
  LanguageProvider,
  LanguagePicker,
  useI18n,
  errorMessage,
} from "./i18n";
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { Evaluation } from "./evaluation";
import { CodexStudy } from "./codex-study";
import { CodexMonitor, type MonitorReport } from "./codex-monitor";
import { Trends, Capability } from "./plots";
import "./style.css";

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
      <p>
        {t(
          "行为变化不能证明后端切换。仅使用完整回复的独立文本评分，每组比较使用不同对话。",
        )}
      </p>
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
      <p>{t("仅统计扩展声明的在线观测。排除导入和回放，仍需对照真实页面。")}</p>
      <button
        disabled={result?.pending}
        onClick={() => {
          set({ pending: true });
          api("web-audit")
            .then(set)
            .catch(() => set({ error: true }));
        }}
      >
        {t("核查最近24小时")}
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
      <p>
        {t(
          "只统计完整回复，排除回放。候选数按已审核且有报告标签的特征记录计算，训练前还需去重和分组。",
        )}
      </p>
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
          </summary>
          {v.sources.map((s: Dict) => (
            <p key={s.label}>
              {s.label} · {s.n}{" "}
              {v.descriptive_only
                ? t("仅供描述性研究")
                : s.held_out
                  ? t("整类留出")
                  : ""}
            </p>
          ))}
        </details>
      ))}
    </section>
  );
}

function Brand() {
  return (
    <div className="brand">
      <span className="logo">
        <Icon index={0} />
      </span>
      <div>
        Observatory<small>AI MODEL OBSERVATORY</small>
      </div>
    </div>
  );
}
let token = localStorage.getItem("amo") || "";
async function request(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
) {
  const response = await fetch("/api/" + path, {
    signal,
    method,
    headers: {
      Authorization: "Bearer " + token,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    if (response.status === 401 && path !== "pair") {
      localStorage.removeItem("amo");
      location.reload();
    }
    throw new Error(
      (await response.json().catch(() => ({}))).detail ||
        "操作失败 · " + response.status,
    );
  }
  return response;
}
async function api(path: string, method = "GET", body?: unknown) {
  return (await request(path, method, body)).json();
}
function Login() {
  const { t, message } = useI18n();
  const [error, setError] = useState("");
  return (
    <main className="login">
      <section>
        <Brand />
        <LanguagePicker />
        <h1>{t("连接本地观测台")}</h1>
        <p>
          {t("在项目终端运行")} <code>amo pair</code>{" "}
          {t("获取五分钟内有效的一次性配对码。")}
        </p>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              const code = new FormData(e.currentTarget).get("code");
              token = (await api("pair", "POST", { code })).token;
              localStorage.setItem("amo", token);
              location.reload();
            } catch (err) {
              setError(errorMessage(err));
            }
          }}
        >
          <label>
            {t("配对码")}
            <input
              name="code"
              autoFocus
              required
              autoComplete="off"
              type="password"
            />
          </label>
          <button className="primary">{t("连接观测台")}</button>
        </form>
        <p role="alert">{message(error)}</p>
      </section>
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
        {t("独立行为归因")} <Badge value={r.inference.status} />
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
function Table({ rows, open }: { rows: Row[]; open: (id: string) => void }) {
  const { t, label, date } = useI18n();
  return rows.length ? (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {[
              t("观测时间"),
              t("客户端 / 来源"),
              t("报告标识"),
              t("行为归因"),
              t("首内容"),
              t("总耗时"),
              t("状态"),
            ].map((x) => (
              <th key={x}>{x}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} onClick={() => open(r.id)}>
              <td>
                <button className="link">{date(r.observed_at)}</button>
              </td>
              <td>
                {label(r.client)} · {label(r.source)}
              </td>
              <td>{r.reported_model || "—"}</td>
              <td>{r.inference.label || label(r.inference.status)}</td>
              <td>{duration(r.timing.ttft_ms)}</td>
              <td>{duration(r.timing.total_ms)}</td>
              <td>
                <Badge value={r.phase} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  ) : (
    <Empty>
      {t(
        "当前筛选范围内没有回复。可从终端导入会话，或在获得授权后连接采集器。",
      )}
    </Empty>
  );
}
function Details({
  r,
  feedback,
  close,
  action,
}: {
  r: Row;
  feedback: React.ReactNode;
  close: () => void;
  action: (path: string, method: string, body?: unknown) => Promise<void>;
}) {
  const { t, label, date } = useI18n();
  return (
    <div className="shade" onClick={close}>
      <aside
        className="drawer"
        role="dialog"
        aria-label={t("回复证据")}
        onClick={(e) => e.stopPropagation()}
      >
        <button className="close" onClick={close}>
          {t("关闭 ×")}
        </button>
        <h2>{t("回复证据")}</h2>
        {feedback}
        <p>
          {date(r.observed_at)} · {label(r.client)} · {label(r.source)}
        </p>
        <Stats
          items={[
            [t("用户选择"), r.metadata.selected_model || "—"],
            [t("服务端报告"), r.reported_model || "—"],
            [t("客户端配置"), r.metadata.configured_model || "—"],
            [t("标识比较"), label(r.comparison)],
          ]}
        />
        <Probabilities r={r} />
        <Routing value={r.drift?.routing} />
        {r.thread_evidence?.length > 0 && (
          <details>
            <summary>{t("同一对话的连续证据")}</summary>
            <p>
              {t(
                "按时间列出最近至多 12 条同条件回复。百分比是文本分类器分配给报告标签的已知类概率。同一对话内的回复相互关联，仅供核查。",
              )}
            </p>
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
        {r.phase === "final" && (
          <div className="actions">
            <button
              onClick={() =>
                action("records/" + r.id + "/review?decision=approved", "POST")
              }
            >
              {t("审核纳入候选")}
            </button>
            <button
              onClick={() =>
                action(
                  "records/" + r.id + "/review?decision=quarantined",
                  "POST",
                )
              }
            >
              {t("隔离")}
            </button>
            <button onClick={() => action("baselines/" + r.profile, "POST")}>
              {t("冻结同层基线")}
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
          <details key={k} open={i === 0}>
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
        <button
          className="danger"
          onClick={() => {
            if (confirm(t("删除这条回复并移除相关画像基线？")))
              void action("records/" + r.id, "DELETE");
          }}
        >
          {t("删除记录")}
        </button>
      </aside>
    </div>
  );
}
const loadCodexStudy = () => api("codex-study");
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
        <p>
          {t(
            "每题由你在目标客户端提交一次，可能消耗该客户端额度。成绩对应本次测试。编程题需要命令行隔离评分。",
          )}
        </p>
        <div className="actions">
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
            disabled={!data.settings.active_enabled}
            className="primary"
            onClick={async () => {
              try {
                setPreview(await api("diagnostics/preview", "POST", q));
              } catch (e) {
                setResult(errorMessage(e));
              }
            }}
          >
            {t("生成题目")}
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
            <div className="actions">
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
              placeholder={t("粘贴本次回答")}
              value={answer}
              onChange={(e) => setAnswer(e.target.value)}
            />
            <button
              disabled={!answer || !target}
              onClick={async () => {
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
                }
              }}
            >
              {t("本地评分")}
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
      <Capability rows={data.diagnostics} />
      <section>
        <h2>{t("验证题监控")}</h2>
        <p>
          {t(
            "按客户端、配置、维度、难度和题库版本分组。同一种子的重复作答仅保留首次有效观测参与变化检测。冻结前请核对该组历史验证成绩处于稳定期。",
          )}
        </p>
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
              onClick={async () => {
                if (!confirm(t("确认该组历史验证样本适合作为稳定基线？")))
                  return;
                try {
                  const b = await api("baselines/" + r.profile, "POST");
                  setResult(
                    b.calibrated ? "已冻结并校准" : "已冻结，独立校准窗口不足",
                  );
                  reload();
                } catch (e) {
                  setResult(errorMessage(e));
                }
              }}
            >
              {t("审核并冻结该组基线")}
            </button>
            {r.drift && <pre>{JSON.stringify(r.drift, null, 2)}</pre>}
          </div>
        ))}
      </section>
    </>
  );
}
function App() {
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
  const settingsNames: Dict = {
    capture_enabled: t("接收观测事件"),
    codex_enabled: t("允许 Codex 只读采集"),
    monitor_enabled: t("启用 Codex 后台监控"),
    rollouts_enabled: t("检测 Codex 灰测线索"),
    features_enabled: t("提取行为特征"),
    inference_enabled: t("运行本地分类器"),
    drift_enabled: t("检测分布漂移"),
    active_enabled: t("启用主动诊断"),
    store_vectors: t("保存语义向量"),
    save_raw: t("保存过滤后的问答原文"),
  };

  const [page, setPage] = useState(0),
    [data, setData] = useState<State>(),
    [connected, setConnected] = useState(false),
    [notice, setNotice] = useState(""),
    [detail, setDetail] = useState<Row>(),
    [offset, setOffset] = useState(0);
  const [client, setClient] = useState(""),
    [source, setSource] = useState(""),
    [model, setModel] = useState("");
  const [dark, setDark] = useState(localStorage.getItem("theme") === "dark");
  const [diagnosticClient, setDiagnosticClient] = useState("chatgpt");
  const [monitorOpenRequest, setMonitorOpenRequest] = useState(0);
  useEffect(() => {
    if (page !== 0 && location.hash === "#codex-monitor") {
      history.replaceState(
        history.state,
        "",
        location.pathname + location.search,
      );
      setMonitorOpenRequest(0);
    }
  }, [page]);
  useEffect(() => {
    function openMonitor() {
      if (location.hash !== "#codex-monitor") return;
      setPage(0);
      setDetail(undefined);
      setMonitorOpenRequest((n) => n + 1);
    }
    openMonitor();
    window.addEventListener("hashchange", openMonitor);
    return () => window.removeEventListener("hashchange", openMonitor);
  }, []);
  const reload = () =>
    api("state?offset=" + offset)
      .then(setData)
      .catch((e) => setNotice(errorMessage(e)));
  useEffect(() => {
    let done = false,
      ws: WebSocket,
      timer: number;
    function connect() {
      ws = new WebSocket("ws://" + location.host + "/api/live");
      ws.onopen = () => ws.send(token);
      ws.onmessage = (e) => {
        setConnected(true);
        if (JSON.parse(e.data).changed) void reload();
      };
      ws.onclose = () => {
        setConnected(false);
        if (!done) timer = window.setTimeout(connect, 2500);
      };
    }
    void reload();
    connect();
    return () => {
      done = true;
      clearTimeout(timer);
      ws.close();
    };
  }, [offset]);
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("theme", dark ? "dark" : "light");
  }, [dark]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDetail(undefined);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  const open = (id: string) =>
    api("records/" + id)
      .then(setDetail)
      .catch((e) => setNotice(errorMessage(e)));
  async function action(path: string, method: string, body?: unknown) {
    try {
      const result = await api(path, method, body);
      setNotice(
        result.calibrated === false ? "基线已冻结，校准证据不足。" : "已保存",
      );
      if (detail) {
        if (method === "DELETE") setDetail(undefined);
        else await open(detail.id);
      }
      await reload();
    } catch (e) {
      setNotice(errorMessage(e));
    }
  }
  if (!data)
    return (
      <main className="login">{message(notice) || t("正在连接本地服务…")}</main>
    );
  const rows = data.records.filter(
    (r) =>
      (!client || r.client === client) &&
      (!source || r.source === source) &&
      (!model ||
        (r.reported_model || r.metadata.configured_model || "")
          .toLowerCase()
          .includes(model.toLowerCase())),
  );
  const latest = rows[0],
    ids = new Set(rows.map((r) => r.id)),
    events = data.changes.filter((c) => ids.has(c.reply_id));
  async function download(kind: string) {
    try {
      const res = await request(
        "export/" + kind + "?" + new URLSearchParams({ client, source, model }),
      );
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = "amo." + kind;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setNotice(errorMessage(e));
    }
  }
  const feedback = notice ? (
    <div role="status" className="notice">
      {message(notice)}
      <button onClick={() => setNotice("")}>{t("关闭")}</button>
    </div>
  ) : null;
  const modelNames = [
    ...new Set(rows.map((r) => r.reported_model).filter(Boolean)),
  ];
  return (
    <div className="shell">
      <aside className="nav">
        <Brand />
        <nav>
          {pages.map((p, i) => (
            <button
              key={p}
              className={page === i ? "active" : ""}
              onClick={() => {
                setPage(i);
                if (i === 3) setDiagnosticClient("chatgpt");
                setNotice("");
              }}
            >
              <Icon index={i} />
              {p}
            </button>
          ))}
        </nav>
        <footer>
          <small>
            {t("本地实例")} · v{data.version}
          </small>
          <span className={connected ? "online" : ""}>
            ● {connected ? t("实时连接") : t("等待重连")}
          </span>
        </footer>
      </aside>
      <main className="content">
        <header>
          <div>
            <small>
              {t("模型观测台")} / {pages[page]}
            </small>
            <h1>{pages[page]}</h1>
          </div>
          <div className="actions">
            <LanguagePicker />
            <button onClick={() => setDark(!dark)}>
              {dark ? t("浅色模式") : t("深色模式")}
            </button>
          </div>
        </header>
        {!detail && feedback}
        {page === 0 && (
          <CodexStudy
            monitor={
              <CodexMonitor
                load={loadCodexMonitor}
                openRequest={monitorOpenRequest}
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
            diagnose={() => {
              setDiagnosticClient("codex");
              setNotice("");
              setPage(3);
            }}
          />
        )}
        {page !== 3 && page !== 6 && (
          <div className="filters">
            <select
              aria-label={t("客户端")}
              value={client}
              onChange={(e) => setClient(e.target.value)}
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
              onChange={(e) => setSource(e.target.value)}
            >
              <option value="">{t("全部来源")}</option>
              {["live", "import", "controlled", "replay"].map((k) => (
                <option key={k} value={k}>
                  {label(k)}
                </option>
              ))}
            </select>
            <input
              placeholder={t("筛选报告或配置标识")}
              value={model}
              onChange={(e) => setModel(e.target.value)}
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
                        [t("用户选择"), latest.metadata.selected_model],
                        [t("服务端报告"), latest.reported_model],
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
                    <button onClick={() => open(latest.id)}>
                      {t("查看完整证据 →")}
                    </button>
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
                <button
                  onClick={() => {
                    setDiagnosticClient(
                      latest?.client === "codex" ? "codex" : "chatgpt",
                    );
                    setPage(3);
                  }}
                >
                  {t("查看能力诊断 →")}
                </button>
              </section>
            </div>
            <Trends rows={rows} compact />
          </>
        )}
        {(page === 0 || page === 1) && (
          <section>
            <h2>{page === 0 ? t("近期回复") : t("回复记录")}</h2>
            <Table rows={page === 0 ? rows.slice(0, 10) : rows} open={open} />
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
            <Evaluation load={() => api("evaluations")} />
            <details>
              <summary>{t("查看公开历史实验 · AlpacaEval")}</summary>
              <p>
                {t(
                  "以下结果来自五组公开历史输出。四个来源参与登记，另一个来源用于未知类别测试。当前 ChatGPT 和 Codex 的归因能力仍需各自验证。",
                )}
              </p>
              <Evaluation load={() => api("evaluations?public=true")} />
            </details>
            <Trends rows={rows} fingerprint />
            <section>
              <h2>{t("冻结基线")}</h2>
              {data.baselines.length ? (
                data.baselines.map((b) => (
                  <p key={b.profile + b.version}>
                    {b.profile.slice(0, 12)} · v{b.version} · {date(b.created)}{" "}
                    <button
                      onClick={() =>
                        action(
                          "baselines/" + b.profile + "?restore=" + b.version,
                          "POST",
                        )
                      }
                    >
                      {t("恢复为新版本")}
                    </button>
                  </p>
                ))
              ) : (
                <Empty>{t("可在完整回复的证据页审核样本并冻结基线。")}</Empty>
              )}
            </section>
          </>
        )}
        {page === 3 && (
          <Diagnostics
            data={data}
            reload={reload}
            initialClient={diagnosticClient}
          />
        )}
        {page === 4 && <Trends rows={rows} />}
        {(page === 5 || page === 1) && (
          <section>
            <h2>{t("观测事件")}</h2>
            <p>{t("当前页关联的最近 500 条事件范围")}</p>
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
          <>
            <section>
              <h2>{t("本地采集与隐私")}</h2>
              {Object.entries(settingsNames).map(([k, v]) => (
                <label className="setting" key={k}>
                  {v}
                  <input
                    type="checkbox"
                    checked={data.settings[k]}
                    onChange={(e) => {
                      if (
                        k === "save_raw" &&
                        e.target.checked &&
                        !confirm(
                          t("后续问答将以过滤后的原文保存在本机。确认启用？"),
                        )
                      )
                        return;
                      void action("settings", "POST", {
                        [k]: e.target.checked,
                      });
                    }}
                  />
                </label>
              ))}
              <label className="setting">
                {t("详细记录保留天数，0 为长期保留")}
                <input
                  type="number"
                  min="0"
                  max="36500"
                  defaultValue={data.settings.retention_days}
                  onBlur={(e) => {
                    const days = Number(e.target.value);
                    if (
                      days !== data.settings.retention_days &&
                      confirm(t("立即按新的保留期清理过期记录？"))
                    )
                      void action("settings", "POST", { retention_days: days });
                  }}
                />
              </label>
              <p>
                {t(
                  "原文开关只影响后续写入。删除独立备份及训练产物需在本机另行处理。",
                )}
              </p>
            </section>
            <section>
              <h2>{t("导出观测记录")}</h2>
              <p>
                {t(
                  "使用观测页筛选条件，覆盖全部分页。包含特征和证据，省略问答原文。",
                )}
              </p>
              <div className="actions">
                {["json", "csv", "parquet"].map((k) => (
                  <button key={k} onClick={() => download(k)}>
                    {k.toUpperCase()}
                  </button>
                ))}
              </div>
            </section>
            <section>
              <h2>{t("实例管理")}</h2>
              <p>
                {t("运行 amo doctor 查看安装状态，运行 amo pair 配对扩展。")}
              </p>
              <div className="actions">
                <button
                  onClick={() => {
                    localStorage.removeItem("amo");
                    location.reload();
                  }}
                >
                  {t("退出本机面板")}
                </button>
                <button
                  className="danger"
                  onClick={() => {
                    if (
                      prompt(
                        t(
                          "清空所有观测、诊断、基线和采集进度。输入 CLEAR 确认",
                        ),
                      ) === "CLEAR"
                    )
                      void action("data?confirm=CLEAR", "DELETE");
                  }}
                >
                  {t("清空观测数据库")}
                </button>
              </div>
            </section>
          </>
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
          r={detail}
          feedback={feedback}
          close={() => setDetail(undefined)}
          action={action}
        />
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  <LanguageProvider>{token ? <App /> : <Login />}</LanguageProvider>,
);
