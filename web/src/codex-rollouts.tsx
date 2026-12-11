import { useEffect, useState } from "react";
import { useI18n } from "./i18n";

type Count = number | null;
type Scalar = string | number | boolean | null;
type WeeklyBehavior = {
  status?: "insufficient" | "difference_observed" | "no_detected_difference";
  reason?: string | null;
  prior_threads?: Count;
  recent_threads?: Count;
  tested_groups?: Count;
  flagged_groups?: Count;
  prior_start?: string | null;
  recent_start?: string | null;
  week_end?: string | null;
};
type Signal = {
  kind: "assignment_change" | "assignment_observed" | "explicit_rollout";
  experiment: string | null;
  previous: Scalar;
  value: Scalar;
  time: string | null;
  time_end?: string | null;
  version: string | null;
  configured: string | null;
  effort: string | null;
  source_field: string | null;
};
type Report = {
  enabled?: true;
  summary: {
    observed_turns: Count;
    explicit_turns: Count;
    changes: Count;
    first_seen: string | null;
    coverage_start: string | null;
  };
  signals: Signal[];
  coverage: { eligible_turns: Count; audited_turns: Count };
  behavior: { suspected: Count; reported_switches: Count };
  model_behavior?: WeeklyBehavior | null;
  thread_notifications?: {
    threads: Count;
    enrolled_threads: Count;
    not_enrolled_threads: Count;
    conflicting_threads: Count;
    source_field: string | null;
    experiment: string | null;
  };
  markers?: {
    audited_turns: Count;
    present_turns: Count;
    comparable_pairs: Count;
    changes: Count;
    items: {
      time: string | null;
      version: string | null;
      configured: string | null;
      effort: string | null;
      previous: string | null;
      value: string | null;
    }[];
  };
  limits: string[];
};
function scalar(value: Scalar) {
  return value === null || value === undefined || value === ""
    ? "—"
    : String(value);
}
function localDigest(value: string | null) {
  return typeof value === "string" && /^[0-9a-f]{12}$/.test(value)
    ? value
    : "—";
}
function BehaviorWindows({ data }: { data: WeeklyBehavior }) {
  const { t, locale } = useI18n();
  const numbers = new Intl.NumberFormat(locale);
  const dates = new Intl.DateTimeFormat(locale, {
    timeZone: "UTC",
    year: "numeric",
    month: "short",
    day: "numeric",
  });
  const n = (v?: Count) => (v != null ? numbers.format(v) : "—");
  const day = (v?: string | null) =>
    v && Number.isFinite(Date.parse(v)) ? dates.format(new Date(v)) : "—";
  return (
    <div className="weekly-behavior">
      <h4>{t("同配置跨周行为对照")}</h4>
      <strong>
        {data.status === "difference_observed"
          ? t("观测到同配置行为分布变化")
          : data.status === "no_detected_difference"
            ? t("未检出同配置行为分布变化")
            : t("跨周对照证据不足")}
      </strong>
      {data.reason === "panel_changed" && (
        <p>{t("已检验周的样本发生变动。本周不再计算新的检验结论。")}</p>
      )}
      {data.reason === "concurrent_updates" && (
        <p>{t("采集期间数据有更新，请刷新后再看本周结果。")}</p>
      )}
      <p>
        {t(
          "线程数包含各窗口的可用样本，每个线程至多贡献一次。组数只计满足样本量和检验预算的匹配组。差异值得进一步核对，未检出差异也不能排除灰测。",
        )}
      </p>
      <small>{t("窗口采用 UTC 周一零点作为边界，包含起点，不含终点。")}</small>
      <dl className="study-latest">
        <div>
          <dt>{t("前一窗口独立线程")}</dt>
          <dd>{n(data.prior_threads)}</dd>
          <small>
            {day(data.prior_start)} – {day(data.recent_start)}
          </small>
        </div>
        <div>
          <dt>{t("后一窗口独立线程")}</dt>
          <dd>{n(data.recent_threads)}</dd>
          <small>
            {day(data.recent_start)} – {day(data.week_end)}
          </small>
        </div>
        <div>
          <dt>{t("满足可比条件的组")}</dt>
          <dd>{n(data.tested_groups)}</dd>
        </div>
        <div>
          <dt>{t("检出差异的组")}</dt>
          <dd>{n(data.flagged_groups)}</dd>
        </div>
      </dl>
    </div>
  );
}
type RolloutResponse = Report | { enabled: false };
export function CodexRollouts({
  load,
}: {
  load: () => Promise<RolloutResponse>;
}) {
  const { t, date, locale } = useI18n();
  const [report, setReport] = useState<RolloutResponse>();
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [request, setRequest] = useState(0);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setFailed(false);
    load()
      .then((data) => {
        if (data?.enabled === false) {
          if (active) setReport({ enabled: false });
          return;
        }
        if (
          !data?.summary ||
          !data.coverage ||
          !data.behavior ||
          !Array.isArray(data.signals)
        )
          throw Error("shape");
        if (active) setReport(data);
      })
      .catch(() => {
        if (active) setFailed(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [load, request]);
  const number = new Intl.NumberFormat(locale);
  const count = (v: Count) => (typeof v === "number" ? number.format(v) : "—");
  const stamp = (v: string | null) =>
    v && Number.isFinite(Date.parse(v)) ? date(v) : "—";
  const kinds = {
    assignment_change: t("分配值发生变化"),
    assignment_observed: t("观测到分配值"),
    explicit_rollout: t("明确的发布事件"),
  };
  const limits: Record<string, string> = {
    client_visible_only: t("仅观察客户端可见字段。"),
    absence_is_not_control: t("缺少分配记录无法证明属于对照组。"),
    behavior_is_not_assignment: t("行为异常无法确认实验分配。"),
    incomplete_parser_coverage: t("部分轮次未由支持实验字段的解析器检查。"),
    incomplete_context: t("部分记录缺少可比较的上下文。"),
    ambiguous_order: t("部分记录无法确定先后顺序。"),
    signal_list_truncated: t("当前列表仅显示部分证据。"),
  };
  return (
    <div className="rollout-panel">
      <div className="study-heading">
        <h3>{t("灰测线索")}</h3>
        <button onClick={() => setRequest((n) => n + 1)} disabled={loading}>
          {t("刷新线索")}
        </button>
      </div>
      <p>
        {t(
          "实验分配只对应日志中命名的产品功能。压缩兼容标识、行为变化和响应速度都不能单独证明账号进入模型灰测或后端已切换。",
        )}
      </p>
      {loading && <p role="status">{t("正在读取灰测线索…")}</p>}
      {failed && (
        <p role="alert">{t("未能刷新灰测线索，已有快照可能过期。")}</p>
      )}
      {report?.enabled === false && (
        <p role="status">{t("Codex 灰测线索检测已暂停。")}</p>
      )}
      {report && report.enabled !== false && (
        <>
          <div className="rollout-verdict">
            <strong>{t("模型灰测证据不足")}</strong>
            <span>{t("无法从这些记录判定账号是否参与底层模型灰测。")}</span>
          </div>
          {report.model_behavior && (
            <BehaviorWindows data={report.model_behavior} />
          )}
          <h4>{t("轮次中的产品实验")}</h4>
          {(report.summary.explicit_turns ?? 0) > 0 && (
            <strong>
              {(report.summary.changes ?? 0) > 0
                ? t("已记录显式分配变更")
                : t("已记录显式实验线索")}
            </strong>
          )}
          <p>
            {report.coverage.eligible_turns === 0
              ? t("没有符合范围的完整轮次。")
              : report.coverage.audited_turns === 0
                ? t("现有轮次缺少可审核的字段记录。")
                : (report.summary.explicit_turns ?? 0) === 0
                  ? t("已检查范围内未发现显式线索，仍可能存在不可见的分配。")
                  : t(
                      "这里记录客户端可见的值和事件，无法判定服务端实验的影响范围。",
                    )}
          </p>
          <dl className="study-latest">
            <div>
              <dt>{t("完整轮次")}</dt>
              <dd>{count(report.summary.observed_turns)}</dd>
            </div>
            <div>
              <dt>{t("已检查 / 符合范围")}</dt>
              <dd>
                {count(report.coverage.audited_turns)} /{" "}
                {count(report.coverage.eligible_turns)}
              </dd>
            </div>
            <div>
              <dt>{t("有显式线索的轮次")}</dt>
              <dd>{count(report.summary.explicit_turns)}</dd>
            </div>
            <div>
              <dt>{t("分配变更次数")}</dt>
              <dd>{count(report.summary.changes)}</dd>
            </div>
          </dl>
          <div className="rollout-dates">
            <small>
              {t("可检查范围起点")} · {stamp(report.summary.coverage_start)}
            </small>
            <small>
              {t("最早显式线索")} · {stamp(report.summary.first_seen)}
            </small>
          </div>
          {report.signals.length > 0 && (
            <>
              <h4>{t("按时间查看显式证据")}</h4>
              <small>
                {t(
                  "按最近观测优先排列，最多展示 200 条。仅在同会话、版本、配置和强度可比且时间有严格先后时记录分配变更。",
                )}
              </small>
              <div
                className="study-scroll"
                role="region"
                tabIndex={0}
                aria-label={t("按时间查看显式证据")}
              >
                <table aria-label={t("按时间查看显式证据")}>
                  <thead>
                    <tr>
                      <th scope="col">{t("观测时间")}</th>
                      <th scope="col">{t("线索类型")}</th>
                      <th scope="col">{t("实验标识")}</th>
                      <th scope="col">{t("先前值")}</th>
                      <th scope="col">{t("观测值")}</th>
                      <th scope="col">{t("来源字段")}</th>
                      <th scope="col">
                        {t("客户端配置")}
                        <small>
                          {t("推理强度")} · {t("客户端版本")}
                        </small>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.signals.map((s, i) => (
                      <tr key={i}>
                        <th scope="row">
                          {stamp(s.time)}
                          {s.time_end && s.time_end !== s.time && (
                            <small>– {stamp(s.time_end)}</small>
                          )}
                        </th>
                        <td>{kinds[s.kind] ?? s.kind}</td>
                        <td>{s.experiment || "—"}</td>
                        <td>{scalar(s.previous)}</td>
                        <td>{scalar(s.value)}</td>
                        <td>
                          <code>{s.source_field || "—"}</code>
                        </td>
                        <td>
                          {s.configured || "—"}
                          <small>
                            {s.effort || "—"} · {s.version || "—"}
                          </small>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {report.thread_notifications && (
            <div className="rollout-notifications">
              <h4>{t("Daybreak 线程通知")}</h4>
              <p>
                {t(
                  "操作者提供的通知仅描述 Daybreak 功能登记，按主线程汇总。线程证据不增加显式轮次数，也不能用于判定模型灰测。",
                )}
              </p>
              <dl className="study-latest">
                <div>
                  <dt>{t("有通知的线程")}</dt>
                  <dd>{count(report.thread_notifications.threads)}</dd>
                </div>
                <div>
                  <dt>{t("出现已登记值")}</dt>
                  <dd>{count(report.thread_notifications.enrolled_threads)}</dd>
                </div>
                <div>
                  <dt>{t("出现未登记值")}</dt>
                  <dd>
                    {count(report.thread_notifications.not_enrolled_threads)}
                  </dd>
                </div>
                <div>
                  <dt>{t("两种值均出现")}</dt>
                  <dd>
                    {count(report.thread_notifications.conflicting_threads)}
                  </dd>
                </div>
              </dl>
              <p>
                {t(
                  "同一线程可出现在两个登记计数中。缺少时间证据时无法判定状态转换。",
                )}
              </p>
              <div className="rollout-dates">
                <small>
                  {t("实验标识")} ·{" "}
                  <code>{report.thread_notifications.experiment || "—"}</code>
                </small>
                <small>
                  {t("来源字段")} ·{" "}
                  <code>{report.thread_notifications.source_field || "—"}</code>
                </small>
              </div>
            </div>
          )}
          {report.markers && (
            <div className="rollout-markers">
              <h4>{t("上下文压缩兼容配置标识")}</h4>
              <p>
                {t(
                  "比较同一会话内相邻可比轮次的 model_info.comp_hash。仅展示本机可比的 12 位摘要。此标识反映上下文压缩配置的兼容性，无法据此推断实验分组或模型身份。",
                )}
              </p>
              <dl className="study-latest">
                <div>
                  <dt>{t("已检查兼容标识的轮次")}</dt>
                  <dd>{count(report.markers.audited_turns)}</dd>
                </div>
                <div>
                  <dt>{t("带兼容标识的轮次")}</dt>
                  <dd>{count(report.markers.present_turns)}</dd>
                </div>
                <div>
                  <dt>{t("可比相邻轮次对")}</dt>
                  <dd>{count(report.markers.comparable_pairs)}</dd>
                </div>
                <div>
                  <dt>{t("兼容标识变化次数")}</dt>
                  <dd>{count(report.markers.changes)}</dd>
                </div>
              </dl>
              {report.markers.items?.length > 0 ? (
                <div
                  className="study-scroll"
                  tabIndex={0}
                  role="region"
                  aria-label={t("兼容标识变化明细")}
                >
                  <table aria-label={t("兼容标识变化明细")}>
                    <thead>
                      <tr>
                        <th scope="col">{t("观测时间")}</th>
                        <th scope="col">{t("先前摘要")}</th>
                        <th scope="col">{t("当前摘要")}</th>
                        <th scope="col">{t("客户端配置")}</th>
                        <th scope="col">{t("推理强度")}</th>
                        <th scope="col">{t("客户端版本")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {report.markers.items.map((m, i) => (
                        <tr key={i}>
                          <th scope="row">{stamp(m.time)}</th>
                          <td>
                            <code>{localDigest(m.previous)}</code>
                          </td>
                          <td>
                            <code>{localDigest(m.value)}</code>
                          </td>
                          <td>{m.configured ?? "—"}</td>
                          <td>{m.effort ?? "—"}</td>
                          <td>{m.version ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <small>
                  {report.markers.comparable_pairs === 0
                    ? t("没有可比较的相邻轮次，兼容标识变化未知。")
                    : t("当前快照没有兼容标识变化明细。")}
                </small>
              )}
            </div>
          )}
          <div className="rollout-context">
            <h4>{t("辅助观察")}</h4>
            <span>
              {t("疑似行为变化轮次")} <b>{count(report.behavior.suspected)}</b>
            </span>
            <span>
              {t("报告标识切换轮次")}{" "}
              <b>{count(report.behavior.reported_switches)}</b>
            </span>
            <small>
              {t(
                "这些计数覆盖同一完整轮次范围，可与实验字段互不重叠，不计入显式分配变更。",
              )}
            </small>
          </div>
          {report.limits?.length > 0 && (
            <details>
              <summary>{t("证据范围与限制")}</summary>
              <ul>
                {report.limits.map((v, i) => (
                  <li key={i}>{limits[v] ?? v}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </div>
  );
}
