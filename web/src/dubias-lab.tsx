import { useEffect, useRef, useState } from "react";
import type { LocalApi } from "./gray-lab";
import { useI18n } from "./i18n";
import { NumberHistory, type NumberComparison } from "./number-comparison";
import { Glyph } from "./reply-match";
import { WebProbe } from "./web-probe";

const reasons = {
  new_fingerprint: "新后端指纹",
  repeated_mismatch: "型号连续不符",
  fingerprint_mismatch: "行为指纹连续偏离",
  text_screen: "回复特征异常 · 数字复测",
  manual: "手动发起",
} as const;
const states = {
  queued: "待复测",
  scheduled: "已排期",
  running: "复测中",
  complete: "复测完成",
  partial: "部分完成",
  failed: "复测失败",
  cancelled: "已取消",
} as const;
const receipts = {
  restart: "回执入口已配置。请从托盘完全退出 Codex，再用原图标打开。",
  listening: "正在监听 Codex 回执",
  unattached: "未接入回执。可在星鉴安装目录运行 Codex-Receipts.cmd。",
  repair: "回执入口需修复。请运行 Codex-Receipts.cmd 撤销后重新设置。",
} as const;
const tokenizerIssues = {
  baseline_drift: "前后对照未通过，分词器暂不能确认。",
  invalid_count: "未取得有效的输入 token 数，无法核对分词器。",
  no_input_signal: "不同题目的输入 token 数没有变化，无法核对分词器。",
  budget_too_small: "可用请求次数太少，无法核对分词器。",
  too_few_probes: "有效对照太少，无法核对分词器。",
} as const;
const issues = {
  bank_unavailable: "未找到可用的 Dubias 参考库。",
  cli_unavailable: "未找到可用的官方 Codex CLI，请检查安装与登录状态。",
  monitor_paused: "后台监测暂停，请检查监控和隐私设置。",
  interrupted: "上次复测中断。",
  cli_failed: "CLI 请求失败，请检查型号、登录状态和订阅额度。",
  invalid_response: "未收到可解析的回答。",
  timeout: "复测超时。",
  budget: "今日自动复测已达上限。",
  policy: "当前授权或采集设置不允许发送请求。",
  unavailable: "暂时无法发起请求。",
  insufficient: "有效样本不足。",
  inconsistent: "多次请求的回执不一致，无法合并判断。",
} as const;

type Bank = {
  version: string;
  revision: string;
  models: string[];
  reference_count: number;
  tokenizer_classes: number;
};
type Config = {
  screening?: boolean;
  screen_checks?: boolean;
  screen_activity?: {
    checked: number;
    limited: number;
    unsupported: number;
    busy: number;
  };
  busy?: boolean;
  digital?: boolean;
  tokenizer?: boolean;
  traceone?: boolean;
  auto: boolean;
  limit: number;
  enabled: boolean;
  remaining: number;
  used: number;
  channel: "codex_cli";
  ready: boolean;
  receipt: keyof typeof receipts | null;
  reason: keyof typeof issues | null;
};
type Challenge = {
  ticket: string;
  questions: { prompt: string; count: number }[];
};
export type Digital = {
  status: "ok" | "insufficient" | "atypical";
  stable_lead?: boolean;
  repeated_sequence?: boolean;
  ranking: { model: string; score: number; share: number | null }[];
  valid: number;
  counts: number[];
};
type Job = {
  screen_result?: "matched" | "mismatch" | "inconclusive";
  screen_method?: "sudden" | "repeated";
  number_comparison?: NumberComparison;
  traceone?: TraceResult;
  stability?: Stability;
  id: string;
  model: string;
  reason: keyof typeof reasons;
  created_at: string;
  status: keyof typeof states;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  digital: Digital | null;
  tokenizer: {
    status: "ok" | "insufficient" | "unknown";
    reason?: keyof typeof tokenizerIssues | null;
    family: string | null;
    calls: number;
    match: boolean | null;
  } | null;
  error: keyof typeof issues | null;
  fingerprint: string | null;
  reply_id: string | null;
};
type BackendHistory = {
  receipts: number;
  with_id: number;
  conflicts: number;
  unassigned: number;
  changes: number;
  events: {
    reply_id: string;
    at: string;
    request: string;
    model: string;
    kind: "first" | "change" | "return";
    before: string | null;
    after: string;
  }[];
};
export type Probes = {
  traceone?: TraceBank | null;
  bank: Bank | null;
  config: Config;
  jobs: Job[];
  backend_history?: BackendHistory | null;
};
type Mode = "knowledge" | "digits" | "queue";

type TraceBank = { revision: string; prompt: string; models: string[] };
type TraceResult = {
  status: "ok" | "invalid" | "unknown" | "unavailable" | "unsupported";
  label?: string | null;
  used?: number;
  partial?: boolean;
};
type Stability = {
  groups?: number;
  js_bits?: number;
  tail?: number;
  tokenizer_changed: boolean | null;
};
function TraceOutcome({ result }: { result: TraceResult }) {
  const { t } = useI18n();
  return (
    <div role="status" className="probe-tokenizer">
      <h3>TraceOne · {t("数字与品牌")}</h3>
      {result.status === "ok" && result.label ? (
        <>
          <strong>{result.label}</strong>
          <p>
            {t("有效数字 {n}/48", { n: result.used ?? 0 })}
            {result.partial && " · " + t("缺一项，按其余选择比对")}
          </p>
        </>
      ) : (
        <p className="probe-warning">
          {result.status === "invalid"
            ? t("无法解析答卷，请检查 48 对数字与品牌的格式。")
            : result.status === "unsupported"
              ? t("该型号不在 TraceOne 参考库中，本次跳过。")
              : result.status === "unavailable"
                ? t("TraceOne 参考库不可用。")
                : t("证据不足，未匹配到已知型号。")}
        </p>
      )}
      <p>{t("结果仅适用于这份独立答卷，不代表之前回复的型号。")}</p>
    </div>
  );
}

