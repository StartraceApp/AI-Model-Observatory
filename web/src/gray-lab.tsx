import { useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";
import { DubiasLab } from "./dubias-lab";
import { Station } from "./station";

export type LocalApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
) => Promise<T>;

const categories = {
  recent: "近期知识",
  control: "基础对照",
  sanity: "错误前提",
} as const;
const statuses = {
  correct: "答对",
  wrong: "答错",
  unknown: "不知道",
  missing: "未作答",
} as const;
const verdicts = {
  invalid: "未确认答题条件，本次结果无效。",
  incomplete: "还有题目未答。请补齐答案，不确定的题可填“不知道”。",
  limited: "对照或错误前提检查未通过，暂不解读近期得分。",
  mixed: "对照检查通过，掌握近期知识的证据有限。",
  strong: "对照检查通过，答对了大部分近期知识题。",
} as const;

type Group = keyof typeof categories;
type Weekly = {
  automatic: boolean;
  updating: boolean;
  failed: boolean;
  published: string | null;
  due: string;
};
type Pack = {
  id: string;
  title: string;
  version: string;
  target_model: string | null;
  published: string;
  prompt: string;
  questions: { id: string; group: Group; question: string }[];
};
type Item = {
  id: string;
  status: keyof typeof statuses;
  expected: string;
  source_url: string;
  source_title: string;
  date: string;
};
type Score = {
  contrast?: { model: string; only_here: string[]; only_there: string[] };
  pack_id: string;
  verdict: keyof typeof verdicts;
  groups: Record<Group, { correct: number; attempted: number; total: number }>;
  items: Item[];
};

const failures = {
  timeout: "灰测超时，未自动重试。",
  interrupted: "灰测已中断，未自动重试。",
  cli_failed: "CLI 请求失败，请检查型号、登录状态和订阅额度。",
  invalid_response: "未收到可解析的回答。",
  policy: "当前授权或采集设置不允许发送请求。",
  unavailable: "暂时无法发起请求。",
  inconsistent: "多次请求的回执不一致，无法合并判断。",
} as const;
type Status = {
  model: string | null;
  enabled: boolean;
  remaining: number;
  limit: number;
  ready: boolean;
  reason:
    | "monitor_paused"
    | "cli_unavailable"
    | "busy"
    | "disabled"
    | "budget"
    | null;
  job: null | {
    id: string;
    model: string;
    pack_id: string;
    created_at: string;
    status: "scheduled" | "running" | "complete" | "cancelled" | "failed";
    score: Score | null;
    error: keyof typeof failures | null;
  };
};

function pending(job: Status["job"] | undefined) {
  return job?.status === "scheduled" || job?.status === "running";
}

function useQuickTest(api: LocalApi, visible: boolean) {
  const [data, setData] = useState<Status>();
  const [offline, setOffline] = useState(false);
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, refresh] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const generation = useRef(0);
  const submitting = useRef(false);
  useEffect(() => {
    if (!visible || sending) return;
    let timer: number;
    const version = ++generation.current;
    async function read() {
      let wait = 15000;
      try {
        const state = await api<Status>("gray-lab/status");
        if (version !== generation.current) return;
        setData(state);
        setOffline(false);
        if (pending(state.job)) setFailed(false);
        if (pending(state.job) || state.reason === "busy") wait = 1800;
      } catch {
        if (version === generation.current) setOffline(true);
      } finally {
        if (version === generation.current) setRefreshing(false);
      }
      if (version === generation.current) timer = window.setTimeout(read, wait);
    }
    void read();
    return () => {
      generation.current++;
      window.clearTimeout(timer);
    };
  }, [api, visible, sending, attempt]);

  async function run(pack_id: string, model: string) {
    if (submitting.current || offline || pending(data?.job)) return;
    submitting.current = true;
    generation.current++;
    setSending(true);
    setFailed(false);
    try {
      const state = await api<Status>("gray-lab/run", "POST", {
        pack_id,
        model,
      });
      setData(state);
      setOffline(false);
    } catch {
      // A lost response may already have consumed a subscription request.
      // Refresh status only, never repeat the submission.
      setOffline(true);
      setFailed(true);
    } finally {
      submitting.current = false;
      setSending(false);
    }
  }
  return {
    data,
    offline,
    sending,
    failed,
    run,
    refreshing,
    refresh: () => {
      setRefreshing(true);
      refresh((n) => n + 1);
    },
  };
}

