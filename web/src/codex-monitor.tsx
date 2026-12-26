import { Fragment, memo, useEffect, useRef, useState } from "react";
import { useI18n, type Key } from "./i18n";
import "./codex-monitor.css";

type Fields = Record<string, unknown>;
type AlertItem = {
  id: string | number;
  kind: string;
  time?: string | null;
  title?: string;
  source?: string;
  evidence?: Fields;
};
export type MonitorReport = {
  enabled: boolean;
  running?: boolean;
  state?: string;
  reason?: string | null;
  last_scan_at?: string | null;
  started_at?: string | null;
  interval_seconds?: number | null;
  coverage?: {
    threads?: number | null;
    turns?: number | null;
    background_turns?: number | null;
  };
  alerts?: AlertItem[];
  delivery?: {
    mode?: string | null;
    available?: boolean | null;
    last_error?: string | null;
  };
};
type Loader = (signal: AbortSignal) => Promise<MonitorReport>;

const stateKeys: Record<string, Key> = {
  disabled: "后台监控已关闭",
  starting: "启动中",
  running: "检查正常",
  paused: "扫描已暂停",
  degraded: "后台检查异常",
};
const reasonKeys: Record<string, Key> = {
  capture_paused: "采集开关已关闭。",
  codex_paused: "Codex 只读采集已关闭。",
  privacy_settings: "后台采集要求关闭原文和语义向量保存。",
  source_unavailable: "会话来源当前不可用。",
  scan_error: "最近一次扫描失败。",
  evaluation_error: "最近一次评估失败。",
  features_paused: "行为特征提取已暂停。",
  stale_heartbeat: "后台状态已超过预期更新时间。",
};
const deliveryModes: Record<string, Key> = {
  windows_toast: "Windows 系统通知（Toast）",
  windows_desktop: "Windows 桌面卡片",
  dashboard: "仅在面板显示",
};
const deliveryErrors: Record<string, Key> = {
  unsupported_platform: "当前平台未提供 Windows 通知。",
  notification_timeout: "系统通知请求超时。",
  windows_notification_error: "Windows 未能发送通知。",
  not_registered: "本机通知渠道尚未注册。",
  registration_conflict: "本机通知渠道注册冲突。",
  notifications_disabled: "系统通知已关闭。",
  invalid_alert: "提醒记录格式无效。",
  invalid_local_port: "本机面板端口无效。",
  delivery_failed: "最近一次通知发送失败。",
  quiet_mode: "系统当前暂停桌面提醒，可能处于勿扰或全屏状态。",
  quiet_status_unavailable: "无法可靠读取本机勿扰状态，桌面卡片已暂停。",
  desktop_session_unavailable: "当前没有可显示卡片的交互式桌面。",
};
export function dashboardOnly(delivery: MonitorReport["delivery"]) {
  return (
    delivery?.last_error === "not_registered" &&
    !(delivery.mode === "windows_desktop" && delivery.available)
  );
}

export const modelAlertKeys: Record<string, Key> = {
  digital_preference_change: "两次数字测试最像的模型不同",
  digital_retest_mismatch: "数字复测与请求型号不符",
  backend_fingerprint_change: "同一型号的后端指纹发生变化",
  reported_mismatch: "服务端报告与请求或配置不符",
  response_mismatch: "响应体标识与请求或配置不符",
  suspected_fingerprint_mismatch: "连续回复的指纹偏向其他型号（推测）",
  fingerprint_trend: "多轮指纹偏离，建议核对",
  reported_fingerprint_trend: "回报与多轮指纹有差异",
  gray_model_observed: "首次观察到灰测型号",
  gray_catalog_added: "本机模型目录新增灰测标记",
  gray_catalog_released: "本机模型目录显示灰测转正式",
};
const alertKeys: Record<string, Key> = {
  ...modelAlertKeys,
  difference_observed: "同配置跨周行为出现差异",
  same_name_change: "同一型号的固定题表现有变化",
  suspected_routing_change: "持续文本特征提示路由变化",
  reported_reroute: "客户端报告重路由",
  reported_switch: "客户端报告模型标识切换",
};
const sourceKeys: Record<string, Key> = {
  response_metadata: "服务端响应字段",
  reply_fingerprint: "回复指纹",
  model_catalog: "型号目录",
  weekly_behavior: "每周行为检验",
  fixed_probe: "同名灰测",
  numeric_probe: "数字指纹",
  behavior_classifier: "文本行为分类器",
  codex_event: "Codex 客户端事件",
};
const fieldKeys: Record<string, Key> = {
  requested: "对照型号",
  response_model: "响应体",
  model: "模型",
  from_fingerprint: "上次指纹",
  prior_lead: "上次更像",
  current_lead: "本次更像",
  to_fingerprint: "本次指纹",
  basis: "标识来源",
  min_share: "最低匹配度",
  min_margin: "最小领先幅度",
  direction_rate: "偏离方向一致率",
  mean_evidence: "平均证据值",
  prior_start: "前窗起点（UTC）",
  recent_start: "后窗起点（UTC）",
  week_end: "后窗终点（UTC）",
  tested_groups: "满足可比条件的组",
  flagged_groups: "检出差异的组",
  weekly_alpha: "每周显著性水平",
  from_model: "原标识",
  to_model: "新标识",
  reroute_count: "记录的重路由次数",
  configured: "客户端配置",
  effort: "推理强度",
  client_version: "客户端版本",
  reported: "独立报告标识",
  candidate: "推测候选",
  support_n: "支持样本数",
  reference_n: "参考样本数",
  e_value: "序贯 e 值",
  threshold: "判定阈值",
  classifier_version: "分类器版本",
};