function StabilityCheck({ value }: { value: Stability }) {
  const { t, locale } = useI18n();
  if (value.groups == null && value.tokenizer_changed == null) return null;
  return (
    <div className="probe-tokenizer">
      <h3>{t("跨次对照")}</h3>
      {value.js_bits != null && value.tail != null ? (
        <>
          <p>
            {t("前后各 5 组的数字分布差异 {v} bit，置换尾部比例 {p}。", {
              v: value.js_bits.toLocaleString(locale, {
                maximumFractionDigits: 3,
              }),
              p: value.tail.toLocaleString(locale, {
                style: "percent",
                maximumFractionDigits: 1,
              }),
            })}
          </p>
          <p>
            {t(
              "差异越大、尾部比例越小，变化越明显。仅供复核，不能单独确认换模。",
            )}
          </p>
        </>
      ) : (
        value.groups != null && (
          <p>
            {t("同型号、同版本已积累 {n}/10 组数字结果。", { n: value.groups })}
          </p>
        )
      )}
      {value.tokenizer_changed != null && (
        <p className={value.tokenizer_changed ? "probe-warning" : ""}>
          {value.tokenizer_changed
            ? t("分词器与上次有效识别不同。")
            : t("分词器与上次有效识别一致。")}
        </p>
      )}
    </div>
  );
}