function QuickTest({
  test,
  pack,
  authorize,
  start,
}: {
  test: ReturnType<typeof useQuickTest>;
  pack: Pack;
  authorize: () => void;
  start: () => void;
}) {
  const { t } = useI18n();
  const [custom, setCustom] = useState<string>();
  const { data, offline, sending, failed } = test;
  const job = data?.job;
  const active = pending(job);
  const model = (custom ?? data?.model ?? "").trim();
  const valid = /^gpt-[0-9][a-zA-Z0-9._-]{0,49}$/.test(model);
  const locked =
    !data?.ready ||
    !data.enabled ||
    !!data.reason ||
    offline ||
    sending ||
    active ||
    !valid;
  const error =
    job && job.pack_id === pack.id && job.status === "failed"
      ? (job.error && failures[job.error]) || "灰测失败，未自动重试。"
      : null;
  function availability() {
    if (offline)
      return (
        <>
          {t("灰测状态暂不可用。")}
          <button
            type="button"
            disabled={test.refreshing}
            aria-busy={test.refreshing}
            onClick={test.refresh}
          >
            {test.refreshing ? t("正在刷新…") : t("刷新")}
          </button>
        </>
      );
    if (!data) return t("正在读取灰测状态…");
    if (sending || active)
      return t("正在测试 {model}，完成后自动显示结果。", {
        model: active && job ? job.model : model,
      });
    if (!data.enabled) return t("授权后即可使用一键灰测。");
    if (data.reason === "busy") return t("已有任务运行中，请稍候。");
    if (data.reason === "cli_unavailable")
      return t("未找到可用的官方 Codex CLI，请检查安装与登录状态。");
    if (data.reason === "monitor_paused")
      return t("后台监测暂停，请检查监控和隐私设置。");
    if (!data.ready) return t("暂时无法发起请求。");
    if (!valid) return t("请输入可用的 gpt- 型号。");
    return null;
  }
  return (
    <div className="lab-prep lab-quick">
      <div>
        <div className="lab-meta">
          <span>{pack.target_model || t("通用题库")}</span>
          <time dateTime={pack.published}>{pack.published}</time>
        </div>
        <h2 lang="zh-CN">{pack.title}</h2>
        <p>
          {t("关闭搜索和工具，一次答完 {n} 题并自动评分。", {
            n: pack.questions.length,
          })}
        </p>
        <div className="lab-target">
          {data &&
            (custom !== undefined || !data.model ? (
              <>
                <input
                  aria-label={t("待测型号")}
                  value={custom ?? ""}
                  placeholder={t("输入完整型号")}
                  maxLength={54}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={sending || active}
                  onChange={(e) => setCustom(e.target.value)}
                />
                {data.model && (
                  <button
                    type="button"
                    disabled={active || sending}
                    onClick={() => setCustom(undefined)}
                  >
                    {t("使用最近配置")}
                  </button>
                )}
              </>
            ) : (
              <>
                <span>{t("最近配置")}</span>
                <strong>{model}</strong>
                <button
                  type="button"
                  disabled={active || sending}
                  onClick={() => setCustom(model)}
                >
                  {t("更换型号")}
                </button>
              </>
            ))}
        </div>
      </div>
      <div className="lab-cta">
        {data && !data.enabled && !offline ? (
          <button type="button" className="primary" onClick={authorize}>
            {t("前往复测授权")} <Glyph name="arrow" />
          </button>
        ) : (
          <button
            type="button"
            disabled={locked}
            className="primary"
            aria-busy={sending || active}
            aria-describedby="lab-usage"
            onClick={() => {
              if (locked) return;
              start();
              void test.run(pack.id, model);
            }}
          >
            {sending ? t("提交中…") : active ? t("灰测中…") : t("一键灰测")}
            <Glyph name={active || sending ? "clock" : "arrow"} />
          </button>
        )}
        <small id="lab-usage">{t("使用 Codex 订阅，发送 1 次请求。")}</small>
        <div role="status" className="lab-call-state">
          {availability()}
        </div>
      </div>
      {failed && !active ? (
        <p role="alert">{t("未能确认提交状态，请先查看最新结果。")}</p>
      ) : error && !sending ? (
        <p role="alert">
          {job?.model} · {t(error)}
        </p>
      ) : job?.status === "cancelled" && job.pack_id === pack.id && !sending ? (
        <p role="status">
          {job.model} · {t("已取消")}
        </p>
      ) : null}
    </div>
  );
}

