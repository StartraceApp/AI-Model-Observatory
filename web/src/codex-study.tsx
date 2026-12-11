import { useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n";
import "./codex-study.css";
import { CodexRollouts } from "./codex-rollouts";

type Metric = number | null;
type Configuration = {
  configured: string | null;
  effort: string | null;
  version: string | null;
};
type Group = Configuration & {
  n: Metric;
  threads: Metric;
  reported: Metric;
  rerouted: Metric;
  reasoning_median: Metric;
  output_median: Metric;
  cached_fraction: Metric;
  tools: Metric;
  failed_tools: Metric;
  tests_passed: Metric;
  tests_failed: Metric;
  assisted: Metric;
  mixed_configuration: Metric;
  reasoning_n: Metric;
  output_n: Metric;
  cached_n: Metric;
  known_tools: Metric;
  command_count: Metric;
  failed_commands: Metric;
  file_changes: Metric;
  tests_after_change_passed: Metric;
  tests_after_change_failed: Metric;
  reroute_count: Metric;
};
type Score = {
  target: string;
  dimension: string;
  difficulty: Metric;
  split: string;
  version: string | number | null;
  n: Metric;
  mean: Metric;
  repeats: Metric;
  unscored: Metric;
  unidentified: Metric;
};
type Trial = {
  created: string | null;
  configured: string | null;
  effort: string | null;
  client_version: string | null;
  reported: string | null;
  dimension: string | null;
  seed: Metric;
  score: Metric;
  status: string | null;
  elapsed_ms: Metric;
  ttft_ms: Metric;
  input_tokens: Metric;
  cached_input_tokens: Metric;
  output_tokens: Metric;
  reasoning_tokens: Metric;
  tool_count: Metric;
  passed: Metric | boolean;
  total: Metric;
};
type Study = {
  recent:
    | (Configuration & {
        reported: string | null;
        phase: string;
        updated_at: string;
        assisted: boolean | null;
        mixed_configuration: boolean | null;
      })
    | null;
  groups: Group[];
  scores: Score[];
  trials?: Trial[] | null;
  partial: Metric;
};

// Coalesce streaming notifications. Never poll the API while the dashboard is idle,
// overlap expensive aggregations or replace a newer result with an older response.
function useStudy(load: () => Promise<Study>, revision: object) {
  const [study, setStudy] = useState<Study>();
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const dirty = useRef(true);
  useEffect(() => {
    dirty.current = true;
  }, [revision]);
  useEffect(() => {
    let done = false,
      busy = false;
    async function refresh() {
      if (done || busy || !dirty.current) return;
      busy = true;
      dirty.current = false;
      try {
        const value = await load();
        if (!Array.isArray(value?.groups) || !Array.isArray(value?.scores))
          throw Error("study");
        if (!done) {
          setStudy(value);
          setFailed(false);
        }
      } catch {
        if (!done) setFailed(true);
      } finally {
        busy = false;
      }
    }
    dirty.current = true;
    void refresh();
    const timer = window.setInterval(refresh, 2500);
    return () => {
      done = true;
      window.clearInterval(timer);
    };
  }, [load, retry]);
  return { study, failed, reload: () => setRetry((v) => v + 1) };
}

function useNumbers() {
  const { locale } = useI18n();
  const numbers = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
  const fractions = new Intl.NumberFormat(locale, {
    style: "percent",
    maximumFractionDigits: 1,
  });
  const num = (v: Metric) => (v == null ? "—" : numbers.format(v));
  const pct = (v: Metric) => (v == null ? "—" : fractions.format(v));
  return { num, pct, pair: (a: Metric, b: Metric) => num(a) + " / " + num(b) };
}

function GroupTable({ groups }: { groups: Group[] }) {
  const { t } = useI18n();
  const { num, pct, pair } = useNumbers();
  if (!groups.length)
    return (
      <p>
        {t("暂无完整的 Codex 任务记录。授权导入或开启只读采集后，按配置比较。")}
      </p>
    );
  return (
    <>
      <p>
        {t(
          "仅比较去重后的完整任务。日志中的测试计数来自日常工作，任务难度和工具权限可能不同。",
        )}
      </p>
      <div
        className="study-scroll"
        tabIndex={0}
        role="region"
        aria-label={t("按配置比较")}
      >
        <table aria-label={t("按配置比较")}>
          <thead>
            <tr>
              <th scope="col">
                {t("客户端配置")}
                <small>
                  {t("推理强度")} · {t("客户端版本")}
                </small>
              </th>
              <th scope="col">{t("任务 / 对话")}</th>
              <th scope="col">{t("有报告 / 重路由")}</th>
              <th scope="col">
                {t("子代理 / 混合配置")}
                <small>{t("观测任务数")}</small>
              </th>
              <th scope="col">
                {t("推理 / 输出")}
                <small>{t("token 中位数")}</small>
              </th>
              <th scope="col">{t("缓存输入占比")}</th>
              <th scope="col">{t("测试通过 / 失败")}</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((g) => (
              <tr key={JSON.stringify([g.configured, g.effort, g.version])}>
                <th scope="row">
                  {g.configured || "—"}
                  <small>
                    {g.effort || "—"} · {g.version || "—"}
                  </small>
                </th>
                <td>{pair(g.n, g.threads)}</td>
                <td>{pair(g.reported, g.rerouted)}</td>
                <td>{pair(g.assisted, g.mixed_configuration)}</td>
                <td>
                  {pair(g.reasoning_median, g.output_median)}
                  <small>
                    {t("观测任务数")} {pair(g.reasoning_n, g.output_n)}
                  </small>
                </td>
                <td>
                  {pct(g.cached_fraction)}
                  <small>
                    {t("观测任务数")} {num(g.cached_n)}
                  </small>
                </td>
                <td>{pair(g.tests_passed, g.tests_failed)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <small>
        {t(
          "重路由按有记录的任务计数，旧日志参考请求和解析标识差异。缓存占比按有效输入量加权。破折号表示缺少数据。",
        )}
      </small>
      <details>
        <summary>{t("命令、文件改动与测试明细")}</summary>
        <p>
          {t(
            "工具可能含嵌套调用。改动后测试仅表示同一任务内的先后顺序。重复运行可重复计数，不能据此推断任务成功率。",
          )}
        </p>
        <div
          className="study-scroll"
          tabIndex={0}
          role="region"
          aria-label={t("命令、文件改动与测试明细")}
        >
          <table aria-label={t("命令、文件改动与测试明细")}>
            <thead>
              <tr>
                <th scope="col">
                  {t("客户端配置")}
                  <small>
                    {t("推理强度")} · {t("客户端版本")}
                  </small>
                </th>
                <th scope="col">{t("重路由事件")}</th>
                <th scope="col">{t("调用 / 失败")}</th>
                <th scope="col">{t("命令 / 失败")}</th>
                <th scope="col">{t("文件改动事件")}</th>
                <th scope="col">{t("改动后通过 / 失败")}</th>
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <tr key={JSON.stringify([g.configured, g.effort, g.version])}>
                  <th scope="row">
                    {g.configured || "—"}
                    <small>
                      {g.effort || "—"} · {g.version || "—"}
                    </small>
                  </th>
                  <td>{num(g.reroute_count)}</td>
                  <td>
                    {pair(g.tools, g.failed_tools)}
                    <small>
                      {t("有结果的调用")} {num(g.known_tools)}
                    </small>
                  </td>
                  <td>{pair(g.command_count, g.failed_commands)}</td>
                  <td>{num(g.file_changes)}</td>
                  <td>
                    {pair(
                      g.tests_after_change_passed,
                      g.tests_after_change_failed,
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  );
}

function TrialTable({ trials }: { trials: Trial[] }) {
  const { t, dimensions, date, label } = useI18n();
  const { num, pair, pct } = useNumbers();
  return (
    <div className="study-trials">
      <h3>{t("逐题用量与耗时")}</h3>
      <small>
        {t(
          "显示最近写入的至多 100 条桌面测试记录。耗时单位为毫秒。隐藏用例仅适用于编程题，破折号表示缺失或不适用。",
        )}
      </small>
      <div
        className="study-scroll"
        tabIndex={0}
        role="region"
        aria-label={t("逐题用量与耗时")}
      >
        <table aria-label={t("逐题用量与耗时")}>
          <thead>
            <tr>
              <th scope="col">
                {t("能力维度")} · {t("种子")}
              </th>
              <th scope="col">
                {t("客户端配置")}
                <small>
                  {t("推理强度")} · {t("客户端版本")}
                </small>
              </th>
              <th scope="col">{t("独立报告标识")}</th>
              <th scope="col">
                {t("评分")}
                <small>{t("状态")}</small>
              </th>
              <th scope="col">
                {t("隐藏用例")}
                <small>{t("通过 / 总数")}</small>
              </th>
              <th scope="col">
                {t("首内容 / 总耗时")}
                <small>ms</small>
              </th>
              <th scope="col">{t("输入 / 缓存 token")}</th>
              <th scope="col">{t("输出 / 推理 token")}</th>
              <th scope="col">{t("工具调用")}</th>
            </tr>
          </thead>
          <tbody>
            {trials.map((row, index) => (
              <tr key={index}>
                <th scope="row">
                  {row.dimension
                    ? (dimensions[row.dimension] ?? row.dimension)
                    : "—"}{" "}
                  · {row.seed ?? "—"}
                  <small>{row.created ? date(row.created) : "—"}</small>
                </th>
                <td>
                  {row.configured || "—"}
                  <small>
                    {row.effort || "—"} · {row.client_version || "—"}
                  </small>
                </td>
                <td>{row.reported || "—"}</td>
                <td>
                  {pct(row.score)}
                  <small>{label(row.status ?? undefined)}</small>
                </td>
                <td>
                  {row.dimension === "coding" &&
                  (typeof row.passed === "number" || row.total != null)
                    ? pair(
                        typeof row.passed === "number" ? row.passed : null,
                        row.total,
                      )
                    : "—"}
                </td>
                <td>{pair(row.ttft_ms, row.elapsed_ms)}</td>
                <td>{pair(row.input_tokens, row.cached_input_tokens)}</td>
                <td>{pair(row.output_tokens, row.reasoning_tokens)}</td>
                <td>{num(row.tool_count)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ScoreTable({ scores }: { scores: Score[] }) {
  const { t, dimensions } = useI18n();
  const { num, pct, pair } = useNumbers();
  const splits: Record<string, string> = {
    train: t("训练"),
    validation: t("验证"),
    acceptance: t("验收"),
  };
  return (
    <>
      <p>
        {t(
          "桌面测试的配置来自日志，手动诊断的目标由测试者填写。请在同一题库版本、维度、难度和分区内比较。成绩只描述受测请求，无法确认先前任务的后端。",
        )}
      </p>
      {scores.length ? (
        <div
          className="study-scroll"
          tabIndex={0}
          role="region"
          aria-label={t("主动诊断成绩")}
        >
          <table aria-label={t("主动诊断成绩")}>
            <thead>
              <tr>
                <th scope="col">
                  {t("目标")}
                  <small>{t("题库版本")}</small>
                </th>
                <th scope="col">{t("能力维度")}</th>
                <th scope="col">{t("难度")}</th>
                <th scope="col">{t("数据分区")}</th>
                <th scope="col">{t("有效题数")}</th>
                <th scope="col">{t("平均得分")}</th>
                <th scope="col">{t("重复 / 未评分")}</th>
              </tr>
            </thead>
            <tbody>
              {scores.map((s) => (
                <tr
                  key={JSON.stringify([
                    s.target,
                    s.dimension,
                    s.difficulty,
                    s.split,
                    s.version,
                  ])}
                >
                  <th scope="row">
                    {s.target || "—"}
                    <small>{s.version ?? "—"}</small>
                  </th>
                  <td>{dimensions[s.dimension] ?? s.dimension}</td>
                  <td>{num(s.difficulty)}</td>
                  <td>{splits[s.split] ?? s.split}</td>
                  <td>{num(s.n)}</td>
                  <td>
                    {s.mean != null && (
                      <progress
                        aria-label={t("平均得分")}
                        max={1}
                        value={s.mean}
                      />
                    )}
                    {pct(s.mean)}
                  </td>
                  <td>
                    {pair(s.repeats, s.unscored)}
                    {(s.unidentified ?? 0) > 0 && (
                      <small>
                        {t("缺题目标识")} {num(s.unidentified)}
                      </small>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>{t("暂无 Codex 诊断记录。打开诊断页不会发送模型请求。")}</p>
      )}
    </>
  );
}

export function CodexStudy({
  monitor,
  load,
  loadRollouts,
  rolloutsEnabled,
  revision,
  diagnose,
}: {
  monitor: React.ReactNode;
  load: () => Promise<Study>;
  loadRollouts: Parameters<typeof CodexRollouts>[0]["load"];
  rolloutsEnabled: boolean;
  revision: object;
  diagnose: () => void;
}) {
  const { t, label, date } = useI18n();
  const { num } = useNumbers();
  const { study, failed, reload } = useStudy(load, revision);
  const [view, setView] = useState<"tasks" | "scores" | "rollouts">("tasks");
  const latest = study?.recent;
  return (
    <section className="codex-study" aria-label={t("Codex 模型观测")}>
      <div className="study-heading">
        <div>
          <h2>{t("Codex 模型观测")}</h2>
          <small>
            {t("独立汇总 Codex 记录，排除回放，不受下方筛选影响。")}
          </small>
        </div>
        <button onClick={diagnose}>{t("打开 Codex 诊断 →")}</button>
      </div>
      {monitor}
      {failed && view !== "rollouts" && (
        <p role="alert">
          {t("无法更新 Codex 汇总，已有数据可能过期。")}{" "}
          <button onClick={reload}>{t("重新读取")}</button>
        </p>
      )}
      {!study && !failed && view !== "rollouts" && (
        <p role="status">{t("正在读取 Codex 记录…")}</p>
      )}
      {latest && (
        <>
          <div className="study-time">
            <small>
              {t("最近更新的任务")} ·{" "}
              {latest.updated_at ? date(latest.updated_at) : "—"} ·{" "}
              {label(latest.phase)}
            </small>
            <small>
              {t("仅有中间记录 {n} 项", { n: num(study?.partial ?? null) })}
            </small>
          </div>
          <dl className="study-latest">
            <div>
              <dt>{t("客户端配置")}</dt>
              <dd>{latest.configured || "—"}</dd>
            </div>
            <div>
              <dt>{t("独立报告标识")}</dt>
              <dd>{latest.reported || t("未观测到报告")}</dd>
            </div>
            <div>
              <dt>{t("推理强度")}</dt>
              <dd>{latest.effort || "—"}</dd>
            </div>
            <div>
              <dt>{t("客户端版本")}</dt>
              <dd>{latest.version || "—"}</dd>
            </div>
          </dl>
          {(latest.assisted || latest.mixed_configuration) && (
            <p className="study-flags">
              {[
                latest.assisted && t("有子代理参与"),
                latest.mixed_configuration && t("同一任务包含多种配置"),
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
          )}
          <small>
            {t(
              "配置仅表示客户端设置。报告取自单独的日志字段，两者都不能证明底层模型身份。",
            )}
          </small>
        </>
      )}
      <div className="study-switch" role="group" aria-label={t("比较内容")}>
        <button
          aria-pressed={view === "tasks"}
          onClick={() => setView("tasks")}
        >
          {t("日常任务")} ·{" "}
          {t("{n} 组", { n: num(study?.groups.length ?? null) })}
        </button>
        <button
          aria-pressed={view === "scores"}
          onClick={() => setView("scores")}
        >
          {t("主动诊断成绩")} ·{" "}
          {t("{n} 组", { n: num(study?.scores.length ?? null) })}
        </button>
        <button
          aria-pressed={view === "rollouts"}
          onClick={() => setView("rollouts")}
        >
          {t("灰测线索")}
        </button>
      </div>
      {view === "rollouts" ? (
        rolloutsEnabled ? (
          <CodexRollouts load={loadRollouts} />
        ) : (
          <p role="status">{t("Codex 灰测线索检测已暂停。")}</p>
        )
      ) : !study ? null : view === "scores" ? (
        <>
          <ScoreTable scores={study.scores} />
          {Array.isArray(study.trials) && study.trials.length > 0 && (
            <TrialTable trials={study.trials} />
          )}
        </>
      ) : (
        <GroupTable groups={study.groups} />
      )}
    </section>
  );
}
