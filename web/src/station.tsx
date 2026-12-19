import { useEffect, useRef, useState } from "react";
import type { LocalApi } from "./gray-lab";
import { useI18n } from "./i18n";

type Say = (zh: string, en: string) => string;
function useText(): Say {
  const { locale } = useI18n();
  return (zh, en) => (locale === "en" ? en : zh);
}
function checks(s: Say) {
  return {
    digital: [
      s("数字指纹", "Number patterns"),
      s(
        "用三组数字的分布，找出最像的参考模型。",
        "Compare three number sequences with reference models.",
      ),
      "M4 18v-4m5 4V6m5 12V9m5 9V3M3 21h18",
    ],
    traceone: [
      "TraceOne",
      s(
        "比对数字和品牌选择，交叉核对型号。",
        "Cross-check number and brand preferences.",
      ),
      "M15 5a7 7 0 1 0 0 14M9 5a7 7 0 1 1 0 14M12 7v10m-3-7 6 4m-6 0 6-4",
    ],
    tokenizer: [
      s("分词器", "Tokenizer"),
      s(
        "根据输入计数判断分词方式，排查家族差异。",
        "Check tokenizer families using input token counts.",
      ),
      "M8 5H4v14h4M16 5h4v14h-4M10 8v8m4-8v8",
    ],
    gray: [
      s("灰测知识", "Knowledge"),
      s(
        "闭卷回答新近事件，用基础题和错误前提做对照。",
        "Test recent knowledge with controls and false premises.",
      ),
      "M12 6Q8 3 3 5v14q5-2 9 1 4-3 9-1V5q-5-2-9 1v14",
    ],
    conversation: [
      s("多轮对话", "Conversation"),
      s(
        "连续追问三轮，观察上下文理解与修正。",
        "Track context and corrections over three turns.",
      ),
      "M4 4h13v10H9l-5 4zM9 18h6l5 3V9",
    ],
    tools: [
      s("工具与恢复", "Tool recovery"),
      s(
        "模拟读取失败，检查能否在后续轮次恢复。",
        "Simulate a failed read and check later recovery.",
      ),
      "M7 6 3 12l4 6m10-12 4 6-4 6M14 4l-4 16",
    ],
    route: [
      s("路由稳定性", "Route stability"),
      s(
        "同题独立测三次，对照回执和行为变化。",
        "Repeat a task in three sessions and compare receipts.",
      ),
      "M3 6h3c6 0 6 12 12 12h3m-3-3 3 3-3 3M3 18h3c2 0 3-1 4-3m4-6c1-2 2-3 4-3h3m-3-3 3 3-3 3",
    ],
    pair: [
      s("6.2 双模型辨别", "6.2 head-to-head"),
      s(
        "只在 Astra 和 Sol 之间比较所选模型的回答。",
        "Compare the answer against Astra and Sol only.",
      ),
      "M10 4H5v16h5m4-16h5v16h-5M8 12h8m-6-2-2 2 2 2m4-4 2 2-2 2",
    ],
  };
}
type Key = keyof ReturnType<typeof checks>;
type Evidence = {
  ranking?: { model: string; share: number | null }[];
  leader?: string;
  share?: number | null;
  label?: string;
  groups?: Record<string, { correct: number; total: number }>;
  verdict?: string;
  family?: string;
  match?: boolean | null;
  reported?: string[];
  receipts?: number;
  mismatches?: number;
  changed?: boolean | null;
  divergence?: number | null;
  recovered?: boolean | null;
  responses?: number;
  scored?: number;
  turns?: number;
};
type Result = {
  status:
    | "ok"
    | "pending"
    | "running"
    | "insufficient"
    | "unsupported"
    | "failed"
    | "cancelled";
  calls: number;
  data?: Evidence;
  error?: string;
};
type Job = {
  id: string;
  created_at: string;
  model: string;
  items: Key[];
  status:
    "complete" | "partial" | "failed" | "cancelled" | "scheduled" | "running";
  calls: number;
  maximum: number;
  maximum_responses: number;
  results: Record<Key, Result>;
  input_tokens: number;
  output_tokens: number;
  error?: string;
};
type Snapshot = {
  config: {
    ready: boolean;
    reason?: string;
    busy: boolean;
    auto: boolean;
    limit: number;
    used: number;
  };
  model: string | null;
  costs: Record<Key, number>;
  extra_responses: Partial<Record<Key, number>>;
  trace_models: string[];
  pair_models: string[];
  gray_models: string[];
  gray_generic: boolean;
  jobs: Job[];
};
function signal(key: Key, d: Evidence) {
  if (key === "digital") return d.ranking?.[0]?.model;
  if (key === "traceone") return d.label;
  if (key === "conversation" || key === "tools" || key === "pair")
    return d.leader;
}
function Meter({
  value,
  total,
  label,
  busy,
}: {
  value: number;
  total: number;
  label: string;
  busy: boolean;
}) {
  return (
    <div className="st-meter" data-running={busy}>
      <svg viewBox="0 0 290 202" fill="none" aria-hidden="true">
        <g transform="translate(145 101)">
          <circle
            r="95"
            stroke="currentColor"
            strokeDasharray=".6 4.374"
            opacity=".52"
            strokeWidth="5"
          />
          <circle r="83" stroke="currentColor" opacity=".16" />
          <g transform="rotate(-26)">
            <ellipse rx="146" ry="45" stroke="currentColor" opacity=".42" />
            <ellipse rx="142" ry="35" stroke="currentColor" opacity=".17" />
            <circle r="4" cx="146" fill="currentColor" />
          </g>
          <circle r="74" fill="#1c1d24" stroke="#383743" strokeWidth="5" />
          {Array.from({ length: total }, (_, i) => (
            <circle
              key={i}
              r="74"
              pathLength="100"
              transform={"rotate(" + (-89 + (i * 360) / total) + ")"}
              stroke={i < value ? "currentColor" : "none"}
              strokeWidth="5"
              strokeDasharray={100 / total - 1 + " 100"}
            />
          ))}
          <g className="st-satellite">
            <circle cy="-83" r="8" fill="currentColor" opacity=".15" />
            <circle cy="-83" r="3.8" fill="currentColor" />
          </g>
        </g>
      </svg>
      <div>
        <strong>
          {value}
          <small> / {total}</small>
        </strong>
        <span>{label}</span>
      </div>
    </div>
  );
}
function fmt(v?: number | null) {
  return v == null ? "" : " · " + (v * 100).toFixed(1) + "%";
}
function describe(s: Say, k: Key, r: Result) {
  if (r.status === "failed")
    return r.error === "timeout"
      ? s("请求超时，未自动重试。", "Timed out. No retry was sent.")
      : s(
          "检测中断，请检查订阅、登录和型号。",
          "Interrupted. Check subscription, login and model.",
        );
  const d = r.data;
  if (!d) return "";
  const bits: string[] = [];
  const closest = signal(k, d);
  if (closest && r.status === "ok")
    bits.push(closest + fmt(k === "digital" ? d.ranking?.[0]?.share : d.share));
  if (k === "gray" && d.groups) {
    for (const [key, name] of [
      ["recent", s("近期", "Recent")],
      ["control", s("基础", "Controls")],
      ["sanity", s("前提", "Premises")],
    ]) {
      const g = d.groups[key];
      if (g) bits.push(name + " " + g.correct + "/" + g.total);
    }
    if (d.verdict === "limited") bits.push(s("对照未通过", "Failed controls"));
  }
  if (k === "tokenizer" && d.family)
    bits.push(
      d.family,
      d.match == null
        ? s("仅辨别家族", "Family only")
        : d.match
          ? s("分词相符", "Consistent")
          : s("分词不符", "Mismatch"),
    );
  if (k === "route") {
    if (d.changed != null)
      bits.push(
        d.changed
          ? s("回执有变化", "Receipt changed")
          : s("回执一致", "Consistent receipts"),
      );
    if (d.divergence != null)
      bits.push(s("行为差异 ", "Divergence ") + d.divergence.toFixed(3));
  }
  if (k === "tools" && d.recovered != null)
    bits.push(
      d.recovered ? s("已恢复", "Recovered") : s("未恢复", "No recovery"),
    );
  if (d.reported?.length)
    bits.push(s("回执 ", "Reported ") + d.reported.join(", "));
  if (d.receipts === 0) bits.push(s("未捕获回执", "No receipt"));
  if (d.mismatches)
    bits.push(
      s(
        d.mismatches + " 次回执与所选型号不符",
        d.mismatches + " mismatched receipts",
      ),
    );
  if (d.responses && d.responses > r.calls)
    bits.push(
      s(
        "含工具共 " + d.responses + " 次响应",
        d.responses + " responses including tools",
      ),
    );
  return bits.join(" · ");
}
const active = (job: Job) =>
  job.status === "running" || job.status === "scheduled";