function TracePanel({ api, bank }: { api: LocalApi; bank: TraceBank }) {
  const { t } = useI18n();
  const [answer, setAnswer] = useState("");
  const [result, setResult] = useState<TraceResult>();
  const [copy, setCopy] = useState<"copied" | "failed">();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const prompt = useRef<HTMLTextAreaElement>(null);
  const compared = result?.status === "ok" && !!result.label;
  useEffect(() => {
    if (copy !== "copied") return;
    const timer = window.setTimeout(() => setCopy(undefined), 2300);
    return () => clearTimeout(timer);
  }, [copy]);
  async function copyPrompt() {
    try {
      await navigator.clipboard.writeText(bank.prompt);
      setCopy("copied");
    } catch {
      prompt.current?.focus();
      prompt.current?.select();
      setCopy("failed");
    }
  }
  async function score() {
    if (!answer.trim() || pending) return;
    setFailed(false);
    setPending(true);
    try {
      setResult(
        await api<TraceResult>("probes/traceone/score", "POST", { answer }),
      );
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  }
  return (
    <details className="probe-trace">
      <summary>
        <strong>TraceOne</strong> ·{" "}
        {t("一题 48 对，离线比对 {n} 款型号", { n: bank.models.length })}
      </summary>
      <p>
        {t(
          "在独立的 Codex Low 对话中粘贴题面，关闭工具和搜索。只把返回的 JSON 数组贴到下方。",
        )}
      </p>
      <div className="probe-body">
        <div>
          <div className="lab-row">
            <label htmlFor="trace-prompt">{t("固定题面")}</label>
            <button type="button" onClick={copyPrompt} aria-live="polite">
              <Glyph name={copy === "copied" ? "check" : "copy"} size={15} />
              {copy === "copied" ? t("已复制题面") : t("复制题面")}
            </button>
          </div>
          <textarea
            ref={prompt}
            id="trace-prompt"
            rows={4}
            value={bank.prompt}
            readOnly
            onFocus={(e) => e.target.select()}
          />
          {copy === "failed" && (
            <p role="alert">{t("剪贴板不可用。请手动复制下方题面。")}</p>
          )}
          <label htmlFor="trace-response">{t("数字与品牌答卷")}</label>
          <textarea
            id="trace-response"
            rows={4}
            value={answer}
            disabled={pending}
            spellCheck={false}
            autoComplete="off"
            maxLength={32000}
            onChange={(e) => {
              setAnswer(e.target.value);
              setFailed(false);
              setResult(undefined);
            }}
          />
          <div className="lab-row">
            <button
              className="primary"
              type="button"
              disabled={!answer.trim() || pending || compared}
              aria-busy={pending}
              onClick={score}
            >
              {pending
                ? t("核对中…")
                : compared
                  ? t("已完成比对")
                  : t("本机比对 TraceOne")}
            </button>
            <button
              type="button"
              className="probe-text"
              disabled={!answer || pending}
              onClick={() => {
                setAnswer("");
                setResult(undefined);
                setFailed(false);
              }}
            >
              {t("清空答卷")}
            </button>
          </div>
          {failed && (
            <p role="alert">{t("本机比对失败，请检查参考库和星鉴服务。")}</p>
          )}
        </div>
        <div>
          {result ? (
            <TraceOutcome result={result} />
          ) : (
            <>
              <h3>{t("参考型号")}</h3>
              <p className="probe-coverage">{bank.models.join(" · ")}</p>
            </>
          )}
          <p>
            {t("比对过程不发题、不保存答卷。自行向模型发题会消耗该渠道额度。")}
          </p>
        </div>
      </div>
    </details>
  );
}

function Ranking({ result }: { result: Digital }) {
  const { t, locale } = useI18n();
  const ranked = result.status !== "atypical" && result.ranking.length > 0;
  const calibrated =
    result.status === "ok" &&
    result.valid === 3 &&
    result.ranking.every(
      ({ share }) => typeof share === "number" && share >= 0 && share <= 1,
    );
  return (
    <div className="probe-ranking">
      <div className="lab-row">
        <h3>{t("数字指纹")}</h3>
        <small>
          {t(result.repeated_sequence ? "已解析 {n}/3" : "有效回答 {n}/3", {
            n: result.valid,
          })}
        </small>
      </div>
      {calibrated && result.repeated_sequence ? (
        <p role="status">
          {t("检测到重复数字序列。请核对三份答卷，以下排名仅供参考。")}
        </p>
      ) : calibrated && result.stable_lead === false && (
        <p role="status">{t("逐题剔除后，首选不稳定。以下排名仅供参考。")}</p>
      )}
      {ranked && (
        <ol>
          {result.ranking.slice(0, 3).map(({ model, share }, i) => (
            <li key={model}>
              <div>
                <span>{i + 1}</span>
                <strong>{model}</strong>
                {calibrated && (
                  <b>
                    {share!.toLocaleString(locale, {
                      style: "percent",
                      maximumFractionDigits: 1,
                    })}
                  </b>
                )}
              </div>
              {calibrated && (
                <progress max={1} value={share!} aria-label={model} />
              )}
            </li>
          ))}
        </ol>
      )}
      <p>
        {result.status === "atypical"
          ? t("数列特征异常，无法给出可靠排名。")
          : !ranked
            ? t("有效样本不足。")
            : !calibrated
              ? t("仅显示参考排名，暂无可用的库内占比。")
              : t("百分比只在库内候选间分配。未收录的型号也可能与首选相似。")}
      </p>
    </div>
  );
}

function NumberChallenge({ api }: { api: LocalApi }) {
  const { t } = useI18n();
  const [challenge, setChallenge] = useState<Challenge>();
  const [answers, setAnswers] = useState(["", "", ""]);
  const [result, setResult] = useState<Digital>();
  const [working, setWorking] = useState<"load" | "score">();
  const pending = !!working;
  const [round, nextRound] = useState(0);
  const [failure, setFailure] = useState<"load" | "score" | null>(null);
  const [copied, setCopied] = useState<number>();
  const [blocked, setBlocked] = useState<number>();
  const panel = useRef<HTMLDivElement>(null);
  const text = useRef<(HTMLTextAreaElement | null)[]>([]);
  const details = useRef<(HTMLDetailsElement | null)[]>([]);
  const filled = answers.filter((s) => s.trim()).length;

  useEffect(() => {
    let live = true;
    setFailure(null);
    api<Challenge>("probes/challenges", "POST", {})
      .then((q) => {
        if (!q.ticket || q.questions.length !== 3) throw Error();
        if (live) {
          setAnswers(["", "", ""]);
          setChallenge(q);
          setResult(undefined);
          setCopied(undefined);
          setBlocked(undefined);
          setWorking(undefined);
        }
      })
      .catch(() => {
        if (live) {
          setFailure("load");
          setWorking(undefined);
        }
      });
    return () => {
      live = false;
    };
  }, [api, round]);
  useEffect(() => {
    if (copied === undefined) return;
    const timer = window.setTimeout(() => setCopied(undefined), 2300);
    return () => clearTimeout(timer);
  }, [copied]);

  async function copy(prompt: string, index: number) {
    setBlocked(undefined);
    try {
      await navigator.clipboard.writeText(prompt);
      setCopied(index);
    } catch {
      setCopied(undefined);
      setBlocked(index);
      const row = details.current[index];
      if (row) row.open = true;
      text.current[index]?.select();
    }
  }
  function reset() {
    if (pending) return;
    if (filled && !window.confirm(t("换题会清空这三组回答。确认换题吗？")))
      return;
    setWorking("load");
    nextRound((n) => n + 1);
  }
  async function score() {
    if (!challenge || filled !== 3 || pending || result) return;
    setFailure(null);
    setWorking("score");
    try {
      setResult(
        await api<Digital>("probes/score", "POST", {
          ticket: challenge.ticket,
          answers,
        }),
      );
      panel.current?.focus();
    } catch {
      setFailure("score");
    } finally {
      setWorking(undefined);
    }
  }
  if (!challenge)
    return failure ? (
      <div role="alert" className="lab-retry">
        {t("数字题生成失败。")} <button onClick={reset}>{t("刷新")}</button>
      </div>
    ) : (
      <p role="status">{t("正在生成数字题…")}</p>
    );
  return (
    <div className="probe-body">
      <div className="probe-manual">
        <div className="lab-row">
          <h2>{t("三组数字题")}</h2>
          <button
            className="probe-text"
            onClick={reset}
            disabled={pending}
            aria-busy={working === "load"}
          >
            <Glyph name="refresh" size={15} />
            {working === "load" ? t("正在换题…") : t("换一组题")}
          </button>
        </div>
        {failure === "load" && <p role="alert">{t("数字题生成失败。")}</p>}
        <p>
          {t(
            "用同一型号开三个空白对话，每个对话发一道题。关闭搜索和代码工具，只粘贴模型输出的数字。",
          )}
        </p>
        {challenge.questions.map(({ prompt, count }, index) => {
          const id = "digits-" + index;
          return (
            <div className="probe-question" key={challenge.ticket + index}>
              <div className="lab-row">
                <label htmlFor={id}>
                  <b>{t("第 {n} 组", { n: index + 1 })}</b>
                  <small>{t("目标 {n} 个整数", { n: count })}</small>
                </label>
                <button
                  onClick={() => copy(prompt, index)}
                  disabled={pending}
                  aria-label={t("复制第 {n} 道数字题", { n: index + 1 })}
                >
                  <Glyph name={copied === index ? "check" : "copy"} size={16} />
                  {copied === index ? t("已复制题面") : t("复制题面")}
                </button>
              </div>
              <details
                className="lab-prompt"
                ref={(el) => {
                  details.current[index] = el;
                }}
              >
                <summary>{t("查看题面")}</summary>
                {blocked === index && (
                  <p role="alert">{t("剪贴板不可用。请手动复制下方题面。")}</p>
                )}
                <textarea
                  ref={(el) => {
                    text.current[index] = el;
                  }}
                  readOnly
                  aria-label={t("数字题 {n}", { n: index + 1 })}
                  value={prompt}
                  onFocus={(e) => e.currentTarget.select()}
                />
              </details>
              <textarea
                id={id}
                rows={2}
                value={answers[index]}
                disabled={pending}
                autoComplete="off"
                spellCheck={false}
                placeholder={t("粘贴第 {n} 组数字", { n: index + 1 })}
                onChange={(e) => {
                  setAnswers(
                    answers.map((s, i) =>
                      i === index ? e.currentTarget.value : s,
                    ),
                  );
                  setResult(undefined);
                  setFailure(null);
                }}
              />
              {result && (
                <small>
                  {t("解析到 {n} 个整数", { n: result.counts[index] ?? 0 })}
                </small>
              )}
            </div>
          );
        })}
      </div>
      <div className="probe-tools">
        <div className="lab-form">
          <div className="lab-row">
            <h2>{t("本地比对")}</h2>
            <small aria-live="polite">{t("已填 {n}/3", { n: filled })}</small>
          </div>
          <p>
            {t("根据数值、尾数和排列顺序匹配 Dubias 样本。比对不调用模型。")}
          </p>
          <div
            className="probe-result"
            tabIndex={-1}
            ref={panel}
            aria-live="polite"
          >
            {result && <Ranking result={result} />}
            {failure === "score" && (
              <p role="alert">
                {t(
                  "未能评分。请检查三组数字与题面是否对应，题面过期时请换题。",
                )}
              </p>
            )}
          </div>
          <button
            className="primary"
            onClick={score}
            disabled={pending || filled !== 3 || !!result}
            aria-busy={working === "score"}
          >
            {working === "score"
              ? t("核对中…")
              : result
                ? t("已完成比对")
                : t("比对数字指纹")}
            <Glyph name={result ? "check" : "arrow"} size={16} />
          </button>
        </div>
        <div className="probe-guide">
          <h3>{t("分词器检测")}</h3>
          <p>
            {t(
              "分词器检测需要请求的输入 token 计数。在复测队列发起订阅复测时一并检测，结果独立显示。",
            )}
          </p>
        </div>
      </div>
    </div>
  );
}

type Permissions = Pick<
  Config,
  "enabled" | "auto" | "limit" | "traceone" | "digital" | "tokenizer" | "screening"
>;
type Change = (action: "run" | "config", body: unknown) => Promise<boolean>;

export function Access({
  config,
  traceAvailable,
  change,
  busy,
}: {
  config: Config;
  traceAvailable: boolean;
  change: Change;
  busy: boolean;
}) {
  const { t, locale } = useI18n();
  const [saving, setSaving] = useState(false);
  const [draft, edit] = useState<Permissions>({
    screening: config.screening,
    digital: config.digital ?? true,
    tokenizer: config.tokenizer ?? true,
    enabled: config.enabled,
    traceone: config.traceone,
    auto: config.auto,
    limit: config.limit,
  });
  const dirty =
    config.screening !== draft.screening ||
    (config.digital ?? true) !== draft.digital ||
    (config.tokenizer ?? true) !== draft.tokenizer ||
    config.traceone !== draft.traceone ||
    config.enabled !== draft.enabled ||
    config.auto !== draft.auto ||
    config.limit !== draft.limit;
  const calls = Math.min(
    15,
    (draft.digital ? 3 : 0) +
      (draft.tokenizer ? 12 : 0) +
      (draft.traceone ? 1 : 0),
  );
  const invalid = draft.auto && calls === 0;
  const activity = config.screening && draft.screening && config.screen_activity;
  function update(values: Partial<Permissions>) {
    edit({ ...draft, ...values });
  }
  return (
    <form
      className="lab-form probe-access"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!dirty || busy || invalid || saving) return;
        setSaving(true);
        try {
          await change("config", draft);
        } finally {
          setSaving(false);
        }
      }}
    >
      <div className="lab-row">
        <h2>{t("复测授权")}</h2>
        <small role="status">
          {config.enabled
            ? config.auto
              ? t("自动复测已开")
              : t("仅手动发起")
            : t("仅记录")}
        </small>
      </div>
      <p>
        {t(
          "星鉴通过本机 Codex CLI 发送测试题，不附带聊天记录。每组最多发送 15 次请求，使用 Codex 订阅额度。",
        )}
      </p>
      <label className="setting">
        {t("允许使用 Codex 订阅复测")}
        <input
          type="checkbox"
          checked={draft.enabled}
          disabled={busy}
          onChange={(e) =>
            update({
              enabled: e.target.checked,
              traceone: e.target.checked ? draft.traceone : false,
              auto: e.target.checked && draft.auto,
              limit: e.target.checked ? draft.limit : config.limit,
            })
          }
        />
      </label>
      <label className="setting">
        {t("发现异常时自动复测")}
        <input
          type="checkbox"
          checked={draft.auto}
          disabled={!draft.enabled || busy}
          onChange={(e) => update({ auto: e.target.checked })}
        />
      </label>
      <p>
        {draft.screening
          ? t("发现新后端指纹或型号连续不符时，按下面勾选的项目复测。")
          : t("出现新后端指纹、型号连续不符或回复特征持续偏离时，星鉴会自动复测。已有待测项需自行启动。")}
      </p>
      <p>
        {locale === "en"
          ? "Number preferences take 3 requests. Tokenizer checks compare how text is split (up to 12). TraceOne compares number and brand choices (1). The combined limit is 15."
          : "数字指纹看选数习惯（3 次），分词器看文字怎么切分（最多 12 次），TraceOne 比较数字和品牌偏好（1 次）。全选合计最多 15 次。"}
      </p>
      <label className="setting">
        {t("自动检测数字指纹")}
        <input
          type="checkbox"
          checked={draft.digital}
          disabled={busy || !draft.auto}
          onChange={(e) => update({ digital: e.target.checked })}
        />
      </label>
      <section className="probe-screen" data-enabled={!!draft.screening}>
        <label className="setting">
          {t("先复测，再提醒")}
          <input
            type="checkbox"
            checked={!!draft.screening}
            disabled={busy || (!draft.screening && (!draft.auto || !draft.digital))}
            aria-describedby="probe-screen-info"
            onChange={(e) => update({ screening: e.target.checked })}
          />
        </label>
        <p id="probe-screen-info">
          {t("回复特征异常时只发 3 道数字题，共用每日上限。结果稳定且与请求型号不符才提醒。")}
        </p>
        {draft.screening && (
          <p role="status">
            {!draft.auto || !draft.digital
              ? t("自动复测或数字指纹已关闭，暂停筛查。")
              : config.screen_checks === false
                ? t("请先开启后台监控、型号回执、回复指纹分析和变化监测。")
                : config.used >= draft.limit
                  ? t("今日额度已用完，不会补测旧回复。")
                  : t("没有独立数字参照的型号会跳过。服务端直接回报不符仍会提醒。")}
          </p>
        )}
        {activity && (
          <p className="probe-screen-count" aria-live="polite">
            <strong>{t("今日已筛查 {n} 条回复", { n: activity.checked })}</strong>
            {activity.limited > 0 && (
              <span>{t("达到上限，跳过 {n} 次复测", { n: activity.limited })}</span>
            )}
            {activity.unsupported > 0 && (
              <span>{t("缺少独立参照，跳过 {n} 次", { n: activity.unsupported })}</span>
            )}
            {activity.busy > 0 && (
              <span>{t("已有复测，跳过 {n} 次", { n: activity.busy })}</span>
            )}
          </p>
        )}
      </section>
      <label className="setting">
        {t("自动检测分词器")}
        <input
          type="checkbox"
          checked={draft.tokenizer}
          disabled={busy || !draft.auto}
          onChange={(e) => update({ tokenizer: e.target.checked })}
        />
      </label>
      <label className="setting">
        {t("自动检测 TraceOne")}
        <input
          type="checkbox"
          checked={!!draft.traceone}
          disabled={!draft.auto || busy || (!traceAvailable && !draft.traceone)}
          onChange={(e) => update({ traceone: e.target.checked })}
        />
      </label>
      <p>
        {traceAvailable
          ? t("如果参考库中没有该型号，会跳过 TraceOne。")
          : t("TraceOne 暂不可用，可检查安装目录中的参考库。")}
      </p>
      <label className="setting">
        {t("每日自动复测上限")}
        <select
          value={draft.limit}
          disabled={busy || !draft.auto}
          onChange={(e) => update({ limit: Number(e.target.value) })}
        >
          {[1, 2, 3].map((n) => (
            <option key={n} value={n}>
              {t("{sets} 组", { sets: n })}
            </option>
          ))}
        </select>
      </label>
      {dirty && draft.enabled && draft.auto && (
        <p className="probe-warning">
          {invalid
            ? t("请至少选择一项自动检测。")
            : t("自动复测每天最多发送 {n} 次请求。", {
                n: calls * draft.limit,
              })}
        </p>
      )}
      {dirty && (
        <div className="lab-row">
          <button
            disabled={busy || invalid || saving}
            aria-busy={saving}
            className="primary"
          >
            {saving
              ? t("保存中…")
              : draft.enabled
                ? draft.auto
                  ? t("确认自动复测")
                  : t("确认手动复测")
                : t("关闭复测授权")}
          </button>
          <button
            type="button"
            disabled={busy}
            className="probe-text"
            onClick={() =>
              edit({
                screening: config.screening,
                digital: config.digital ?? true,
                tokenizer: config.tokenizer ?? true,
                enabled: config.enabled,
                traceone: config.traceone,
                auto: config.auto,
                limit: config.limit,
              })
            }
          >
            {t("取消更改")}
          </button>
        </div>
      )}
    </form>
  );
}

