import { useEffect, useRef, useState } from "react";
import * as echarts from "echarts/core";
import {
  LineChart,
  BarChart,
  RadarChart,
  ScatterChart,
  HeatmapChart,
} from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  RadarComponent,
  TooltipComponent,
  VisualMapComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { useI18n } from "./i18n";
import { type Row } from "./main";

echarts.use([
  LineChart,
  BarChart,
  RadarChart,
  ScatterChart,
  HeatmapChart,
  GridComponent,
  LegendComponent,
  RadarComponent,
  TooltipComponent,
  VisualMapComponent,
  CanvasRenderer,
]);
type Obj = Record<string, any>;
export function Chart({
  title,
  option,
}: {
  title: string;
  option: Obj | null;
}) {
  const { t } = useI18n();
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!option || !ref.current) return;
    const chart = echarts.init(ref.current);
    const draw = () => {
      const text = getComputedStyle(document.documentElement)
        .getPropertyValue("--muted")
        .trim();
      chart.setOption(
        {
          animation: false,
          color: ["#008d82", "#587ad8", "#c88836", "#9c66b4"],
          textStyle: { color: text },
          tooltip: { trigger: "item", renderMode: "richText" },
          grid: { left: 58, right: 30, bottom: 44, top: 44 },
          ...option,
          ...(option.legend
            ? {
                legend: {
                  ...option.legend,
                  type: "scroll",
                  top: 0,
                  left: 0,
                  right: 0,
                  pageIconColor: text,
                  pageTextStyle: { color: text },
                  textStyle: {
                    color: text,
                    width: Math.max(54, Math.min(180, chart.getWidth() - 172)),
                    overflow: "truncate",
                  },
                  tooltip: { show: true, renderMode: "richText" },
                },
              }
            : {}),
          ...(option.radar
            ? {
                radar: {
                  ...option.radar,
                  radius: Math.min(65, Math.max(20, chart.getWidth() / 2 - 74)),
                },
              }
            : {}),
        },
        true,
      );
    };
    draw();
    const resize = new ResizeObserver(() => {
      chart.resize();
      draw();
    });
    resize.observe(ref.current);
    const theme = new MutationObserver(draw);
    theme.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => {
      resize.disconnect();
      theme.disconnect();
      chart.dispose();
    };
  }, [option]);
  return (
    <section>
      <h2>{title}</h2>
      {option ? (
        <div ref={ref} className="plot" role="img" aria-label={title} />
      ) : (
        <div className="empty">{t("当前样本缺少所需观测")}</div>
      )}
    </section>
  );
}
function timeline(
  rows: Row[],
  fields: [string, (r: Row) => number | null][],
): Obj | null {
  const data = fields.map(([name, read]) => ({
    type: "line",
    name,
    showSymbol: rows.length < 50,
    connectNulls: false,
    data: rows.map((r) => [Date.parse(r.observed_at), read(r) ?? null]),
  }));
  if (!data.some((s) => s.data.some((p) => Number.isFinite(p[1])))) return null;
  return {
    xAxis: { type: "time" },
    yAxis: { type: "value" },
    legend: { show: true, top: 0, bottom: "auto" },
    series: data,
  };
}
function bars(values: string[]) {
  const counts = new Map<string, number>();
  values.forEach((v) => counts.set(v, (counts.get(v) || 0) + 1));
  return values.length
    ? {
        xAxis: {
          type: "category",
          data: [...counts.keys()],
          axisLabel: { width: 100, overflow: "truncate" },
        },
        yAxis: { type: "value", minInterval: 1 },
        series: [{ type: "bar", barMaxWidth: 46, data: [...counts.values()] }],
      }
    : null;
}
function matrix(rows: Row[]) {
  const pairs = rows.filter(
    (r) =>
      r.phase === "final" &&
      r.reported_model &&
      r.inference.label &&
      r.inference.status === "known",
  );
  if (!pairs.length) return null;
  const labels = [
    ...new Set(pairs.flatMap((r) => [r.reported_model, r.inference.label])),
  ];
  const cells = labels.flatMap((actual, y) =>
    labels.map((guess, x) => [
      x,
      y,
      pairs.filter(
        (r) => r.reported_model === actual && r.inference.label === guess,
      ).length,
    ]),
  );
  return {
    grid: { left: 120, bottom: 80, top: 20 },
    xAxis: {
      type: "category",
      data: labels,
      axisLabel: { rotate: 25, width: 90, overflow: "truncate" },
    },
    yAxis: {
      type: "category",
      data: labels,
      axisLabel: { width: 105, overflow: "truncate" },
    },
    visualMap: {
      show: false,
      min: 0,
      max: Math.max(...cells.map((c) => c[2])),
      inRange: { color: ["#eef5f5", "#009688"] },
    },
    series: [
      { type: "heatmap", data: cells, label: { show: true, color: "#152f41" } },
    ],
  };
}
export function Trends({
  rows,
  compact = false,
  fingerprint = false,
}: {
  rows: Row[];
  compact?: boolean;
  fingerprint?: boolean;
}) {
  const { t } = useI18n();
  const sorted = rows.slice().reverse();
  if (fingerprint)
    return (
      <div className="grid">
        <Chart
          title={t("报告标识覆盖 · 回复数")}
          option={bars(rows.map((r) => r.reported_model).filter(Boolean))}
        />
        <Chart
          title={t("行为归因与报告对照 · 横轴为推断")}
          option={matrix(rows)}
        />
        <Chart
          title={t("已登记类别最高条件概率 · 回复数")}
          option={bars(
            rows
              .filter(
                (r) => Object.keys(r.inference.probabilities || {}).length,
              )
              .map((r) =>
                t("{value}% 档", {
                  value: Math.min(
                    90,
                    Math.floor(
                      Math.max(
                        ...(Object.values(
                          r.inference.probabilities,
                        ) as number[]),
                      ) * 10,
                    ) * 10,
                  ),
                }),
              ),
          )}
        />
        <Chart
          title={t("推理设置覆盖 · 回复数")}
          option={bars(
            rows.map((r) => r.metadata.reasoning_effort).filter(Boolean),
          )}
        />
      </div>
    );
  const network = rows
    .filter((r) => r.timing.network_ms != null && r.timing.ttft_ms != null)
    .map((r) => [r.timing.network_ms, r.timing.ttft_ms]);
  const days = [...new Set(sorted.map((r) => r.observed_at.slice(0, 10)))];
  return (
    <div className="grid">
      <Chart
        title={t("响应时间 · 秒")}
        option={timeline(sorted, [
          [
            t("首内容"),
            (r) => (r.timing.ttft_ms == null ? null : r.timing.ttft_ms / 1000),
          ],
          [
            t("总耗时"),
            (r) =>
              r.timing.total_ms == null ? null : r.timing.total_ms / 1000,
          ],
        ])}
      />
      <Chart
        title={t("可见输出速度 · 字符 / 秒")}
        option={timeline(sorted, [
          [
            t("首内容至结束"),
            (r) =>
              r.timing.ttft_ms != null &&
              r.timing.total_ms > r.timing.ttft_ms &&
              r.features.length_chars != null
                ? (r.features.length_chars * 1000) /
                  (r.timing.total_ms - r.timing.ttft_ms)
                : null,
          ],
        ])}
      />
      {!compact && (
        <>
          <Chart
            title={t("行为偏移分数")}
            option={timeline(sorted, [[t("偏移"), (r) => r.drift?.score]])}
          />
          <Chart
            title={t("网络耗时与首内容延迟 · 毫秒")}
            option={
              network.length
                ? {
                    xAxis: {
                      name: t("网络"),
                      nameLocation: "middle",
                      nameGap: 28,
                    },
                    yAxis: { name: t("首内容") },
                    series: [{ type: "scatter", data: network }],
                  }
                : null
            }
          />
          <Chart
            title={t("每日隔离比例 · UTC，%")}
            option={
              days.length
                ? {
                    xAxis: { type: "category", data: days },
                    yAxis: { max: 100 },
                    series: [
                      {
                        type: "bar",
                        data: days.map((d) => {
                          const sample = rows.filter((r) =>
                            r.observed_at.startsWith(d),
                          );
                          return (
                            (100 *
                              sample.filter((r) => r.review === "quarantined")
                                .length) /
                            sample.length
                          );
                        }),
                      },
                    ],
                  }
                : null
            }
          />
          <Chart
            title={t("Token 使用 · 客户端报告")}
            option={timeline(sorted, [
              [t("输入"), (r) => r.metadata.input_tokens],
              [t("缓存"), (r) => r.metadata.cached_input_tokens],
              [t("输出"), (r) => r.metadata.output_tokens],
            ])}
          />
        </>
      )}
    </div>
  );
}
export function Capability({ rows }: { rows: Obj[] }) {
  const { t, dimensions } = useI18n();
  const [split, setSplit] = useState("train"),
    [difficulty, setDifficulty] = useState(2);
  const valid = rows.filter(
    (r) =>
      r.split === split &&
      r.difficulty === difficulty &&
      typeof r.score === "number",
  );
  const name = (r: Obj) => r.client + " · " + r.target;
  const groups = [...new Set(valid.map(name))];
  const averages = groups.map((group) => ({
    name: group,
    value: Object.keys(dimensions).map((d) => {
      const sample = valid.filter(
        (r) => name(r) === group && r.dimension === d,
      );
      return sample.length
        ? sample.reduce((n, r) => n + r.score, 0) / sample.length
        : null;
    }),
  }));
  const full = averages.filter((r) => !r.value.includes(null));
  return (
    <>
      <section>
        <h2>{t("能力画像")}</h2>
        <div className="actions">
          <select value={split} onChange={(e) => setSplit(e.target.value)}>
            <option value="train">{t("训练")}</option>
            <option value="validation">{t("验证")}</option>
            <option value="acceptance">{t("验收")}</option>
          </select>
          <label>
            {t("难度")}{" "}
            <input
              type="number"
              min="1"
              max="5"
              value={difficulty}
              onChange={(e) => setDifficulty(+e.target.value)}
            />
          </label>
        </div>
        <p>
          {t(
            "最近 500 次诊断中，同分区同难度有 {count} 项有效评分。八项齐全后显示雷达图。",
            { count: valid.length },
          )}
        </p>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{t("目标")}</th>
                {Object.values(dimensions).map((d) => (
                  <th key={d}>{d}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {averages.map((g) => (
                <tr key={g.name}>
                  <td>{g.name}</td>
                  {g.value.map((v, i) => (
                    <td key={i}>{v?.toFixed(2) ?? "—"}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <div className="grid">
        <Chart
          title={t("八维平均成绩")}
          option={
            full.length
              ? {
                  radar: {
                    center: ["50%", "58%"],
                    axisName: {
                      formatter: (name: string) => name.replaceAll(" ", "\n"),
                    },
                    indicator: Object.values(dimensions).map((name) => ({
                      name,
                      max: 1,
                    })),
                  },
                  legend: { top: 0, bottom: "auto" },
                  series: [{ type: "radar", data: full }],
                }
              : null
          }
        />
        <Chart
          title={t("逐题成绩 · 按测试时间")}
          option={
            valid.length
              ? {
                  xAxis: { type: "time" },
                  yAxis: { min: 0, max: 1 },
                  legend: { top: 0, bottom: "auto" },
                  series: groups.map((g) => ({
                    type: "scatter",
                    name: g,
                    data: valid
                      .filter((r) => name(r) === g)
                      .map((r) => [Date.parse(r.created), r.score]),
                  })),
                }
              : null
          }
        />
      </div>
    </>
  );
}
