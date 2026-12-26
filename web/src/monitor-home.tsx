import { useEffect, useState } from "react";
import {
  dashboardOnly,
  modelAlertKeys,
  type MonitorReport,
  useReport,
} from "./codex-monitor";
import { LanguagePicker, useI18n, type Key } from "./i18n";
import {
  catalogScope,
  Glyph,
  MatchPanel,
  modelView,
  monitorHash,
  recordSummary,
} from "./reply-match";
import type { Row } from "./main";
import { useLinkedReply, type RecordLoader } from "./reply-record";
import { OrbitArt, OrbitBrand } from "./orbit";
import { ThemePicker } from "./theme";

const statuses: Record<string, Key> = {
  running: "正在监控 Codex",
  starting: "正在启动监控",
  paused: "监控已暂停",
  degraded: "监控需要检查",
  disabled: "后台监控已关闭",
};
const causes: Record<string, Key> = {
  capture_paused: "打开设置中的「接收观测事件」，即可继续采集。",
  codex_paused: "打开设置中的「允许 Codex 只读采集」，即可继续采集。",
  features_paused: "打开设置中的「提取行为特征」，即可继续统计回复。",
  privacy_settings:
    "后台监控要求关闭「保存过滤后的问答原文」和「保存语义向量」。请在设置中检查这两个开关。",
  source_unavailable: "暂时无法读取本机 Codex 的会话目录。",
  stale_heartbeat: "后台服务已有一段时间没有完成检查。",
  evaluation_error: "最近一次评估失败。",
  scan_error: "最近一次扫描失败。",
};
const alertTitles: Record<string, Key> = {
  ...modelAlertKeys,
  reported_switch: "Codex 记录的模型标识发生变化",
  reported_reroute: "Codex 报告了请求改道",
  suspected_routing_change: "回复特征提示模型可能发生变化",
  difference_observed: "相同配置下，不同周的回复表现有差异",
  same_name_change: "同一型号的固定题表现有变化",
};

type HeaderProps = {
  active: "overview" | "timeline" | "analysis" | "lab" | "settings";
  inert: boolean;
};

export function DashboardBar({ active, inert }: HeaderProps) {
  const { t } = useI18n();
  const links = [
    ["overview", "#codex-monitor", t("监控概览")],
    ["timeline", "#analysis-timeline", t("会话时间线")],
    ["analysis", "#analysis", t("详细分析")],
    ["lab", "#checkup", t("模型体检站")],
  ] as const;
  return (
    <div className="dashboard-bar" inert={inert}>
      <div className="mh-topbar">
        <OrbitBrand />
        <nav
          className="mh-nav"
          data-active={active}
          aria-label={t("模型观测台")}
        >
          {links.map(([key, hash, text]) =>
            key === active ? (
              <span key={key} aria-current="page">
                {key === "overview" ? <h1>{text}</h1> : text}
              </span>
            ) : (
              <a key={key} href={hash}>
                {text}
              </a>
            ),
          )}
        </nav>
        <div className="mh-actions">
          <LanguagePicker />
          <ThemePicker />
          {active !== "settings" && (
            <a
              className="mh-icon"
              href="#analysis-settings"
              title={t("数据与设置")}
              aria-label={t("数据与设置")}
            >
              <Glyph name="settings" />
            </a>
          )}
        </div>
      </div>
    </div>
  );
}