function JobDetail({
  job,
  submit,
  locked,
  submitting,
  latest,
}: {
  job: Job;
  submit: (target: { job_id: string }) => Promise<boolean>;
  locked: boolean;
  submitting: boolean;
  latest: boolean;
}) {
  const { t, date, locale } = useI18n();
  const tok = job.tokenizer;
  const issue =
    tok?.reason ??
    (tok?.status === "insufficient" && tok.calls === 12
      ? "baseline_drift"
      : null);
  const tokenWarning = issue && tokenizerIssues[issue];
  const pending = job.status === "running" || job.status === "scheduled";
  const screened = job.reason === "text_screen";
  const outcome = job.screen_result === "matched"
    ? t("复测相符")
    : job.screen_result === "mismatch"
      ? t("复测不符")
      : job.screen_result === "inconclusive"
        ? t("证据不足")
        : null;
  const first =
    job.digital?.status === "ok" &&
    job.digital.stable_lead !== false &&
    job.digital.ranking[0]?.model;
  return (
    <details className="probe-job" open={latest}>
      <summary>
        <span>
          <strong>{job.model}</strong>
          <small>
            {t(reasons[job.reason])} ·{" "}
            <time dateTime={job.created_at}>{date(job.created_at)}</time>
          </small>
        </span>
        <span>
          <b data-state={outcome ? job.screen_result : job.status}>{outcome ?? t(states[job.status])}</b>
          <small>
            {first && (!screened || job.screen_result === "matched" || job.screen_result === "mismatch")
              ? t("首选 {name}", { name: first })
              : t("已调用 {n} 次", { n: job.calls })}
          </small>
        </span>
        <Glyph name="next" size={16} />
      </summary>
      <div className="probe-detail">
        <div className="probe-context lab-row">
          <span>{t("已调用 {n} 次", { n: job.calls })} · Codex CLI</span>
          {job.reply_id && /^[a-f\d]{32}$/.test(job.reply_id) && (
            <a href={"#reply/" + job.reply_id + "?view=detail"}>
              {t("查看触发回复")} ↗
            </a>
          )}
        </div>
        {(job.input_tokens > 0 || job.output_tokens > 0) && (
          <p>
            {t("输入 {input} · 输出 {output} token", {
              input: job.input_tokens.toLocaleString(locale),
              output: job.output_tokens.toLocaleString(locale),
            })}
          </p>
        )}
        {job.fingerprint && (
          <p>
            {t("后端指纹")} <code>{job.fingerprint}</code>
          </p>
        )}
        {job.error && !(job.error === "insufficient" && tokenWarning) && (
          <p className="probe-warning">
            {t(issues[job.error] ?? "暂时无法发起请求。")}
          </p>
        )}
        {screened && (
          <div className="probe-screen-result">
            <p>{job.screen_method === "repeated"
              ? t("连续两条回复偏向同一候选，触发数字复测。")
              : t("本条回复的特征超出常见范围，触发数字复测。")}</p>
            {job.screen_result === "mismatch" && (
              <p>{t("三题结果稳定，指向其他型号。复测是独立请求，不能证明原回复换模。")}</p>
            )}
            {job.screen_result === "inconclusive" && (
              <p>{t("答卷或参照不足以确认差异，本次不提醒。")}</p>
            )}
          </div>
        )}
        {job.status === "queued" && !screened && (
          <button
            disabled={locked}
            aria-busy={submitting}
            onClick={() => submit({ job_id: job.id })}
          >
            {submitting ? t("提交中…") : t("复测此项")}
          </button>
        )}
        {pending && <p role="status">{t("完成后此处自动更新。")}</p>}
        {(job.digital || tok || job.traceone) && (
          <div className="probe-results">
            {job.digital && <Ranking result={job.digital} />}
            <NumberHistory value={job.number_comparison} />
            {job.traceone && <TraceOutcome result={job.traceone} />}
            {job.stability && <StabilityCheck value={job.stability} />}
            {tok && (
              <div className="probe-tokenizer">
                <div className="lab-row">
                  <h3>{t("分词器检测")}</h3>
                  <small>{t("{n} 次短请求", { n: tok.calls })}</small>
                </div>
                {tokenWarning ? (
                  <p className="probe-warning">{t(tokenWarning)}</p>
                ) : (
                  <>
                    <strong>
                      {tok.family ||
                        (tok.status === "insufficient"
                          ? t("有效样本不足。")
                          : t("尚未识别"))}
                    </strong>
                    <p className={tok.match === false ? "probe-warning" : ""}>
                      {tok.match == null
                        ? t("暂不能与请求型号核对。")
                        : tok.match
                          ? t("分词器与请求型号相符。")
                          : t("分词器与请求型号不符。")}
                    </p>
                  </>
                )}
                <p>{t("多个型号可能共用分词器。此结果不参与数字排名。")}</p>
              </div>
            )}
          </div>
        )}
      </div>
    </details>
  );
}