function Scores({
  result,
  automatic = false,
}: {
  result: Score;
  automatic?: boolean;
}) {
  const { t } = useI18n();
  return (
    <div role="status" className="lab-score">
      <h2>
        {automatic
          ? t("答对 {correct} / {total} 题", {
              correct: result.items.filter((i) => i.status === "correct")
                .length,
              total: result.items.length,
            })
          : t("分组得分")}
      </h2>
      <p>
        {automatic && result.verdict === "incomplete"
          ? t("模型漏答了部分题目，本次得分仅供参考。")
          : t(verdicts[result.verdict])}
      </p>
      {(Object.keys(categories) as Group[]).map((key) => {
        const { correct, total } = result.groups[key];
        return (
          <div key={key} className="lab-group">
            <span>{t(categories[key])}</span>
            <div className="lab-ticks" aria-hidden="true">
              {Array.from({ length: total }, (_, i) => (
                <i key={i} data-active={i < correct} />
              ))}
            </div>
            <b>
              {correct} / {total}
            </b>
          </div>
        );
      })}
      {result.contrast && (
        <p>
          {t("同题对照（按所选型号）")} {result.contrast.model}
          <br />
          {t("仅本次答对")} {result.contrast.only_here.join(", ") || "0"} ·{" "}
          {t("仅对方答对")} {result.contrast.only_there.join(", ") || "0"}
        </p>
      )}
    </div>
  );
}