function MonitorGuide({ interval }: { interval?: number | null }) {
  const { t } = useI18n();
  const sections = [
    [
      "怎样查看一条回复？",
      "在首页选择一条回复，再选候选模型。「查看本条详情」会按这个模型对比。再次点选模型或按 Esc 可取消选择。",
      "从聊天链接打开时，首页会停在对应回复。选「回到最新回复」或「跟随最新回复」可恢复实时更新。",
    ],
    [
      "模型名称从哪里来？",
      "标识比较会分别核对请求、用户选择和客户端配置。只有响应体提供型号时，会注明来源。",
      "独立指纹推测只看回复特征。选择其他候选查看分数时，这一栏仍显示原始推测。",
      "标有「接近」的模型与第一名分数相近。增加候选或更换样本后，排名和分数都可能改变。",
    ],
    [
      "匹配度怎么算？",
      "匹配度只表示候选之间的相似程度，不能证明真实型号。",
      "星鉴比较回复的用词、句式和排版，把所有候选的得分换算成合计 100% 的份额。回执和配置不参与评分。",
      "在回复详情展开「计算说明」，可查看参考值和各项变化合计。参考值只用于解释分数，不影响排名。",
      "各项按不同顺序加入评分，取每项带来的平均变化。增减按百分点显示，四舍五入后可能有尾差。",
    ],
    [
      "怎么看特征对比？",
      "圆点代表本条回复，色带是同语种样本中间 50% 的范围。任务不同也会影响写法，落在色带外未必扣分。",
      "展开特征可查看样本中位数。全型号对照只替换主评分中的这一项，其他信号保持不变。各项变化不能相加。",
      "这里按字词统计。汉字逐字计，连续的英文字母或数字各算一个单位，忽略标点。",
    ],
    [
      "灰测和路由变化能说明什么？",
      "「灰测」标记表示该型号在分批开放。实验字段只对应日志里列出的功能，缺少分配记录也无法判断账号是否在对照组。",
      "Daybreak 登记、压缩兼容标识、速度或写法变化，都无法单独确认模型切换。跨周比较按 UTC 周一零点划分，未发现差异也无法排除灰测。",
      "路由分析只比较不同对话中完整回复的文本评分。",
    ],
    [
      "哪些记录参与统计？",
      "网页核查只看扩展上报的在线记录。指纹库排除回放，候选样本还需完成审核并带有报告标签。",
      "后台从启用后开始计数，总样本含已授权导入的历史。Codex 汇总只计去重后的完整任务，排除回放，独立于观测页筛选。",
      "测试可重复计数，不能据此推断任务成功率。逐题用量显示最近 100 条，观测事件从最近 500 条中筛选当前页的记录。",
      "同一对话最多展示最近 12 条同条件回复，百分比是分类器给报告标签的概率。这些回复可能相互影响。",
    ],
    [
      "怎样比较诊断成绩？",
      "桌面测试从日志读取型号，手动测试由你填写。请用同一版题库，比较相同能力、难度和分区的成绩。重复生成的同一组验证题只计首次有效作答。",
      "雷达图取最近 500 次诊断，所选分区和难度下八项评分齐全时显示。",
      "评估已知模型时，即使结果不确定，也按第一名统计。AlpacaEval 用四组历史样本作参考，第五组用来测试能否识别未知来源。结果只适用于这次实验。",
      "可在完整回复的证据页审核样本并冻结基线。",
    ],
    [
      "监控、通知和日夜模式怎么设置？",
      "在设置中开启「启用 Codex 后台监控」，即可记录后续对话。",
      interval != null
        ? "每 {n} 秒检查一次本机对话，回复结束后自动更新记录。"
        : null,
      "原文开关只影响后续写入。删除独立备份及训练产物需在本机另行处理。",
      "桌面提醒遵循系统通知和勿扰设置。在「数据与设置」中选「跟随系统」或「定时切换」即可启用自动日夜模式。",
      "运行 amo doctor 查看安装状态，运行 amo pair 配对扩展。",
    ],
  ] as const;
  return (
    <details className="mh-about">
      <summary>{t("使用与结果说明")}</summary>
      {sections.map(([title, ...paragraphs]) => (
        <details key={title}>
          <summary>{t(title)}</summary>
          {paragraphs.map(
            (key) =>
              key && (
                <p key={key}>
                  {t(key, interval != null ? { n: interval } : undefined)}
                </p>
              ),
          )}
        </details>
      ))}
    </details>
  );
}

type Props = {
  query: URLSearchParams;
  load: (signal: AbortSignal) => Promise<MonitorReport>;
  loadRecord: RecordLoader;
  records: Row[];
  total: number;
  connected: boolean;
  refreshRecords: () => Promise<void>;
  remindersEnabled: boolean;
  desktopReminders: boolean;
  replyReminders: boolean;
  onRemindersChange: (enabled: boolean) => Promise<void>;
};