function BackendLog({ history: h }: { history: BackendHistory }) {
  const { t, date } = useI18n();
  const labels = {
    first: "首次记录",
    change: "指纹变化",
    return: "回到已见指纹",
  } as const;
  return (
    <details className="probe-history">
      <summary>
        <strong>{t("后端指纹")}</strong>
        {" · "}
        {h.receipts
          ? t("{n} 条终稿回执中，{k} 条有可用指纹", {
              n: h.receipts,
              k: h.with_id,
            })
          : t("等待首条终稿回执")}
        {h.with_id > 0 && <b> · {t("{n} 次变化", { n: h.changes })}</b>}
      </summary>
      <p>
        {t(
          "仅对照本轮监测中最近 500 条回执。同一请求和响应型号下，缺失值跳过，回切也记录。",
        )}{" "}
        {t("服务端返回的配置标识，单独变化不能证明换模。")}
      </p>
      {h.conflicts > 0 && (
        <p>{t("{n} 条回执的标识冲突，已排除。", { n: h.conflicts })}</p>
      )}
      {h.receipts > 0 && h.with_id === 0 && h.conflicts === 0 && (
        <p>{t("未获取到后端指纹，无法直接核对同名变更。")}</p>
      )}
      {h.unassigned > 0 && (
        <p>
          {t("{n} 条指纹无法归入单一型号，未计入变化。", { n: h.unassigned })}
        </p>
      )}
      {h.events.length > 0 && (
        <ol>
          {h.events.map((e) => (
            <li key={e.reply_id}>
              <div>
                <time dateTime={e.at}>{date(e.at)}</time>
                <strong>{t(labels[e.kind])}</strong>
                <span>
                  {e.request}
                  {e.request !== e.model && " → " + e.model}
                </span>
                {/^[a-f\d]{32}$/.test(e.reply_id) && (
                  <a href={"#reply/" + e.reply_id + "?view=detail"}>
                    {t("查看回执")} ↗
                  </a>
                )}
              </div>
              <code>
                {e.before && <>{e.before} → </>}
                {e.after}
              </code>
            </li>
          ))}
        </ol>
      )}
    </details>
  );
}