function status(s: Say, j: Job) {
  return {
    running: s("检测中", "Running"),
    scheduled: s("等待开始", "Queued"),
    cancelled: s("已停止", "Stopped"),
    failed: s("未完成", "Failed"),
    partial: s("部分完成", "Partial"),
    complete: s("已完成", "Complete"),
  }[j.status];
}
function Report({ job }: { job: Job }) {
  const s = useText();
  const names = checks(s);
  const labels = {
    pending: s("待测", "Queued"),
    running: s("检测中", "Running"),
    failed: s("失败", "Failed"),
    insufficient: s("证据不足", "Inconclusive"),
    unsupported: s("不适用", "Skipped"),
    cancelled: s("已停止", "Stopped"),
    ok: s("已测", "Done"),
  };
  const leads = job.items.flatMap((k) => {
    const r = job.results[k];
    const id = r.status === "ok" && r.data && signal(k, r.data);
    return id ? [id] : [];
  });
  const counts = Array.from(new Set(leads))
    .map((id) => ({ id, n: leads.filter((l) => l === id).length }))
    .sort((a, b) => b.n - a.n);
  const best = counts.filter((c) => c.n === counts[0].n);
  const conflicts = job.items.filter((k) => {
    const d = job.results[k]?.data;
    return d?.match === false || d?.changed || (d?.mismatches ?? 0) > 0;
  });
  const conflict = conflicts.length > 0;
  const varies = counts.length > 1;
  const repeat =
    conflict ||
    varies ||
    job.status !== "complete" ||
    leads.some((id) => id !== job.model) ||
    job.items.some((k) => job.results[k].status === "insufficient");
  return (
    <>
      <div className="st-row">
        <h2>{s("体检报告", "Report")}</h2>
        <small role="status">
          {status(s, job)} · {job.calls}/{job.maximum} {s("轮", "turns")}
        </small>
      </div>
      {!active(job) && (
        <div className="st-verdict" data-warn={repeat}>
          <b>
            {best.length
              ? (best.length > 1
                  ? s("多项结论并列", "Tied leaders")
                  : s("最常匹配", "Most frequent match")) +
                " · " +
                best.map((c) => c.id).join(" / ") +
                " (" +
                best[0].n +
                "/" +
                leads.length +
                ")"
              : s("没有足够的型号判断依据", "No model-level conclusion")}
          </b>
          <p>
            {conflict
              ? conflicts.map((k) => names[k][0]).join(s("、", ", ")) +
                s(
                  "的回执或分词有差异。",
                  " showed a receipt or tokenizer discrepancy. ",
                )
              : varies
                ? s(
                    "不同检查指向了不同型号。",
                    "Tests point to different models. ",
                  )
                : ""}
            {repeat
              ? s(
                  "建议单独复测存疑项。",
                  "Repeat uncertain checks separately. ",
                )
              : s("暂不需要复测。", "No repeat suggested. ")}
            {s(
              "按给出型号的项目计票。百分比是各项内部占比，无法证明旧回复换过模型。",
              "Counts model-level votes. Shares are test-specific and cannot verify prior replies.",
            )}
          </p>
        </div>
      )}
      {job.items.map((k) => {
        const r = job.results[k];
        const description = describe(s, k, r);
        const warn = conflicts.includes(k);
        return (
          <div
            className="st-result"
            key={k}
            data-state={warn ? "insufficient" : r.status}
          >
            <div className="st-row">
              <strong>{names[k][0]}</strong>
              <small>
                {r.calls} {s("轮", r.calls === 1 ? "turn" : "turns")} ·{" "}
                {warn ? s("有差异", "Discrepancy") : labels[r.status]}
              </small>
            </div>
            {description && <p>{description}</p>}
          </div>
        );
      })}
      <small className="st-totals">
        Tokens · {s("输入", "In")} {job.input_tokens?.toLocaleString() ?? "—"} ·{" "}
        {s("输出", "Out")} {job.output_tokens?.toLocaleString() ?? "—"}
      </small>
    </>
  );
}