export function MonitorHome({
  query,
  load,
  loadRecord,
  records,
  total,
  connected,
  refreshRecords,
  remindersEnabled,
  desktopReminders,
  replyReminders,
  onRemindersChange,
}: Props) {
  const { t, date, locale } = useI18n();
  const { report, failed, checking, refresh } = useReport(load);
  const [savingReminders, setSavingReminders] = useState(false);
  const [reminderError, setReminderError] = useState(false);
  async function toggleReminders() {
    if (savingReminders) return;
    setSavingReminders(true);
    setReminderError(false);
    try {
      await onRemindersChange(!remindersEnabled);
    } catch {
      setReminderError(true);
    } finally {
      setSavingReminders(false);
    }
  }
  const state =
    report?.enabled === false ? "disabled" : report?.state || "unknown";
  const ready = state === "running" && !failed;
  const needsAttention = failed || state === "degraded" || state === "paused";
  const cause = report?.reason && causes[report.reason];
  const headline = failed
    ? t("无法读取监控状态")
    : !report
      ? t("正在读取监控状态")
      : t(statuses[state] || "后台状态未知");
  const turns = records.filter(
    (row) =>
      row.client === "codex" &&
      row.phase === "final" &&
      (row.source === "live" || row.source === "import"),
  );
  const latest = turns.slice(0, 5);
  const alerts = report?.alerts;
  const number = (value?: number | null) =>
    value == null ? "—" : value.toLocaleString(locale);
  const stamp = (value?: string | null) =>
    value && Number.isFinite(Date.parse(value)) ? date(value) : "—";
  const shortDate = (value: string) =>
    Number.isFinite(Date.parse(value))
      ? new Date(value).toLocaleString(locale, {
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        })
      : "—";
  const [revision, refreshDetails] = useState(0);
  const [details, setDetails] = useState<Record<string, Row | null>>({});
  // Avoid rescoring when telemetry updates outside the visible history.
  const recentKeys = JSON.stringify(latest.map((r) => [r.id, r.updated_at]));
  useEffect(() => {
    const requests = new AbortController();
    const keys: [string, string][] = JSON.parse(recentKeys);
    void Promise.all(
      keys.map(async ([id]) => {
        try {
          const data = await loadRecord(id, requests.signal);
          return [id, data.id === id ? data : null];
        } catch {
          return [id, null];
        }
      }),
    ).then((entries) => {
      if (!requests.signal.aborted) setDetails(Object.fromEntries(entries));
    });
    return () => requests.abort();
  }, [loadRecord, recentKeys, revision]);
  // Only an unscoped overview follows the live feed. Never substitute the
  // latest record while a linked reply is loading or outside the recent five.
  const requestedId = query.get("reply")?.toLowerCase() ?? "";
  const pinned = !!requestedId;
  const current = pinned ? latest.find((r) => r.id === requestedId) : latest[0];
  const linked = useLinkedReply(
    current ? "" : requestedId,
    loadRecord,
    load,
    revision,
  );
  const row = current
    ? pinned && details[current.id] === undefined
      ? undefined
      : details[current.id] || current
    : linked.record;
  const history = linked.record ? [...latest, linked.record] : latest;
  const candidate = pinned ? (query.get("model") ?? "") : "";
  const finalScores = !pinned || !!candidate || query.get("score") === "final";
  const view = row && modelView(row, candidate, finalScores);
  const choose = (id: string) => location.replace(monitorHash(id));
  const mode = ready && connected ? "ready" : needsAttention ? "warn" : "idle";
  const [refreshState, setRefreshState] = useState<"busy" | "done" | "error">();
  useEffect(() => {
    if (!refreshState || refreshState === "busy") return;
    const timer = setTimeout(() => setRefreshState(undefined), 3000);
    return () => clearTimeout(timer);
  }, [refreshState]);
  const toggle = async () => {
    if (checking || refreshState === "busy") return;
    setRefreshState("busy");
    refreshDetails((n) => n + 1);
    const [ok, recordsOk] = await Promise.all([
      refresh(), refreshRecords().then(() => true, () => false),
    ]);
    setRefreshState(ok && recordsOk ? "done" : "error");
  };
  const anchor = Date.parse(report?.last_scan_at || "") || Date.now();
  const hour = 3600000;
  const start = Math.floor(anchor / hour) * hour - 23 * hour;
  const activity = Array<number>(24).fill(0);
  for (const row of turns) {
    const i = Math.floor((Date.parse(row.observed_at) - start) / hour);
    if (i >= 0 && i < activity.length) activity[i]++;
  }
  const peak = Math.max(1, ...activity);
  return (
    <div className="mh-page">
      <main className="mh-main">
        <div className="mh-heading">
          <div className="mh-status" data-tone={mode}>
            <span className="mh-signal">{headline}</span>
            {pinned && (
              <button className="mh-text-link" onClick={() => choose("")}>
                {requestedId === latest[0]?.id
                  ? t("跟随最新回复")
                  : t("回到最新回复")}{" "}
                <Glyph name="back" size={16} />
              </button>
            )}
          </div>
          <div className="mh-stamp">
            <span role="status">
              {refreshState === "busy" ? t("正在刷新…") :
                refreshState === "done" ? t("已刷新") :
                refreshState === "error" ? (locale === "en" ? "Refresh incomplete" : "未能完整刷新") : <>
              {t("最近检查")}{" "}
              <time dateTime={report?.last_scan_at || undefined}>
                {stamp(report?.last_scan_at)}
              </time>
              </>}
            </span>
            <button
              className="mh-icon"
              type="button"
              disabled={checking || refreshState === "busy"}
              aria-busy={checking || refreshState === "busy"}
              onClick={toggle}
              title={t("刷新")}
              aria-label={t("刷新")}
            >
              <Glyph name="refresh" size={16} />
            </button>
          </div>
        </div>
        {(failed || (!ready && cause)) && (
          <div className="mh-notice" role="status">
            {failed
              ? t("请确认本机观测台服务已启动，再刷新状态。")
              : cause && t(cause)}
          </div>
        )}
        {row && view ? (
          <MatchPanel
            home
            row={row}
            view={view}
            onPick={(name) => location.replace(monitorHash(row.id, name, finalScores && !!row.caption_models?.length))}
            selected={pinned}
            pending={!!current && details[current.id] === undefined}
            failed={!!current && details[current.id] === null}
          />
        ) : pinned ? (
          <section className="mh-blank" role="status">
            <OrbitArt />
            <div>
              <h2>{t("已选回复")}</h2>
              <p>
                {t(current ? "正在读取这条回复的监控结果…" : linked.message)}
              </p>
            </div>
          </section>
        ) : (
          <section className="mh-blank">
            <OrbitArt />
            <div>
            <h2>
              {t(
                total > records.length
                  ? "当前页没有 Codex 回复"
                  : "暂无回复记录",
              )}
            </h2>
            {report && total <= records.length && (
              <p>{ready
                ? locale === "en"
                  ? "Start a new turn in Codex. Its record will appear here after the reply finishes."
                  : "在 Codex 里发一条新消息。回复完成后，星鉴会自动把记录显示在这里。"
                : state === "disabled" || state === "paused"
                  ? <a className="mh-text-link" href="#analysis-settings?section=monitor">
                      {locale === "en" ? "Check monitoring settings" : "查看监控设置"} <Glyph name="arrow" size={16}/>
                    </a>
                  : null}</p>
            )}
            </div>
          </section>
        )}
        <div className="mh-columns">
          <section className="mh-history">
            <div className="mh-section-head">
              <h2>
                {linked.record ? t("所选与最近的回复") : t("最近的 Codex 回复")}
              </h2>
            </div>
            {history.length ? (
              <div className="mh-history-table">
                <div className="mh-history-head" aria-hidden="true">
                  <span>{t("观测时间")}</span>
                  <span>{t("客户端配置")}</span>
                  <span>{t("匹配结果")}</span>
                  <span>{t("相对匹配度")}</span>
                </div>
                <ol>
                  {history.map((row) => {
                    const detail =
                      row === linked.record ? row : details[row.id];
                    const selected = (requestedId || latest[0]?.id) === row.id;
                    // Follow the active score source, keeping the leader even
                    // when a lower-ranked candidate is being inspected.
                    const summary =
                      selected && view?.caption ? view : recordSummary(detail || row);
                    const lead = summary.models[0];
                    const reported = summary.source === "reported";
                    const estimated = summary.source === "inferred";
                    const scope = !reported && detail && catalogScope(detail, selected ? view : undefined);
                    const caption = summary.multiple_reports
                      ? t("多个型号")
                      : reported || estimated
                        ? lead?.name
                        : detail === undefined
                          ? "…"
                          : t("证据不足");
                    const cells = (
                      <>
                        <time
                          dateTime={row.observed_at}
                          title={stamp(row.observed_at)}
                        >
                          {shortDate(row.observed_at)}
                        </time>
                        <span>
                          {row.metadata?.configured_model || t("未记录")}
                        </span>
                        <span className="mh-result">
                          {scope ? t(scope.title) : caption}
                          {!scope && !summary.multiple_reports &&
                            lead?.gray &&
                            t("【灰测】")}
                        </span>
                        <span className="mh-value">
                          {reported
                            ? t("服务端报告")
                            : !scope && estimated && lead?.percent != null
                              ? lead.percent + "%"
                              : "—"}
                        </span>
                      </>
                    );
                    return (
                      <li key={row.id} data-current={selected}>
                        {selected ? (
                          <span className="mh-preview" aria-current="true">
                            {cells}
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="mh-preview"
                            onClick={() => {
                              choose(row === latest[0] ? "" : row.id);
                              const top = document
                                .querySelector(".mh-heading")
                                ?.getBoundingClientRect().top;
                              if (top && top < -10)
                                window.scrollTo({
                                  top: 0,
                                  behavior: matchMedia(
                                    "(prefers-reduced-motion: reduce)",
                                  ).matches
                                    ? "instant"
                                    : "smooth",
                                });
                            }}
                          >
                            {cells}
                          </button>
                        )}
                      </li>
                    );
                  })}
                </ol>
              </div>
            ) : (
              <p>{t("等待新的 Codex 回复")}</p>
            )}
          </section>
          <section className="mh-monitor">
            <div className="mh-section-head">
              <h2>{t("采集动态")}</h2>
            </div>
            <dl className="mh-metrics">
              <div>
                <dt>{t("已记录对话")}</dt>
                <dd>{number(report?.coverage?.threads)}</dd>
              </div>
              <div>
                <dt>{t("已记录回复")}</dt>
                <dd>{number(report?.coverage?.turns)}</dd>
              </div>
            </dl>
            <div className="mh-activity">
              <div
                className="mh-hourly"
                aria-label={t("当前页内每小时的 Codex 回复数")}
                role="img"
              >
                {activity.map((val, i) => (
                  <i
                    key={i}
                    title={
                      shortDate(new Date(start + i * hour).toISOString()) +
                      " · " +
                      val
                    }
                  >
                    <span
                      style={{
                        height: (val / peak) * 100 + "%",
                        animationDelay: i * 0.026 + "s",
                      }}
                    />
                  </i>
                ))}
              </div>
              <small>
                {t("近 24 小时")} · {t("每小时回复数")}
                {total > records.length && " · " + t("仅统计本页记录")}
              </small>
            </div>
            <div className="mh-watch">
              <button
                type="button"
                role="switch"
                aria-checked={remindersEnabled}
                aria-label={t("模型变化提醒")}
                title={remindersEnabled
                  ? t("关闭桌面和回复提醒，保留监控记录")
                  : t("开启桌面和回复提醒")}
                disabled={savingReminders}
                onClick={toggleReminders}
              >
                <Glyph name="bell" size={18} />
                {t("模型变化提醒")}
                <span>{savingReminders
                  ? t("保存中…")
                  : remindersEnabled ? t("已开启") : t("已静音")}</span>
                <i aria-hidden="true" />
              </button>
              {reminderError && (
                <small role="alert">{t("提醒设置保存失败，请重试。")}</small>
              )}
              {!remindersEnabled ? (
                <small>{t("桌面和回复提醒已关闭，仍可查看变化记录。")}</small>
              ) : !desktopReminders && !replyReminders ? (
                <a href="#analysis-settings?section=alerts">{locale === "en" ? "Both channels are off. Choose where to get alerts." : "两个提醒渠道都已关闭，选择接收方式"}</a>
              ) : !alerts?.length && (
                <small>{alerts ? t("暂无提醒") : t("正在读取提醒…")}</small>
              )}
            </div>
            {remindersEnabled && desktopReminders && dashboardOnly(report?.delivery) && (
              <p className="delivery-notice">
                {t("桌面通知暂不可用，请在这里查看提醒。")}
              </p>
            )}
            {alerts?.length ? (
              <div className="mh-alerts">
                {alerts.slice(0, 3).map((a) => (
                  <article key={a.id}>
                    <strong>
                      {alertTitles[a.kind]
                        ? t(alertTitles[a.kind])
                        : a.title || t("提醒")}
                      {a.source === "model_catalog" &&
                        typeof a.evidence?.model === "string" &&
                        " · " + a.evidence.model}
                    </strong>
                    <time dateTime={a.time || undefined}>{stamp(a.time)}</time>
                  </article>
                ))}
                <a className="mh-text-link" href="#analysis-monitor">
                  {t("查看提醒依据")} <Glyph name="arrow" size={16} />
                </a>
              </div>
            ) : null}
          </section>
        </div>
        <MonitorGuide interval={ready ? report?.interval_seconds : undefined} />
      </main>
    </div>
  );
}