function Queue({
  data,
  change,
  busy,
}: {
  data: Probes;
  change: Change;
  busy: boolean;
}) {
  const { t, locale } = useI18n();
  const { config, jobs } = data;
  const [model, setModel] = useState("");
  const [sent, setSent] = useState(false);
  const [submitting, setSubmitting] = useState<string>();
  const submit = async (target: { job_id: string } | { model: string }) => {
    setSubmitting("job_id" in target ? target.job_id : "manual");
    setSent(false);
    try {
      return await change("run", target);
    } finally {
      setSubmitting(undefined);
    }
  };
  const locked =
    busy ||
    config.busy ||
    !config.ready ||
    !config.enabled ||
    jobs.some((j) => j.status === "running" || j.status === "scheduled");
  return (
    <>
      <div className="probe-budget">
        <div>
          <h2>{t("数字指纹与分词器复测")}</h2>
          <p>
            {t("复测会向 Codex 发送新题，无法确认过去的回复由哪个模型生成。")}
          </p>
          {config.receipt && receipts[config.receipt] && (
            <small
              className="probe-receipt"
              data-listening={config.receipt === "listening"}
            >
              <Glyph name="monitor" size={15} />
              {t(receipts[config.receipt])}
            </small>
          )}
        </div>
        <div>
          {config.auto && (
            <>
              <small>{t("今日自动复测")}</small>
              <b>
                {config.used}
                <span> / {t("{sets} 组", { sets: config.limit })}</span>
              </b>
            </>
          )}
        </div>
      </div>
      {data.backend_history && <BackendLog history={data.backend_history} />}
      {config.busy && (
        <p role="status" className="probe-warning">
          {t("已有任务运行中，请稍候。")}
        </p>
      )}
      {!config.ready && (
        <p role="status" className="probe-warning">
          {config.reason === "monitor_paused"
            ? locale === "en"
              ? "Retests need background monitoring and model receipts. Check privacy settings."
              : "复测队列需开启后台监控和型号回执。请确认隐私设置没有暂停采集。"
            : t(
                (config.reason && issues[config.reason]) ||
                  "暂时无法发起请求。",
              )}
        </p>
      )}
      <div className="probe-body">
        <div className="probe-tools">
          <Access
            key={[
              config.enabled,
              config.auto,
              config.limit,
              config.traceone,
              config.digital,
              config.tokenizer,
              config.screening,
            ].join("-")}
            traceAvailable={!!data.traceone}
            config={config}
            change={change}
            busy={busy}
          />
          {config.enabled && (
            <form
              className="probe-manual-run"
              onSubmit={async (e) => {
                e.preventDefault();
                if (
                  !locked &&
                  model.trim() &&
                  (await submit({ model: model.trim() }))
                ) {
                  setSent(true);
                  setModel("");
                }
              }}
            >
              <label htmlFor="probe-model">{t("指定型号复测")}</label>
              <p>{t("使用 Codex 订阅，最多发送 15 次请求。")}</p>
              <div>
                <input
                  id="probe-model"
                  required
                  pattern="gpt-[0-9][a-zA-Z0-9._\-]{0,49}"
                  maxLength={54}
                  value={model}
                  placeholder={t("输入完整型号")}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={locked}
                  onChange={(e) => {
                    setSent(false);
                    setModel(e.target.value);
                  }}
                />
                <button
                  className="primary"
                  disabled={locked || !model.trim()}
                  aria-busy={submitting === "manual"}
                >
                  {submitting === "manual" ? t("提交中…") : t("开始复测")}
                </button>
              </div>
              {sent && (
                <small role="status">{t("已提交，请查看复测记录。")}</small>
              )}
            </form>
          )}
        </div>
        <div className="probe-jobs">
          <div className="lab-row">
            <h2>{t("复测记录")}</h2>
          </div>
          {!jobs.length ? (
            <div className="probe-empty">
              <Glyph name="monitor" size={30} />
              <strong>{t("还没有复测记录")}</strong>
              <p>{t("触发后，这里会列出型号、原因、调用次数及检测结果。")}</p>
            </div>
          ) : (
            jobs.map((job, i) => (
              <JobDetail
                key={job.id}
                job={job}
                submitting={submitting === job.id}
                latest={i === 0}
                submit={submit}
                locked={locked}
              />
            ))
          )}
        </div>
      </div>
    </>
  );
}