function QuestionList({ pack, result }: { pack: Pack; result?: Score }) {
  const { t } = useI18n();
  return (
    <section className="lab-list">
      <div className="lab-row">
        <h2>{result ? t("逐题核对") : t("题目预览")}</h2>
        <small>{t("共 {n} 题", { n: pack.questions.length })}</small>
      </div>
      <ol>
        {pack.questions.map((q) => {
          const item = result?.items.find((i) => i.id === q.id);
          const line = (
            <span className="lab-question">
              <span className="lab-id">{q.id}</span>
              <span lang="zh-CN">{q.question}</span>
              {item && (
                <b data-outcome={item.status}>{t(statuses[item.status])}</b>
              )}
            </span>
          );
          return (
            <li key={q.id}>
              {item?.expected ? (
                <details>
                  <summary>
                    <span>{line}</span>
                    <Glyph name="next" size={15} />
                  </summary>
                  <div className="lab-key">
                    <span>{t("参考答案")}</span>
                    <strong lang="zh-CN">{item.expected}</strong>
                    {/^https:\/\//i.test(item.source_url) && (
                      <>
                        <span>{item.date}</span>
                        <a
                          href={item.source_url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {item.source_title} ↗
                        </a>
                      </>
                    )}
                  </div>
                </details>
              ) : (
                line
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function Trial({
  pack,
  api,
  test,
  authorize,
}: {
  pack: Pack;
  api: LocalApi;
  test: ReturnType<typeof useQuickTest>;
  authorize: () => void;
}) {
  const { t, date } = useI18n();
  const [copyState, setCopyState] = useState<"initial" | "copied" | "failed">(
    "initial",
  );
  const [answers, setAnswers] = useState("");
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [result, setResult] = useState<Score>();
  const [manual, setManual] = useState(false);
  const job = test.data?.job;
  const automatic =
    !test.sending &&
    job?.pack_id === pack.id &&
    job.status === "complete" &&
    job.score?.pack_id === pack.id
      ? job.score
      : undefined;
  const fallback = useRef<HTMLDetailsElement>(null);
  const text = useRef<HTMLTextAreaElement>(null);
  const summary = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (copyState !== "copied") return;
    const id = window.setTimeout(() => setCopyState("initial"), 3000);
    return () => clearTimeout(id);
  }, [copyState]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(pack.prompt);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
      if (fallback.current) fallback.current.open = true;
      text.current?.select();
    }
  }
  async function score() {
    if (busy || !answers.trim() || !offline) return;
    setBusy(true);
    setFailed(false);
    try {
      const data = await api<Score>("gray-lab/score", "POST", {
        pack_id: pack.id,
        answers,
        offline,
      });
      if (data.pack_id !== pack.id) throw Error();
      setResult(data);
      summary.current?.focus();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <QuickTest
        pack={pack}
        test={test}
        authorize={authorize}
        start={() => setManual(false)}
      />
      <div className="lab-body">
        <div className="lab-entry">
          {automatic && job && !manual && (
            <div className="lab-auto-result">
              <div className="lab-meta">
                <span>{t("最近灰测")}</span>
                <time dateTime={job.created_at}>{date(job.created_at)}</time>
              </div>
              <strong>{job.model}</strong>
              <Scores result={automatic} automatic />
              <p>{t("知识得分无法单独确认型号。")}</p>
            </div>
          )}
          <details
            className="lab-manual"
            open={manual}
            onToggle={(e) => setManual(e.currentTarget.open)}
          >
            <summary>
              <span>
                {manual && automatic ? t("返回灰测结果") : t("手动答题与评分")}
              </span>
              <Glyph name="next" size={16} />
            </summary>
            <div className="lab-instructions">
              <p>
                {t("新建空白对话，关闭搜索和工具，再把整套题发给待测模型。")}
              </p>
              <button
                type="button"
                className="lab-copy"
                onClick={copy}
                aria-live="polite"
              >
                <Glyph name={copyState === "copied" ? "check" : "copy"} />
                {copyState === "copied" ? t("已复制题面") : t("复制整套题")}
              </button>
              <details className="lab-prompt" ref={fallback}>
                <summary>{t("查看完整题面")}</summary>
                {copyState === "failed" && (
                  <p role="alert">{t("剪贴板不可用。请手动复制下方题面。")}</p>
                )}
                <textarea
                  ref={text}
                  readOnly
                  lang="zh-CN"
                  aria-label={t("完整题面")}
                  value={pack.prompt}
                  onFocus={(e) => e.currentTarget.select()}
                />
              </details>
            </div>
            <div className="lab-output" tabIndex={-1} ref={summary}>
              {manual && result && <Scores result={result} />}
            </div>
            <form
              className="lab-form"
              onSubmit={(e) => {
                e.preventDefault();
                void score();
              }}
            >
              <h2>
                <label htmlFor="lab-response">{t("模型回答")}</label>
              </h2>
              <p id="lab-format">
                {t("粘贴整段答案，支持 JSON 对象或每行一题。")}
              </p>
              <textarea
                id="lab-response"
                rows={7}
                value={answers}
                disabled={busy}
                autoComplete="off"
                spellCheck={false}
                aria-describedby="lab-format"
                placeholder={t("Q1 答案\nQ2 不知道\nQ3 答案")}
                onChange={(e) => {
                  setAnswers(e.target.value);
                  setFailed(false);
                  if (result) setResult(undefined);
                  if (!e.target.value.trim()) setOffline(false);
                }}
              />
              <label className="lab-offline">
                <input
                  type="checkbox"
                  checked={offline}
                  disabled={busy}
                  onChange={(e) => {
                    setOffline(e.target.checked);
                    setResult(undefined);
                  }}
                />
                {t("确认模型未使用搜索、工具或外部资料")}
              </label>
              <div className="lab-row">
                <button
                  className="primary"
                  disabled={busy || !answers.trim() || !offline}
                >
                  {busy ? t("核对中…") : t("本地评分")}
                  <Glyph name="arrow" size={17} />
                </button>
                <small>{t("评分不调用模型")}</small>
              </div>
              {failed && (
                <p role="alert">
                  {t("评分失败。请核对题号和格式，确认本地服务已连接。")}
                </p>
              )}
            </form>
          </details>
          {!manual && !automatic && (
            <p className="lab-caption">
              {t(
                "比较模型在无搜索条件下掌握的近期知识。得分无法单独确认型号。",
              )}
            </p>
          )}
        </div>
        <QuestionList pack={pack} result={manual ? result : automatic} />
      </div>
    </>
  );
}

const paths = {
  station: "#checkup",
  knowledge: "#gray-lab",
  digits: "#checkup-digits",
  queue: "#checkup-queue",
};
type Mode = keyof typeof paths;
export function labMode(hash: string) {
  return (Object.keys(paths) as Mode[]).find((id) => paths[id] === hash);
}
export function GrayLab({ api, mode }: { api: LocalApi; mode: Mode }) {
  const { t } = useI18n();
  const modes = {
    station: "综合体检",
    knowledge: "闭卷题库",
    digits: "数字指纹",
    queue: "复测队列",
  } as const;
  const select = (id: Mode) => {
    location.hash = paths[id];
  };
  const test = useQuickTest(api, mode === "knowledge");
  const [packs, setPacks] = useState<Pack[]>();
  const [weekly, setWeekly] = useState<Weekly>();
  const [changing, setChanging] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, retry] = useState(0);
  const [active, setActive] = useState("");
  const revision = useRef(0);
  useEffect(() => {
    let current = true;
    const version = ++revision.current;
    setFailed(false);
    api<{ packs: Pack[]; weekly?: Weekly }>("gray-lab")
      .then((data) => {
        if (current && version === revision.current) {
          setPacks(data.packs);
          setWeekly(data.weekly);
        }
      })
      .catch(() => {
        if (current) setFailed(true);
      });
    return () => {
      current = false;
    };
  }, [api, attempt, mode]);
  useEffect(() => {
    if (!weekly?.updating || mode !== "knowledge") return;
    const timer = window.setTimeout(() => retry((n) => n + 1), 2500);
    return () => window.clearTimeout(timer);
  }, [mode, weekly]);
  async function toggleWeekly() {
    if (!weekly || changing) return;
    ++revision.current;
    setChanging(true);
    setSaveError(false);
    try {
      setWeekly(
        await api<Weekly>("gray-lab/weekly", "POST", {
          automatic: !weekly.automatic,
        }),
      );
    } catch {
      setSaveError(true);
    } finally {
      setChanging(false);
    }
  }
  const pack = packs?.find((p) => p.id === active) || packs?.[0];
  return (
    <main className="gray-lab">
      <header>
        <h1>{t("模型体检站")}</h1>
        <div className="lab-modes" role="group" aria-label={t("实验类型")}>
          {(Object.keys(modes) as Mode[]).map((id) => (
            <button
              type="button"
              key={id}
              aria-pressed={mode === id}
              onClick={() => select(id)}
            >
              {t(modes[id])}
            </button>
          ))}
        </div>
      </header>
      <div className="lab-content">
        {mode === "station" && <Station api={api} />}
        <div hidden={mode !== "knowledge"}>
          {failed ? (
            <div role="alert" className="lab-retry">
              {t("无法读取灰测题库。")}{" "}
              <button onClick={() => retry((n) => n + 1)}>{t("刷新")}</button>
            </div>
          ) : pack ? (
            <>
              <div className="lab-version">
                {packs && packs.length > 1 ? (
                  <label>
                    {t("题库版本")}
                    <select
                      value={pack.id}
                      disabled={test.sending || pending(test.data?.job)}
                      onChange={(e) => setActive(e.target.value)}
                    >
                      {packs.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.target_model || t("通用题库")} · {p.published}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : (
                  <>
                    {t("题库版本")} <b>{pack.version}</b>
                  </>
                )}
                {weekly && (
                  <div className="lab-weekly">
                    <span role="status">
                      {changing
                        ? t("保存中…")
                        : saveError
                          ? t("设置未保存，请重试。")
                          : !weekly.automatic
                            ? t("更新只读取公开资料，不调用模型。")
                            : weekly.updating
                              ? t("正在核对新题…")
                              : weekly.failed
                                ? t("新题暂不可用，保留原题并稍后重试。")
                                : t("下次更新 {date}", { date: weekly.due })}
                    </span>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={weekly.automatic}
                      aria-busy={changing}
                      disabled={changing}
                      onClick={toggleWeekly}
                    >
                      {t("每周自动更新")}
                      <i aria-hidden="true" />
                    </button>
                  </div>
                )}
              </div>
              <div
                onFocusCapture={() => setActive(pack.id)}
                onClickCapture={() => setActive(pack.id)}
              >
                <Trial
                  key={pack.id}
                  pack={pack}
                  api={api}
                  test={test}
                  authorize={() => select("queue")}
                />
              </div>
            </>
          ) : (
            <p role="status">
              {packs
                ? t("尚无可用题库，请在设置中检查更新。")
                : t("正在读取题库…")}
            </p>
          )}
        </div>
        <DubiasLab api={api} mode={mode === "station" ? "knowledge" : mode} />
      </div>
    </main>
  );
}
