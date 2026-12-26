import { useEffect, useRef, useState } from "react";
import type { LocalApi } from "./gray-lab";
import { useI18n } from "./i18n";
import { NumberHistory, type NumberComparison } from "./number-comparison";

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
        "比较三组数字的分布，看看最像哪款模型。",
        "Compare three number sequences with reference models.",
      ),
      "M4 18v-4m5 4V6m5 12V9m5 9V3M3 21h18",
    ],
    traceone: [
      "TraceOne",
      s(
        "比较模型对数字和品牌的偏好。",
        "Cross-check number and brand preferences.",
      ),
      "M15 5a7 7 0 1 0 0 14M9 5a7 7 0 1 1 0 14M12 7v10m-3-7 6 4m-6 0 6-4",
    ],
    continuity: [
      s("同名灰测", "Silent rollout"),
      s(
        "首次用 5 份答卷建立参照。以后测同一型号，看偏好有没有变化。",
        "Build a reference from five answers, then compare later runs on the same model.",
      ),
      "M3 12h4l3-8 4 16 3-8h4M3 5h2m14 14h2",
    ],
    tokenizer: [
      s("分词器", "Tokenizer"),
      s(
        "看模型如何拆分文字，判断它可能属于哪个系列。",
        "Check tokenizer families using input token counts.",
      ),
      "M8 5H4v14h4M16 5h4v14h-4M10 8v8m4-8v8",
    ],
    gray: [
      s("灰测知识", "Knowledge"),
      s(
        "不联网回答近期事件，再用常识题和陷阱题核对。",
        "Test recent knowledge with controls and false premises.",
      ),
      "M12 6Q8 3 3 5v14q5-2 9 1 4-3 9-1V5q-5-2-9 1v14",
    ],
    conversation: [
      s("多轮对话", "Conversation"),
      s(
        "连续对话三轮，看模型能否记住要求、纠正错误。",
        "Track context and corrections over three turns.",
      ),
      "M4 4h13v10H9l-5 4zM9 18h6l5 3V9",
    ],
    tools: [
      s("工具与恢复", "Tool recovery"),
      s(
        "模拟读取失败，看模型能否继续完成任务。",
        "Simulate a failed read and check later recovery.",
      ),
      "M7 6 3 12l4 6m10-12 4 6-4 6M14 4l-4 16",
    ],
    route: [
      s("路由稳定性", "Route stability"),
      s(
        "同一道题测三次，比较服务端回报的型号和回答差异。",
        "Repeat a task in three sessions and compare receipts.",
      ),
      "M3 6h3c6 0 6 12 12 12h3m-3-3 3 3-3 3M3 18h3c2 0 3-1 4-3m4-6c1-2 2-3 4-3h3m-3-3 3 3-3 3",
    ],
  };
}
type Key = keyof ReturnType<typeof checks>;
type ReportKey = Key | "pair"; // Retained only for reading earlier reports.
type FixedReport = {
  status?: "baseline" | "collecting" | "stable" | "changed" | "insufficient";
  risk?: "repeated" | "distribution" | "isolated" | null;
  baseline_at?: string | null;
  baseline?: number;
  recent?: number;
  shifted?: number;
  collected?: number;
};
type Evidence = {
  contrast?: { model: string; only_here: string[]; only_there: string[] };
  ranking?: { model: string; share: number | null }[];
  stable_lead?: boolean;
  repeated_sequence?: boolean;
  leader?: string;
  share?: number | null;
  label?: string;
  partial?: boolean;
  evidence?: "typical" | "ambiguous" | "atypical" | "incomplete";
  weak?: boolean;
  weak_turns?: number;
  unstable?: boolean;
  support?: number;
  groups?: Record<string, { correct: number; total: number }>;
  verdict?: string;
  family?: string;
  match?: boolean | null;
  reported?: string[];
  receipts?: number;
  receipt_total?: number;
  mismatches?: number;
  changed?: boolean | null;
  divergence?: number | null;
  recovered?: boolean | null;
  responses?: number;
  scored?: number;
  turns?: number;
} & Omit<FixedReport, "status"> & { status?: string };
type Result = {
  unlisted?: boolean;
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
  number_comparison?: NumberComparison;
  id: string;
  created_at: string;
  model: string;
  items: ReportKey[];
  status:
    "complete" | "partial" | "failed" | "cancelled" | "scheduled" | "running";
  calls: number;
  maximum: number;
  maximum_responses: number;
  results: Record<ReportKey, Result>;
  verdict?: {
    status: "supported" | "single" | "conflict" | "insufficient";
    model: string | null;
    summary: string;
    summary_en: string;
    candidate?: string | null;
    candidate_source?: string;
  };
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
  continuity?: Record<string, FixedReport>;
  extra_responses: Partial<Record<Key, number>>;
  trace_models: string[];
  marked_models?: string[];
  gray_models: string[];
  gray_generic: boolean;
  jobs: Job[];
};
const textChecks = new Set<ReportKey>([
  "conversation",
  "tools",
  "route",
  "pair",
]);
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
          <g transform="rotate(-90)" strokeWidth="5">
            <circle
              className="st-progress"
              r="74"
              pathLength="100"
              stroke="currentColor"
              strokeDasharray="100"
              strokeDashoffset={total ? 100 * (1 - value / total) : 100}
            />
            {/* Fixed gaps let a single arc sweep smoothly across multiple items. */}
            {total > 0 && (
              <circle
                r="74"
                pathLength="100"
                stroke="#383743"
                strokeDasharray={"1 " + (100 / total - 1)}
                strokeDashoffset="0.5"
              />
            )}
          </g>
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
function localDate(s: Say, at: string, clock = false) {
  return new Date(at).toLocaleString(s("zh-CN", "en-US"), {
    dateStyle: "medium",
    timeStyle: clock ? "short" : undefined,
  });
}
function recentStatus(s: Say, j: Job) {
  const d = j.results.continuity?.data;
  if (j.status !== "complete" || !d) return status(s, j);
  if (d.status === "baseline") return s("参照已建立", "Reference saved");
  if (d.status === "stable") return s("未见变化", "No clear change");
  if (d.status === "changed")
    return d.risk === "isolated"
      ? s("单次异常", "Single outlier")
      : s("疑似变化", "Possible change");
  return status(s, j);
}
function describe(s: Say, k: ReportKey, r: Result) {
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
  if (k === "continuity") {
    if (d.status === "baseline")
      return s(
        "参照已建立，" + d.baseline + " 份有效。下次检测将与本次比较。",
        "Reference saved with " +
          d.baseline +
          " valid samples. Run again to compare.",
      );
    if (d.status === "insufficient")
      return s(
        "可比答卷不足。每组至少需要 4 份有效答卷。",
        "At least four comparable answers are required per group.",
      );
    if (d.status === "stable")
      bits.push(s("未发现明显变化", "No clear change detected"));
    if (d.risk === "repeated")
      bits.push(
        s(
          d.shifted + " 份答卷同时偏向另一种指纹，建议复测",
          d.shifted +
            " answers shifted to the same alternative. Retest to check.",
        ),
      );
    if (d.risk === "isolated")
      bits.push(
        s(
          "有一份答卷明显偏离，可能是随机波动",
          "One outlier may reflect random variation.",
        ),
      );
    if (d.risk === "distribution")
      bits.push(
        s(
          "整组数字和品牌偏好有变化，建议复测",
          "Number and brand preferences shifted. Retest to check.",
        ),
      );
    if (d.baseline_at)
      bits.push(
        s("参照 ", "Reference ") +
          localDate(s, d.baseline_at, true) +
          " · " +
          s("有效答卷 ", "Valid answers ") +
          d.baseline +
          " → " +
          d.recent,
      );
    return bits.join(" · ");
  }
  const text = textChecks.has(k);
  const closest =
    k === "digital"
      ? d.ranking?.[0]?.model
      : k === "traceone"
        ? d.label
        : text
          ? d.leader
          : null;
  if (closest && r.status === "ok") {
    bits.push(
      s("最像 ", "Top match ") +
        closest +
        fmt(k === "digital" ? d.ranking?.[0]?.share : d.share),
    );
    if (text && d.support != null && d.scored)
      bits.push(
        d.support + "/" + d.scored + s(" 轮排第一", " turns ranked it first"),
      );
    if (k === "digital" && d.repeated_sequence)
      bits.push(s("检测到重复数字序列", "Repeated number sequences"));
    else if (k === "digital" && d.stable_lead === false)
      bits.push(
        s("逐题剔除后首选不稳定", "Unstable under leave-one-out checks"),
      );
  }
  if (k === "traceone" && d.partial)
    bits.push(
      s("答卷不完整，参考范围有限", "Partial answer, limited reference set"),
    );
  if (k === "traceone" && d.evidence === "atypical")
    bits.push(s("偏好与该型号的样本差异较大", "Atypical for this model"));
  if (k === "traceone" && d.evidence === "ambiguous")
    bits.push(
      s("多款模型有相似偏好", "Several models share these preferences"),
    );
  if (text && d.unstable)
    bits.push(
      s(
        "去掉其中一轮，首位会变化或并列",
        "Dropping one turn changes or ties the lead",
      ),
    );
  if (text && d.weak_turns)
    bits.push(
      d.weak_turns +
        s(
          " 轮难以区分",
          d.weak_turns === 1 ? " ambiguous turn" : " ambiguous turns",
        ),
    );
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
    const pair = d.contrast;
    if (pair) {
      bits.push(
        s("同题对照（按所选型号）", "Same set, selected ID ") + pair.model,
      );
      bits.push(
        s("仅本次答对 ", "This run only ") + (pair.only_here.join(", ") || "0"),
      );
      bits.push(
        s("仅对方答对 ", "Other run only ") +
          (pair.only_there.join(", ") || "0"),
      );
    }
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
      bits.push(
        s("三次回答的指纹差异 ", "Fingerprint variation across runs ") +
          d.divergence.toFixed(3) +
          s("（越接近 0 越相似）", " (closer to 0 means more similar)"),
      );
  }
  if (k === "tools" && d.recovered != null)
    bits.push(
      d.recovered ? s("已恢复", "Recovered") : s("未恢复", "No recovery"),
    );
  if (text && d.reported?.length)
    bits.push(s("回执 ", "Reported ") + d.reported.join(", "));
  if (text && d.receipts === 0) bits.push(s("未捕获回执", "No receipt"));
  else if (text && d.receipts && d.turns && d.receipts < d.turns)
    bits.push(
      s("只收到 ", "Captured ") +
        d.receipts +
        "/" +
        d.turns +
        s(" 份回执", " receipts"),
    );
  if (text && d.mismatches)
    bits.push(
      s(
        d.mismatches + " 次回执与所选型号不符",
        d.mismatches + " mismatched receipts",
      ),
    );
  if (d.responses && d.responses > r.calls)
    bits.push(
      s(
        "共 " + d.responses + " 次响应（含工具调用）",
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
function ReceiptSummary({ job }: { job: Job }) {
  const s = useText();
  // Only a captured final response can be compared. Tool calls, missed
  // receipts and classifier predictions must never change this denominator.
  let turns = 0,
    receipts = 0,
    mismatches = 0;
  for (const key of job.items) {
    if (!textChecks.has(key)) continue;
    const { data, calls } = job.results[key];
    turns += data?.turns ?? calls;
    if (data?.receipts && data.mismatches != null) {
      receipts += data.receipts;
      mismatches += data.mismatches;
    }
  }
  const missing = turns - receipts;
  const count = (mismatches || receipts) + "/" + receipts;
  return (
    <div className="st-verdict" data-warn={mismatches > 0}>
      <b>{s("文本测试回执", "Text test receipts")}</b>
      <div>
        <strong>
          {!receipts
            ? turns
              ? s("未捕获可核对的回执", "No comparable receipts captured")
              : s("本次没有可核对的轮次", "No eligible turns in this run")
            : count +
              (mismatches
                ? s(" 份与所选型号不符", " differ from the selected model")
                : s(" 份与所选型号一致", " match the selected model"))}
        </strong>
        <p>
          {s("所选型号 ", "Selected ")}
          {job.model}
          {" · " +
            job.items
              .filter((key) => textChecks.has(key))
              .map((key) =>
                key === "pair"
                  ? s("历史对比", "Legacy comparison")
                  : checks(s)[key][0],
              )
              .join(" / ")}
          {missing > 0 &&
            s(
              " · 另有 " + missing + " 轮未核对",
              " · " + missing + " unchecked turns",
            )}
          {mismatches > 0 &&
            s(
              " · 建议单独复测回执不符的项目",
              " · Repeat the affected tests separately",
            )}
        </p>
      </div>
    </div>
  );
}
function Report({ job }: { job: Job }) {
  const s = useText();
  const v = job.verdict;
  const names = checks(s);
  const probes = job.items.filter((k) => k === "digital" || k === "traceone");
  const different =
    v?.status === "supported" &&
    !!v.model &&
    v.model.toLowerCase() !== job.model.toLowerCase();
  const labels = {
    pending: s("待测", "Queued"),
    running: s("检测中", "Running"),
    failed: s("失败", "Failed"),
    insufficient: s("证据不足", "Inconclusive"),
    unsupported: s("不适用", "Skipped"),
    cancelled: s("已停止", "Stopped"),
    ok: s("已测", "Done"),
  };
  const groups = active(job)
    ? [{ title: "", note: "", items: job.items }]
    : [
        {
          title: s("同名变化", "Changes over time"),
          note: s(
            "版本、路由和随机波动都可能影响结果。",
            "Version, routing and random variation can all affect the result.",
          ),
          items: job.items.filter((k) => k === "continuity"),
        },
        {
          title: s("专用指纹", "Fingerprint probes"),
          note: s(
            "百分比表示库内相似程度，不代表准确率。",
            "Scores show relative similarity, not accuracy.",
          ),
          items: job.items.filter((k) => k === "digital" || k === "traceone"),
        },
        {
          title: s("文本特征", "Text patterns"),
          note: s(
            "只比较回答风格，不参与型号判断。",
            "Style comparisons are excluded from the verdict.",
          ),
          items: job.items.filter((k) => textChecks.has(k)),
        },
        {
          title: s("辅助检查", "Additional checks"),
          note: s(
            "仅凭分词或知识无法确认型号。",
            "Tokenizer and knowledge cannot identify a model alone.",
          ),
          items: job.items.filter((k) => k === "gray" || k === "tokenizer"),
        },
      ];
  return (
    <>
      <div className="st-row">
        <h2>{s("体检报告", "Report")}</h2>
        <small role="status">
          {status(s, job)} · {job.calls}/{job.maximum} {s("轮", "turns")}
        </small>
      </div>
      {!active(job) && probes.length > 0 && (
        <div
          className="st-assessment"
          data-state={v?.status}
          data-different={different}
        >
          <dl className="st-comparison">
            <div>
              <dt>{s("本次选择", "Selected model")}</dt>
              <dd>{job.model}</dd>
            </div>
            <div>
              <dt>{s("专用题回执", "Probe receipts")}</dt>
              {probes.map((k) => {
                const { data, calls } = job.results[k];
                const total = data?.receipt_total;
                const count = data?.receipts;
                const captured =
                  count && data?.reported?.length
                    ? data.reported.join(", ")
                    : null;
                return (
                  <dd key={k} data-warn={!!data?.mismatches}>
                    <small>
                      {names[k][0]}
                      {total != null &&
                        total > 0 &&
                        count != null &&
                        " · " + count + "/" + total}
                    </small>
                    {captured ??
                      (!calls
                        ? s("未运行", "Not run")
                        : count === 0
                          ? s("未捕获回执", "No receipt captured")
                          : s("未记录回执", "No receipt on record"))}
                    {!!data?.mismatches && (
                      <small>
                        {s(
                          data.mismatches + " 份与所选不符",
                          data.mismatches + " differ from selection",
                        )}
                      </small>
                    )}
                  </dd>
                );
              })}
            </div>
            <div>
              <dt>{s("专用指纹", "Probe verdict")}</dt>
              <dd>
                <strong>
                  {!v
                    ? s("未记录判断", "No verdict on record")
                    : v.status === "conflict"
                      ? s("结果有冲突", "Conflicting results")
                      : v.status === "insufficient"
                        ? s("暂时无法判断", "Inconclusive")
                        : (v.status === "single"
                            ? s("单项线索 · ", "One clue · ")
                            : s("最像 ", "Best match ")) + v.model}
                </strong>
                {different && (
                  <small>
                    {s(
                      "两项指纹都指向其他型号",
                      "Both probes point to a different model",
                    )}
                  </small>
                )}
              </dd>
            </div>
          </dl>
          <div>
            <p>
              {s(
                "回执不参与指纹判断。",
                "Receipts do not affect the fingerprint verdict. ",
              )}
              {v && s(v.summary, v.summary_en)}
            </p>
            <NumberHistory value={job.number_comparison} />
            {v && !v.model && v.candidate && (
              <p>
                {(v.candidate_source === "digital"
                  ? s("数字指纹库首选 ", "Number reference leader ")
                  : s("单项首选 ", "Single-test leader ")) +
                  v.candidate +
                  s("，仅供参考", " (unconfirmed)")}
              </p>
            )}
          </div>
        </div>
      )}
      {!active(job) && job.items.some((k) => textChecks.has(k)) && (
        <ReceiptSummary job={job} />
      )}
      {groups
        .filter((group) => group.items.length)
        .map(({ title, note, items }) => (
          <div className="st-group" key={title}>
            {title && (
              <div className="st-group-heading">
                <h3>{title}</h3>
                <small>{note}</small>
              </div>
            )}
            {items.map((k) => {
              const r = job.results[k];
              const description = describe(s, k, r);
              const mismatch = !!r.data?.mismatches || r.data?.changed;
              const family = r.data?.match === false;
              const weak = textChecks.has(k) && r.data?.weak;
              const drift = k === "continuity" && r.data?.status === "changed";
              const warn = mismatch || family || drift;
              return (
                <div
                  className="st-result"
                  key={k}
                  data-state={warn ? "discrepancy" : weak ? "weak" : r.status}
                >
                  <div className="st-row">
                    <strong>
                      {k === "pair"
                        ? s(
                            "6.2 双模型辨别（历史）",
                            "6.2 head-to-head (legacy)",
                          )
                        : names[k][0]}
                    </strong>
                    <small>
                      {r.calls} {s("轮", r.calls === 1 ? "turn" : "turns")} ·{" "}
                      {drift
                        ? r.data?.risk === "isolated"
                          ? s("单次异常", "Single outlier")
                          : s("疑似变化", "Possible change")
                        : mismatch
                          ? s("回执有差异", "Receipt discrepancy")
                          : family
                            ? s("分词不符", "Tokenizer mismatch")
                            : weak && r.status === "ok"
                              ? s("难以区分", "Ambiguous")
                              : labels[r.status]}
                    </small>
                  </div>
                  {description && <p>{description}</p>}
                </div>
              );
            })}
          </div>
        ))}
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
            <button
              onClick={() => {
                lost(false);
                refresh((n) => n + 1);
              }}
            >
              {s("刷新", "Refresh")}
            </button>
          </>
        ) : (
          s("正在检查本机环境…", "Checking local setup…")
        )}
      </div>
    );
  const { config, jobs } = data;
  const keys = (Object.keys(names) as Key[]).filter(
    (k) => k !== "continuity" || k in data.costs,
  );
  const running = jobs.find(active);
  const current = running ?? jobs.find((j) => j.id === focus);
  const model = (draft ?? data.model ?? "").trim();
  const valid = /^gpt-[0-9][a-zA-Z0-9._-]{0,49}$/.test(model);
  const models = Array.from(
    new Set(
      [
        data.model,
        ...(data.marked_models ?? []),
        ...data.gray_models,
        ...data.trace_models,
        ...Object.keys(data.continuity ?? {}),
      ].filter((m): m is string => !!m),
    ),
  );
  const unlisted =
    data.marked_models?.includes(model) && !data.trace_models.includes(model);
  const reason = (k: Key) => {
    if (k === "continuity" && !data.trace_models.length)
      return s("固定题库暂不可用。", "Fixed test unavailable.");
    if (
      k === "traceone" &&
      !data.trace_models.includes(model) &&
      !(unlisted && data.trace_models.length)
    )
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
  const shared =
    selected.includes("traceone") && selected.includes("continuity");
  const fixed = data.continuity?.[model];
  const maximum =
    selected.reduce((n, k) => n + data.costs[k], 0) - Number(shared);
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
              "当前服务仍要求开启监控。请重启星鉴以加载新版体检站。",
              "This service still requires monitoring. Restart Startrace to load the updated checkups.",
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
      // A missing response is not proof of rejection. Hold new runs until
      // the next read-only status refresh, never repeat the POST.
      lost(true);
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
                  disabled={sending}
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
                disabled={sending}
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
                disabled={sending}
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
                    {data.marked_models?.includes(id)
                      ? s("（灰测）", " (rollout)")
                      : ""}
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
              busy={running?.status === "running"}
            />
            {current ? (
              <p>
                {current.calls} / {current.maximum} {s("轮", "turns")} ·{" "}
                {localDate(s, current.created_at, true)}
              </p>
            ) : (
              <p className="st-estimate">
                {s("最多 ", "Up to ")}
                <b>{maximum}</b>
                {s(" 轮", maximum === 1 ? " turn" : " turns")}
                {responses !== maximum &&
                  s(
                    " · 最多 " + responses + " 次响应（含工具调用）",
                    " · " + responses + " responses incl. tools",
                  )}
              </p>
            )}
            {running ? (
              <button
                className="st-cta"
                disabled={sending}
                aria-busy={sending}
                onClick={() => request(running.id)}
              >
                {sending
                  ? s("正在停止…", "Stopping…")
                  : s("停止体检", "Stop checkup")}
              </button>
            ) : current ? (
              <button
                className="st-cta"
                onClick={() => {
                  show(undefined);
                  failed(false);
                  scroll();
                }}
              >
                {s("返回选项", "Back to tests")}
              </button>
            ) : (
              <button
                className="st-cta"
                disabled={!!problem || !selected.length || sending}
                aria-busy={sending}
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
                    "停止后，已发送的请求仍计入订阅用量。",
                    "Requests already sent still count toward your subscription.",
                  )
                : current
                  ? s(
                      "体检结果无法确认之前的回复由哪款模型生成。",
                      "This check cannot identify which model wrote an earlier reply.",
                    )
                  : !selected.length
                    ? s(
                        "先勾选要检测的项目，再开始体检。",
                        "Select one or more checks to start.",
                      )
                    : s(
                        "体检会使用 Codex 订阅额度。只发送测试题，不发送聊天记录。",
                        "Uses your Codex subscription. Only test prompts are sent. Your chats stay private.",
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
              <b>{s("自动复测", "Automatic retests")}</b>
              <small>
                {config.auto
                  ? s("今日已用 ", "Today ") +
                    config.used +
                    " / " +
                    config.limit +
                    s(" 组", "")
                  : s("已关闭", "Off")}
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
                  disabled={sending || !available.length}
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
                const cost =
                  data.costs[k] - Number(k === "continuity" && shared);
                const fixedHint = fixed?.baseline_at
                  ? s(
                      "与 " + localDate(s, fixed.baseline_at) + " 的参照比较。",
                      "Compare against " +
                        localDate(s, fixed.baseline_at) +
                        ".",
                    )
                  : description;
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
                        <small>
                          {disabled ||
                            (k === "continuity"
                              ? fixedHint +
                                (shared
                                  ? s(
                                      "与 TraceOne 共用 1 轮。",
                                      " Shares one turn with TraceOne.",
                                    )
                                  : "")
                              : k === "traceone" && unlisted
                                ? s(
                                    "灰测型号尚未入库，仅与已知型号比较。",
                                    "Unlisted rollout. Compare to known models only.",
                                  )
                                : description)}
                        </small>
                      </span>
                      <em>
                        {disabled
                          ? "—"
                          : cost + s(" 轮", cost === 1 ? " turn" : " turns")}
                      </em>
                    </label>
                    {!disabled && (
                      <button
                        className="st-only"
                        disabled={sending || (checked && selected.length === 1)}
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
              disabled={sending || !!running || current?.id === j.id}
              onClick={() => {
                show(j.id);
                failed(false);
                scroll();
              }}
            >
              <time>{localDate(s, j.created_at, true)}</time>
              <strong>{j.model}</strong>
              <span>
                {j.items.length}
                {s(" 项", j.items.length === 1 ? " test" : " tests")} ·{" "}
                {recentStatus(s, j)}
              </span>
              <span aria-hidden="true">↗</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
