import { useI18n } from "./i18n";
import { useEffect, useState } from "react";
import { Chart } from "./plots";

type Obj = Record<string, any>;
const pct = (v: unknown) =>
  typeof v === "number" ? (100 * v).toFixed(1) + "%" : "—";
export function Evaluation({ load }: { load: () => Promise<Obj[]> }) {
  const { t, label } = useI18n();
  const [reports, setReports] = useState<Obj[]>([]);
  const [error, setError] = useState(false);
  useEffect(() => {
    load()
      .then(setReports)
      .catch(() => setError(true));
  }, []);
  if (!reports.length)
    return (
      <section>
        <h2>{t("独立评估")}</h2>
        <p>
          {error
            ? t("读取评估报告失败。")
            : t(
                "当前实例尚无已启用的分类器报告。训练并校准后可查看独立测试混淆矩阵。",
              )}
        </p>
      </section>
    );
  return (
    <>
      {reports.map((report) =>
        Object.entries(report.schemes as Record<string, Obj>).map(
          ([scheme, study]) => {
            const algorithm = study.winner_by_validation;
            const test = study.trials?.[algorithm]?.test;
            const metrics = test?.closed_known_before_abstention;
            if (!metrics?.confusion_rows_true) return null;
            const labels = study.labels || Object.keys(metrics.per_class);
            const cells = metrics.confusion_rows_true.flatMap(
              (line: number[], y: number) =>
                line.map((value, x) => [x, y, value]),
            );
            return (
              <section key={report.client + scheme}>
                <h2>
                  {label(report.client)} · {t("方案")} {scheme} · {algorithm}
                </h2>
                <p>
                  {scheme === "C"
                    ? t("融合方案含报告元数据。")
                    : t("独立行为分类。")}{" "}
                  {t("以下闭集成绩按登记标签计算，包含拒识前预测。")}
                </p>
                <div className="stats">
                  {[
                    [t("已知测试样本"), metrics.n],
                    [t("准确率"), pct(metrics.accuracy)],
                    ["Macro F1", pct(metrics.macro_f1)],
                    [t("校准误差"), pct(metrics.ece_10)],
                    [t("未知样本"), test.unknown_n],
                    [t("未知召回"), pct(test.unknown_recall)],
                    [t("误拒为未知"), pct(test.false_unknown_rate)],
                    [t("分类覆盖"), pct(test.coverage)],
                  ].map(([k, v]) => (
                    <div key={k}>
                      <small>{k}</small>
                      <strong>{v}</strong>
                    </div>
                  ))}
                </div>
                <Chart
                  title={t("独立测试混淆矩阵 · 行为登记标签，列为预测")}
                  option={{
                    grid: { left: 135, bottom: 90, top: 18 },
                    xAxis: {
                      type: "category",
                      data: labels,
                      axisLabel: { rotate: 25, width: 100, overflow: "truncate" },
                    },
                    yAxis: {
                      type: "category",
                      data: labels,
                      axisLabel: { width: 120, overflow: "truncate" },
                    },
                    visualMap: {
                      show: false,
                      min: 0,
                      max: Math.max(1, ...cells.map((x: number[]) => x[2])),
                      inRange: { color: ["#eff6f6", "#009688"] },
                    },
                    series: [
                      {
                        type: "heatmap",
                        data: cells,
                        label: { show: true, color: "#152f41" },
                      },
                    ],
                  }}
                />
                <details>
                  <summary>{t("算法比较、前缀表现和逐类指标")}</summary>
                  <pre>{JSON.stringify(study, null, 2)}</pre>
                </details>
              </section>
            );
          },
        ),
      )}
    </>
  );
}