export function useReport(load: Loader) {
  const [report, setReport] = useState<MonitorReport>();
  const [failed, setFailed] = useState(false);
  const [checking, setChecking] = useState(false);
  const refresh = useRef<() => Promise<boolean | undefined>>(async () => undefined);
  useEffect(() => {
    let active = true,
      timer = 0,
      nextAt = 0;
    let flight: AbortController | undefined;
    let signature = "";
    let delay = 60_000;
    function schedule() {
      window.clearTimeout(timer);
      if (active && !document.hidden)
        timer = window.setTimeout(
          () => void read(false),
          Math.max(0, nextAt - Date.now()),
        );
    }
    async function read(manual: boolean) {
      if (!active || flight || document.hidden) return;
      window.clearTimeout(timer);
      const controller = new AbortController();
      flight = controller;
      const timeout = window.setTimeout(() => controller.abort(), 12000);
      if (manual) setChecking(true);
      try {
        const next = await load(controller.signal);
        if (typeof next?.enabled !== "boolean") throw Error("shape");
        if (!active) return;
        const key = JSON.stringify(next);
        if (key !== signature) {
          signature = key;
          setReport(next);
        }
        setFailed(false);
        delay = Math.max(30, Math.min(120, next.interval_seconds || 60)) * 1000;
        return true;
      } catch {
        if (active) setFailed(true);
        return false;
      } finally {
        flight = undefined;
        window.clearTimeout(timeout);
        if (active) {
          setChecking(false);
          nextAt = Date.now() + delay;
          schedule();
        }
      }
    }
    refresh.current = () => read(true);
    document.addEventListener("visibilitychange", schedule);
    void read(true);
    return () => {
      active = false;
      flight?.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", schedule);
    };
  }, [load]);
  return { report, failed, checking, refresh: () => refresh.current() };
}