export function Station({ api }: { api: LocalApi }) {
  const s = useText();
  const names = checks(s);
  const keys = Object.keys(names) as Key[];
  const [data, setData] = useState<Snapshot>();
  const [draft, setDraft] = useState<string>();
  const [selection, choose] = useState<Key[] | null>(null);
  const [sending, send] = useState(false);
  const [offline, lost] = useState(false);
  const [error, failed] = useState(false);
  const [focus, show] = useState<string>();
  const [revision, refresh] = useState(0);
  const [custom, edit] = useState(false);
  const generation = useRef(0);
  const block = useRef(false);
  const panel = useRef<HTMLDivElement>(null);
  const polling = data?.config?.busy;
  useEffect(() => {
    let timer = 0;
    const id = ++generation.current;
    async function read() {
      try {
        const v = await api<Snapshot>("probes/station");
        if (id !== generation.current) return;
        if (!v.costs || !v.jobs) throw Error();
        setData(v);
        if (v.jobs[0] && active(v.jobs[0])) show(v.jobs[0].id);
        lost(false);
      } catch {
        if (id === generation.current) lost(true);
      }
      if (id === generation.current)
        timer = window.setTimeout(read, polling ? 1200 : 10000);
    }
    if (!sending) void read();
    return () => {
      generation.current++;
      clearTimeout(timer);
    };
  }, [api, revision, sending, polling]);
  if (!data)
    return (
      <div className="lab-retry" role="status">
        {offline ? (
          <>
            {s("体检站暂不可用", "Checkup unavailable")}
            <button onClick={() => refresh((n) => n + 1)}>
              {s("刷新", "Refresh")}
            </button>
          </>
        ) : (
          s("正在检查本机环境…", "Checking local setup…")
        )}
      </div>
    );
  const { config, jobs } = data;
  const running = jobs.find(active);
  const current = running ?? jobs.find((j) => j.id === focus);
  const model = (draft ?? data.model ?? "").trim();
  const valid = /^gpt-[0-9][a-zA-Z0-9._-]{0,49}$/.test(model);
  const models = Array.from(
    new Set(
      [
        data.model,
        ...data.pair_models,
        ...data.gray_models,
        ...data.trace_models,
      ].filter((m): m is string => !!m),
    ),
  );
  const reason = (k: Key) => {
    if (k === "pair" && !data.pair_models.includes(model))
      return s(
        "仅适用于 GPT-6.2 Astra 和 Sol。",
        "Only available for GPT-6.2 Astra and Sol.",
      );
    if (k === "traceone" && !data.trace_models.includes(model))
      return s("参考库未收录此型号。", "No matching reference for this model.");
    if (k === "gray" && !data.gray_generic && !data.gray_models.includes(model))
      return s("没有适用的闭卷题库。", "No compatible question set.");
    if (!(k in data.costs))
      return s("当前版本暂不支持。", "Not supported in this version.");
    return "";
  };
  const available = keys.filter((k) => !reason(k));
  const selected = available.filter((k) => !selection || selection.includes(k));
  const all = selected.length === available.length;
  const maximum = selected.reduce((n, k) => n + data.costs[k], 0);
  const responses =
    maximum + selected.reduce((n, k) => n + (data.extra_responses[k] ?? 0), 0);
  const completed =
    current?.items.filter((k) =>
      ["ok", "insufficient", "failed"].includes(current.results[k].status),
    ).length ?? 0;
  const problem = offline
    ? s("连接中断，正在重新连接。", "Connection lost. Reconnecting…")
    : config.busy && !running
      ? s("另有检测正在进行，请稍候。", "A test is already running.")
      : !config.ready
        ? config.reason === "monitor_paused"
          ? s(
              "请先开启后台监测并检查隐私设置。",
              "Enable monitoring and check privacy settings.",
            )
          : s("未找到官方 Codex CLI。", "Codex CLI is unavailable.")
        : !valid
          ? s(
              "请选择或输入订阅可用的 gpt- 型号。",
              "Choose a gpt- model on your subscription.",
            )
          : "";
  async function request(stop?: string) {
    if (block.current || (!stop && (problem || !selected.length || current)))
      return;
    block.current = true;
    generation.current++;
    send(true);
    failed(false);
    try {
      const v = await api<Snapshot>(
        "probes/station/" + (stop ? "stop" : "run"),
        "POST",
        stop
          ? { job_id: stop }
          : {
              request_id: crypto.randomUUID().replaceAll("-", ""),
              confirmed: true,
              model,
              items: selected,
            },
      );
      setData(v);
      show(stop ?? v.jobs[0]?.id);
      lost(false);
    } catch {
      failed(true);
    } finally {
      block.current = false;
      send(false);
    }
  }
  function scroll() {
    panel.current?.scrollIntoView({ block: "start" });
  }
  return (
    <div className="station" ref={panel}>
      <div className="st-grid">
        <aside className="st-aside">
          <div className="st-launch">
            <div className="st-row">
              <span>
                {current
                  ? s("检测型号", "Tested model")
                  : s("选择型号", "Target model")}
              </span>
              {current ? (
                <small>{status(s, current)}</small>
              ) : (
                <button
                  className="st-minor"
                  onClick={() => {
                    edit(!custom);
                    setDraft(undefined);
                  }}
                >
                  {custom
                    ? s("返回列表", "Use list")
                    : s("手动输入", "Enter ID")}
                </button>
              )}
            </div>
            {current ? (
              <strong className="st-model">{current.model}</strong>
            ) : custom ? (
              <input
                className="st-model"
                autoComplete="off"
                spellCheck={false}
                maxLength={54}
                placeholder="gpt-…"
                aria-label={s("输入型号", "Model ID")}
                value={draft ?? data.model ?? ""}
                onChange={(e) => setDraft(e.target.value)}
              />
            ) : (
              <select
                className="st-model"
                aria-label={s("选择型号", "Target model")}
                value={model}
                onChange={(e) => setDraft(e.target.value)}
              >
                {!model && (
                  <option value="">
                    {s("选择订阅可用的型号", "Choose a model")}
                  </option>
                )}
                {models.map((id) => (
                  <option value={id} key={id}>
                    {id}
                  </option>
                ))}
              </select>
            )}
            <Meter
              value={current ? completed : selected.length}
              total={current ? current.items.length : available.length}
              label={
                current ? s("已检测", "Checked") : s("已选项目", "Selected")
              }
              busy={!!running}
            />
            {current ? (
              <p>
                {current.calls} / {current.maximum} {s("轮", "turns")} ·{" "}
                {new Date(current.created_at).toLocaleString()}
              </p>
            ) : (
              <p className="st-estimate">
                {s("最多 ", "Up to ")}
                <b>{maximum}</b>
                {s(" 轮", maximum === 1 ? " turn" : " turns")}
                {responses !== maximum &&
                  s(
                    " · 含工具最多 " + responses + " 次响应",
                    " · " + responses + " responses incl. tools",
                  )}
              </p>
            )}
            {running ? (
              <button
                className="st-cta"
                disabled={sending}
                onClick={() => request(running.id)}
              >
                {s("停止体检", "Stop checkup")}
              </button>
            ) : current ? (
              <button
                className="st-cta"
                onClick={() => {
                  show(undefined);
                  scroll();
                }}
              >
                {s("返回选项", "Back to tests")}
              </button>
            ) : (
              <button
                className="st-cta"
                disabled={!!problem || !selected.length || sending}
                onClick={() => request()}
              >
                {sending
                  ? s("提交中…", "Submitting…")
                  : all
                    ? s("一键全检", "Run all checks")
                    : s("检测所选", "Run selected")}
                <span aria-hidden="true">→</span>
              </button>
            )}
            <p className="st-note">
              {running
                ? s(
                    "停止后不再发新题，已发请求仍会计量。",
                    "Stopping prevents new prompts. Sent requests still count.",
                  )
                : current
                  ? s("仅反映这次独立测试。", "Results apply to this run only.")
                  : s(
                      "消耗 Codex 订阅用量。只发合成题，不带聊天记录，不自动重试。",
                      "Uses your Codex subscription. Synthetic tasks only, no chat history or automatic retries.",
                    )}
            </p>
          </div>
          {(error || offline || (!current && problem)) && (
            <div role="alert" className="st-error">
              {error
                ? s(
                    "操作未确认，请先核对记录，避免重复发送。",
                    "Unconfirmed. Check history before retrying.",
                  )
                : problem}
            </div>
          )}
          <div className="st-row st-auto">
            <div>
              <b>{s("手动不限次", "Unlimited manual runs")}</b>
              <small>
                {config.auto
                  ? s("自动复测今日已用 ", "Auto retests today ") +
                    config.used +
                    " / " +
                    config.limit +
                    s(" 组", "")
                  : s("自动复测已关闭", "Auto retest off")}
              </small>
            </div>
            <a href="#checkup-queue">{s("设置", "Settings")} ↗</a>
          </div>
        </aside>
        <div className="st-list">
          {current ? (
            <Report job={current} />
          ) : (
            <>
              <div className="st-row">
                <h2>{s("检测项目", "Checks")}</h2>
                <button
                  className="st-text"
                  onClick={() => choose(all ? [] : null)}
                >
                  {all
                    ? s("清空选择", "Clear selection")
                    : s("全选", "Select all")}
                </button>
              </div>
              {keys.map((k) => {
                const disabled = reason(k);
                const checked = selected.includes(k);
                const [title, description, path] = names[k];
                return (
                  <div
                    className="st-check"
                    key={k}
                    data-disabled={!!disabled}
                    data-checked={checked}
                  >
                    <label>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!!disabled || sending}
                        aria-label={title}
                        onChange={() =>
                          choose(
                            checked
                              ? selected.filter((id) => id !== k)
                              : [...selected, k],
                          )
                        }
                      />
                      <svg
                        width="22"
                        height="22"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.6"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        aria-hidden="true"
                      >
                        <path d={path} />
                      </svg>
                      <span>
                        <b>{title}</b>
                        <small>{disabled || description}</small>
                      </span>
                      <em>
                        {disabled
                          ? "—"
                          : data.costs[k] +
                            s(" 轮", data.costs[k] === 1 ? " turn" : " turns")}
                      </em>
                    </label>
                    {!disabled && (
                      <button
                        className="st-only"
                        disabled={sending}
                        aria-label={s("只选", "Only ") + title}
                        onClick={() => choose([k])}
                      >
                        {s("只选", "Only")}
                      </button>
                    )}
                  </div>
                );
              })}
            </>
          )}
        </div>
      </div>
      {jobs.length > 0 && (
        <div className="st-history">
          <h2>{s("最近体检", "Recent checkups")}</h2>
          {jobs.map((j) => (
            <button
              key={j.id}
              disabled={!!running || current?.id === j.id}
              onClick={() => {
                show(j.id);
                scroll();
              }}
            >
              <time>{new Date(j.created_at).toLocaleString()}</time>
              <strong>{j.model}</strong>
              <span>
                {j.items.length}
                {s(" 项", j.items.length === 1 ? " test" : " tests")} ·{" "}
                {status(s, j)}
              </span>
              <span aria-hidden="true">↗</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