export function DubiasLab({ api, mode }: { api: LocalApi; mode: Mode }) {
  const { t, locale } = useI18n();
  const [data, setData] = useState<Probes>();
  const [refresh, retry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [offline, setOffline] = useState(false);
  const [error, setError] = useState<"config" | "run" | null>(null);
  const [started, visit] = useState(false);
  const [manual, setManual] = useState(false);
  const [loaded, load] = useState(false);
  const generation = useRef(0);
  const guard = useRef(false);
  const [refreshing, setRefreshing] = useState(false);
  useEffect(() => {
    if (mode === "digits") visit(true);
    if (mode === "knowledge" || busy) return;
    let timer: number;
    const id = ++generation.current;
    async function read() {
      let wait = 15000;
      try {
        const next = await api<Probes>("probes");
        if (id !== generation.current) return;
        setData(next);
        setOffline(false);
        if (
          next.config.busy ||
          next.jobs.some(
            (j) => j.status === "running" || j.status === "scheduled",
          )
        )
          wait = 2500;
      } catch {
        if (id === generation.current) setOffline(true);
      } finally {
        if (id === generation.current) setRefreshing(false);
      }
      if (id === generation.current && mode === "queue")
        timer = window.setTimeout(read, wait);
    }
    void read();
    return () => {
      generation.current++;
      window.clearTimeout(timer);
    };
  }, [api, mode, busy, refresh]);
  const change: Change = async (action, body) => {
    if (busy || guard.current || offline) return false;
    guard.current = true;
    generation.current++;
    setBusy(true);
    setError(null);
    try {
      const next = await api<Probes>("probes/" + action, "POST", body);
      setData(next);
      setOffline(false);
      return true;
    } catch {
      setError(action);
      setOffline(true);
      return false;
    } finally {
      guard.current = false;
      setBusy(false);
    }
  };
  const bank = data?.bank;
  return (
    <div className="probe-lab" hidden={mode === "knowledge"}>
      {bank && (
        <details className="probe-bank">
          <summary>
            <span title={bank.revision}>Dubias · {bank.version}</span>
            <span>
              {t("{n} 个型号", { n: bank.models.length })}{" "}
              <Glyph name="next" size={13} />
            </span>
            <span>
              {t("{n} 份样本", {
                n: bank.reference_count.toLocaleString(locale),
              })}
            </span>
            <span>{t("{n} 类分词器", { n: bank.tokenizer_classes })}</span>
          </summary>
          <ul>
            {[...bank.models].sort().map((name) => (
              <li key={name}>{name}</li>
            ))}
          </ul>
        </details>
      )}
      {offline && (
        <div className="lab-retry" role="alert">
          {t("复测状态更新失败，已有数据可能过期。")}{" "}
          <button
            disabled={refreshing}
            aria-busy={refreshing}
            onClick={() => {
              setRefreshing(true);
              retry((n) => n + 1);
            }}
          >
            {refreshing ? t("正在刷新…") : t("刷新")}
          </button>
        </div>
      )}
      {!data && !offline && <p role="status">{t("正在读取参考库…")}</p>}
      {started && (
        <div hidden={mode !== "digits"}>
          {bank ? (
            <>
              <WebProbe
                api={api}
                visible={mode === "digits"}
                Ranking={Ranking}
              />
              <button
                className="probe-manual-toggle"
                aria-expanded={manual}
                aria-controls="manual-digits"
                onClick={() => {
                  load(true);
                  setManual(!manual);
                }}
              >
                {t("手动比对")}
                <Glyph name="next" size={15} />
              </button>
              <div id="manual-digits" hidden={!manual}>
                {loaded && <NumberChallenge api={api} />}
              </div>
            </>
          ) : (
            data && <p role="alert">{t(issues.bank_unavailable)}</p>
          )}
          {data?.traceone ? (
            <TracePanel api={api} bank={data.traceone} />
          ) : (
            data?.traceone === null && (
              <p className="probe-warning">
                {t("TraceOne 暂不可用，可检查安装目录中的参考库。")}
              </p>
            )
          )}
        </div>
      )}
      {data && mode === "queue" && (
        <>
          {error && (
            <p role="alert">
              {error === "run"
                ? t("未能确认复测状态，请先查看复测记录，避免重复发送。")
                : t("授权设置未保存。请刷新状态后再试。")}
            </p>
          )}
          <Queue data={data} change={change} busy={busy || offline} />
        </>
      )}
    </div>
  );
}