function Evidence({ alert }: { alert: AlertItem }) {
  const { t, locale } = useI18n();
  const number = new Intl.NumberFormat(locale, { maximumSignificantDigits: 5 });
  const utc = new Intl.DateTimeFormat(locale, {
    timeZone: "UTC",
    year: "numeric",
    month: "short",
    day: "numeric",
  });
  const fields = alert.evidence || {};
  const reportedTrend = alert.kind === "reported_fingerprint_trend";
  function value(key: string, item: unknown) {
    if (key === "basis") {
      if (item === "reported") return t("服务端报告");
      if (item === "requested") return t("本轮请求");
      if (item === "configured") return t("客户端配置");
      if (item === "response_body") return t("响应体");
      if (item === "release_stage") return t("目录发布阶段");
      if (item === "is_gray_test") return t("目录灰测标记");
      if (item === "display_name") return t("目录显示名称");
      if (item === "model_name") return t("目录型号名称");
      return "—";
    }
    if (key === "min_share" || key === "min_margin" || key === "direction_rate") {
      const lower =
        key === "min_margin" && (alert.kind === "fingerprint_trend" || reportedTrend)
          ? -1
          : 0;
      if (typeof item !== "number" || !(item >= lower && item <= 1)) return "—";
      const n = (item * 100).toLocaleString(locale, {
        maximumFractionDigits: 1,
      });
      return key === "min_margin" ? t("{n} 个百分点", { n }) : n + "%";
    }
    if (typeof item === "number" && Number.isFinite(item))
      return number.format(item);
    if (typeof item !== "string" || !item) return "—";
    if (
      ["week_end", "prior_start", "recent_start"].includes(key) &&
      Number.isFinite(Date.parse(item))
    )
      return utc.format(new Date(item));
    return item;
  }
  const present = Object.entries(fieldKeys).filter(
    ([key]) =>
      typeof fields[key] === "string" || typeof fields[key] === "number",
  );
  const groups: Fields[] = Array.isArray(fields.groups)
    ? fields.groups.filter(
        (g) => g && typeof g === "object" && !Array.isArray(g),
      )
    : [];
  return (
    <div className="monitor-evidence">
      {alert.kind === "digital_retest_mismatch" && (
        <p>{t("三题结果稳定，指向其他型号。复测是独立请求，不能证明原回复换模。")}</p>
      )}
      {alert.kind === "digital_preference_change" && (
        <p>{t("两次各测了三道数字题，最像的模型不同。这不能证明日常聊天换了模型。")}</p>
      )}
      {alert.kind === "same_name_change" && fields.risk === "early" && (
        <p>{t("连续两份固定题答卷都偏离了原参照，且偏向同一组指纹。请核对整组结果，尚不能确认换模。")}</p>
      )}
      {alert.kind === "backend_fingerprint_change" && (
        <p>
          {fields.returning === true && t("指纹回到了此前见过的值。")}
          {t("请求和回报的型号没变。后端配置可能有调整，无法据此确认换模或降级。")}
        </p>
      )}
      {alert.kind === "fingerprint_trend" && (
        <p>{t("缺少最终回报，仅根据回复特征提示核对。")}</p>
      )}
      {reportedTrend && (
        <p>{t("最终响应体回报与请求或配置一致。多轮回复特征存在差异，仅供核对，无法据此判断实际路由。")}</p>
      )}
      {present.length > 0 && (
        <dl>
          {present.map(([key, label]) => (
            <Fragment key={key}>
              <dt>{t(reportedTrend && key === "requested" ? "最终回报" : label)}</dt>
              <dd>{value(key, fields[key])}</dd>
            </Fragment>
          ))}
        </dl>
      )}
      {groups.length > 0 && (
        <div
          className="study-scroll"
          tabIndex={0}
          role="region"
          aria-label={t("匹配组的检验依据")}
        >
          <table aria-label={t("匹配组的检验依据")}>
            <thead>
              <tr>
                <th scope="col">
                  {t("客户端配置")}
                  <small>
                    {t("推理强度")} · {t("客户端版本")}
                  </small>
                </th>
                <th scope="col">{t("每窗纳入线程数")}</th>
                <th scope="col">p</th>
                <th scope="col">{t("组内显著性水平")}</th>
                <th scope="col">{t("能量统计量")}</th>
              </tr>
            </thead>
            <tbody>
              {groups.map((g, i) => (
                <tr key={i}>
                  <th scope="row">
                    {value("configured_model", g.configured_model)}
                    <small>
                      {value("reasoning_effort", g.reasoning_effort)} ·{" "}
                      {value("client_version", g.client_version)}
                    </small>
                  </th>
                  {["used_per_week", "p_value", "alpha", "energy"].map(
                    (key) => (
                      <td key={key}>{value(key, g[key])}</td>
                    ),
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!present.length && !groups.length && (
        <p>{t("该提醒缺少可展示的结构化依据。")}</p>
      )}
    </div>
  );
}

export const CodexMonitor = memo(function CodexMonitor({
  load,
  openRequest,
}: {
  load: Loader;
  openRequest: number;
}) {
  const { t, date, locale } = useI18n();
  const { report, failed, checking, refresh } = useReport(load);
  const container = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [selected, setSelected] = useState<string | number | null>(null);
  const openFirst = useRef(false);
  const alerts = report?.alerts;
  const visibleAlerts = expanded ? alerts : alerts?.slice(0, 1);
  useEffect(() => {
    if (!openRequest) return;
    setExpanded(true);
    openFirst.current = true;
    container.current?.scrollIntoView({ block: "start" });
    container.current?.focus({ preventScroll: true });
  }, [openRequest]);
  useEffect(() => {
    if (openFirst.current && alerts?.length) {
      setSelected(alerts[0].id);
      openFirst.current = false;
    }
  }, [alerts, openRequest]);
  const count = (n: number | null | undefined) =>
    n == null ? "—" : n.toLocaleString(locale);
  const stamp = (v: string | null | undefined) =>
    v && Number.isFinite(Date.parse(v)) ? date(v) : "—";
  const state =
    report?.enabled === false ? "disabled" : report?.state || "unknown";
  const reason = report?.reason;
  const delivery = report?.delivery;
  return (
    <div
      id="codex-monitor"
      className="codex-monitor"
      ref={container}
      tabIndex={-1}
      role="region"
      aria-label={t("Codex 后台监控")}
    >
      <div className="monitor-heading">
        <div>
          <h3>{t("Codex 后台监控")}</h3>
          {report && !failed && (
            <strong
              className={
                "monitor-state " +
                (state === "running"
                  ? "ready"
                  : state === "degraded"
                    ? "warn"
                    : "")
              }
            >
              {t(stateKeys[state] || "后台状态未知")}
            </strong>
          )}
        </div>
        <button onClick={refresh} disabled={checking} aria-busy={checking}>
          {t(checking ? "正在刷新…" : "检查后台状态")}
        </button>
      </div>
      {failed ? (
        <p role="alert">{t("无法读取后台状态，请重试。")}</p>
      ) : !report ? (
        <p role="status">{t("读取后台状态中…")}</p>
      ) : (
        <>
          {reason && (
            <p>{reasonKeys[reason] ? t(reasonKeys[reason]) : reason}</p>
          )}
          {state !== "disabled" && report.coverage?.turns === 0 && (
            <p>{t("当前主会话样本不足。")}</p>
          )}
          <dl className="monitor-summary">
            <div>
              <dt>{t("最近检查")}</dt>
              <dd>
                {report.last_scan_at
                  ? stamp(report.last_scan_at)
                  : t("尚未完成检查")}
              </dd>
            </div>
            <div>
              <dt>{t("已覆盖主线程")}</dt>
              <dd>{count(report.coverage?.threads)}</dd>
            </div>
            <div>
              <dt>{t("已覆盖轮次")}</dt>
              <dd>{count(report.coverage?.turns)}</dd>
            </div>
            <div>
              <dt>{t("启用后后台特征轮次")}</dt>
              <dd>{count(report.coverage?.background_turns)}</dd>
            </div>
          </dl>
          {dashboardOnly(delivery) && (
            <p className="delivery-notice">
              {t("桌面通知暂不可用，请在这里查看提醒。")}
            </p>
          )}
          <details className="monitor-settings">
            <summary>{t("运行与通知详情")}</summary>
            <dl>
              <dt>{t("后台任务")}</dt>
              <dd>
                {report.enabled ? t("已启用") : t("未启用")} ·{" "}
                {typeof report.running === "boolean"
                  ? t(report.running ? "运行中" : "未运行")
                  : "—"}
              </dd>
              <dt>{t("本次监控起点")}</dt>
              <dd>{stamp(report.started_at)}</dd>
              <dt>{t("检查间隔")}</dt>
              <dd>
                {report.interval_seconds != null
                  ? t("{n} 秒", { n: count(report.interval_seconds) })
                  : "—"}
              </dd>
              <dt>{t("通知方式")}</dt>
              <dd>
                {dashboardOnly(delivery)
                  ? t("仅在面板显示")
                  : delivery?.mode &&
                      Object.hasOwn(deliveryModes, delivery.mode)
                    ? t(deliveryModes[delivery.mode])
                    : "—"}
              </dd>
              <dt>{t("本机通知渠道")}</dt>
              <dd>
                {typeof delivery?.available === "boolean"
                  ? t(delivery.available ? "可用" : "不可用")
                  : "—"}
              </dd>
              {delivery?.last_error && (
                <>
                  <dt>{t("通知错误")}</dt>
                  <dd>
                    {deliveryErrors[delivery.last_error]
                      ? t(deliveryErrors[delivery.last_error])
                      : delivery.last_error}
                  </dd>
                </>
              )}
            </dl>
          </details>
          <div className="monitor-alerts">
            {alerts && alerts.length > 1 ? (
              <button
                className="monitor-disclosure"
                aria-expanded={expanded}
                onClick={() => {
                  openFirst.current = false;
                  setExpanded((v) => !v);
                }}
              >
                {t("最近提醒")} · {count(alerts?.length)}
              </button>
            ) : (
              <h4>
                {t("最近提醒")} · {count(alerts?.length)}
              </h4>
            )}
            <div>
              {visibleAlerts?.map((a) => (
                <article key={a.id}>
                  <button
                    className="monitor-alert"
                    aria-expanded={selected === a.id}
                    onClick={() =>
                      setSelected((v) => (v === a.id ? null : a.id))
                    }
                  >
                    <span>
                      <strong>
                        {alertKeys[a.kind]
                          ? t(alertKeys[a.kind])
                          : a.title || t("提醒")}
                      </strong>
                      <small>
                        {a.source
                          ? sourceKeys[a.source]
                            ? t(sourceKeys[a.source])
                            : a.source
                          : "—"}
                      </small>
                    </span>
                    <time dateTime={a.time || undefined}>{stamp(a.time)}</time>
                  </button>
                  {selected === a.id && <Evidence alert={a} />}
                </article>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
});
