import { useState } from "react";
import { IdentityCheck } from "./identity-check";
import { useI18n, type Key } from "./i18n";
import type { Row } from "./main";
import {
  CaptionNearby,
  ScoreSwitch,
  Glyph,
  ReportedNames,
  type modelView,
} from "./reply-match";

type Score = {
  classes: number;
  baseline: number;
  structure: number;
  wording: number | null;
  share: number;
  structure_only?: number;
  wording_only?: number | null;
};
type Trait = {
  key: string;
  value: number;
  low: number;
  median: number;
  high: number;
  similar: boolean;
  at_median?: number;
};
type Explanation = {
  model: string;
  samples: number;
  language: string;
  score: Score;
  traits: Trait[];
};
type View = ReturnType<typeof modelView>;

const labels: Record<string, Key> = {
  sentence_chars_mean: "平均句长",
  paragraph_chars_mean: "平均段长",
  sentence_chars_sd: "句长波动",
  newlines: "换行占比",
  space: "空格占比",
  type_ratio: "不同字词占比",
  repeat_2: "相邻字词对重复率",
  digits: "数字占比",
  han: "汉字占比",
  bold: "加粗频率",
  list: "项目符号频率",
  numbered: "编号频率",
  inline_code: "行内代码频率",
  code_blocks: "代码块",
  log_chars: "分析文本长度",
};
const rate = new Set(["bold", "list", "numbered", "inline_code"]);
const lengthKeys = new Set([
  "sentence_chars_mean",
  "paragraph_chars_mean",
  "log_chars",
]);
const pct = (v: number) => Number((v * 100).toFixed(1)) + "%";

function ScoreReason({
  score,
  result,
  separate = false,
}: {
  score: Score;
  result: string;
  separate?: boolean;
}) {
  const { t, locale } = useI18n();
  const parts = [
    [t("回复结构"), score.structure],
    [t("用词习惯"), score.wording],
  ] as const;
  const max = Math.max(0.01, ...parts.map(([, n]) => Math.abs(n ?? 0)));
  const delta = (x: number) =>
    (Math.abs(x) * 100).toLocaleString(locale, { maximumFractionDigits: 2 });
  return (
    <div className="score-reason">
      <h3>
        {t(separate ? "组内匹配度 {value}" : "为什么是 {value}？", {
          value: result,
        })}
        <span>{t("变化量（百分点）")}</span>
      </h3>
      <div className="score-line start">
        <span>{t("均分起点")}</span>
        <div className="share-slots" aria-hidden="true">
          {Array.from({ length: Math.min(score.classes, 24) }, (_, i) => (
            <i key={i} />
          ))}
        </div>
        <b>{pct(score.baseline)}</b>
      </div>
      {parts.map(([name, n]) => {
        const w = n == null ? 0 : (Math.abs(n) / max) * 50;
        const dir =
          n == null || n === 0 ? "neutral" : n > 0 ? "positive" : "negative";
        return (
          <div key={name} className="score-line" data-dir={dir}>
            <span>{name}</span>
            <div className="delta-bar" aria-hidden="true">
              <i
                style={{
                  left: (dir === "negative" ? 50 - w : 50) + "%",
                  width: w + "%",
                }}
              />
            </div>
            <b>
              {n == null
                ? t("未参与")
                : (n > 0 ? "+" : n < 0 ? "−" : "") + delta(n)}
            </b>
          </div>
        );
      })}
      {score.structure_only != null && score.wording_only != null && (
        <details className="score-method">
          <summary>{t("分项得分")}</summary>
          <p>
            {t("只计结构为 {structure}，只计用词为 {wording}。", {
              structure: pct(score.structure_only),
              wording: pct(score.wording_only),
            })}
          </p>
        </details>
      )}
    </div>
  );
}

function TraitRow({ trait, score }: { trait: Trait; score: Score }) {
  const { t, locale } = useI18n();
  const { key, low, high, value, median, similar, at_median } = trait;
  const chars = lengthKeys.has(key) || key === "sentence_chars_sd";
  const unit = chars
    ? t("字符")
    : key === "code_blocks"
      ? t("个")
      : rate.has(key)
        ? t("次 / 百字词")
        : "%";
  const convert = (x: number) =>
    key === "log_chars"
      ? Math.expm1(x)
      : chars || key === "code_blocks"
        ? x
        : x * 100;
  const fmt = (x: number) =>
    convert(x).toLocaleString(locale, {
      maximumFractionDigits: key === "log_chars" ? 0 : 2,
    });
  const withUnit = (x: number) => fmt(x) + (unit === "%" ? "" : " ") + unit;
  const minVal = Math.min(convert(low), convert(value)),
    maxVal = Math.max(convert(high), convert(value));
  const padding = Math.max(0.00001, (maxVal - minVal) * 0.2);
  const a = Math.max(0, minVal - padding),
    b = maxVal + padding;
  const position = (x: number) => 3 + (94 * (convert(x) - a)) / (b - a) + "%";
  const caption = lengthKeys.has(key)
    ? value < low
      ? t("偏短")
      : t("偏长")
    : value < low
      ? t("较低")
      : t("较高");
  return (
    <details className="trait-row">
      <summary>
        <span className="trait-label">
          {t(labels[key])}
          {!similar && <small>{caption}</small>}
        </span>
        <b>{withUnit(value)}</b>
        <Glyph name="next" size={15} />
        <span className="range-track" aria-hidden="true">
          <span
            style={{
              left: position(low),
              right: "calc(100% - " + position(high) + ")",
            }}
          />
          <i style={{ left: position(value) }} />
        </span>
        <span className="trait-band">
          {t("常见范围")}{" "}
          {fmt(low) === fmt(high)
            ? withUnit(high)
            : fmt(low) + "–" + withUnit(high)}
        </span>
      </summary>
      <div className="trait-detail">
        <span>
          {t("中位数")} <strong>{withUnit(median)}</strong>
        </span>
        {at_median != null && (
          <p>
            {pct(at_median) === pct(score.share)
              ? t("单项替换后，匹配度仍约为 {from}。", {
                  from: pct(score.share),
                })
              : t(
                  "只把这项换成样本中位数 {median}，匹配度会从 {from} 变为 {to}。",
                  {
                    median: withUnit(median),
                    from: pct(score.share),
                    to: pct(at_median),
                  },
                )}
          </p>
        )}
      </div>
    </details>
  );
}

function orderedTraits(info: Explanation | null, similar: boolean) {
  if (!info) return [];
  const impact = (trait: Trait) =>
    Math.abs((trait.at_median ?? info.score.share) - info.score.share);
  return info.traits
    .filter(
      (item) => item.similar === similar && Object.hasOwn(labels, item.key),
    )
    .sort((a, b) => impact(b) - impact(a));
}

function Takeaway({ inside, outside }: { inside: Trait[]; outside: Trait[] }) {
  const { t, locale } = useI18n();
  const first = outside[0];
  if (!first && !inside.length) return null;
  const names = new Intl.ListFormat(locale, { type: "conjunction" }).format(
    inside.slice(0, 2).map((trait) => t(labels[trait.key])),
  );
  return (
    <p className="report-takeaway">
      {names && <span>{t("{names}在常见范围内。", { names })}</span>}{" "}
      {first && (
        <span>
          {t(
            first.value < first.low
              ? "{name}低于常见范围。"
              : "{name}高于常见范围。",
            { name: t(labels[first.key]) },
          )}
        </span>
      )}
    </p>
  );
}

function Traits({
  items,
  score,
  similar,
}: {
  items: Trait[];
  score: Score;
  similar: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const { t } = useI18n();
  return (
    <div className="trait-set" data-similar={similar}>
      <h3>
        <span aria-hidden="true">{similar ? "≈" : "≠"}</span>
        {similar ? t("相似之处") : t("差异之处")}
        <small>{items.length}</small>
      </h3>
      {items.slice(0, expanded ? items.length : 3).map((trait) => (
        <TraitRow key={trait.key} trait={trait} score={score} />
      ))}
      {!items.length && (
        <p>
          {similar
            ? t("没有落在常见范围内的可比特征。")
            : t("可比特征都在常见范围内。")}
        </p>
      )}
      {items.length > 3 && (
        <button
          type="button"
          className="more-traits"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded
            ? t("收起特征")
            : t("展开其余 {count} 项", { count: items.length - 3 })}
          <Glyph name="next" size={14} />
        </button>
      )}
    </div>
  );
}

type MultiCheck = {
  review_suggested?: boolean;
  leader: string;
  agreement: boolean;
  ambiguous: boolean;
  plausible: number;
  turns: number;
  consensus: string | null;
  support: number | null;
  tools?: {
    status: string;
    calls: number;
    switches: number | null;
    failures: number | null;
    recoveries: number | null;
    tests_after_change: { passed: number; failed: number } | null;
  };
  stability?: { status: string; distance: number | null };
};

function ExperimentalComparison({ check }: { check: MultiCheck }) {
  const { t, locale } = useI18n();
  const { tools, stability, turns, support, consensus } = check;
  const tests = tools?.tests_after_change;
  const distance = stability?.status === "observed" ? stability.distance : null;
  return (
    <section className="report-check" aria-label={t("实验对照")}>
      <div className="comparison-heading">
        <h2>{t("实验对照")}</h2>
        <p>{t("独立计算，不影响上方排名。")}</p>
      </div>
      <dl>
        <div>
          <dt>{t("本条实验首位")}</dt>
          <dd>
            <strong>{check.leader}</strong>
            <p>
              {t(
                check.agreement
                  ? "主、辅评分都选中此型号。"
                  : "主、辅评分未同时选中此型号。",
              )}
              {check.plausible > 1 &&
                " " + t("有 {n} 款得分接近。", { n: check.plausible })}
            </p>
            {check.ambiguous && (
              <p className="check-limited">
                {t("证据不足，不能据此判断模型切换。")}
              </p>
            )}
          </dd>
        </div>
        <div>
          <dt>{t("三轮参考")}</dt>
          <dd>
            {turns === 3 && consensus && support != null ? (
              <>
                <strong>{consensus}</strong>
                <p>
                  {t("{n} / {total} 轮把它排在首位。", {
                    n: support,
                    total: turns,
                  })}
                </p>
                  {check.review_suggested && (
                    <p className="check-limited">
                      {t("连续三轮与声明型号有差异，建议核对回执。仅供参考。")}
                    </p>
                  )}
              </>
            ) : (
              <>
                <strong>{t("证据不足")}</strong>
                <p>
                  {turns < 3
                    ? t("可比较的连续回复只有 {n} / 3 条。", { n: turns })
                    : t("这三条回复无法独立比较。")}
                </p>
              </>
            )}
          </dd>
        </div>
        <div>
          <dt>{t("工具行为")}</dt>
          <dd>
            {tools?.status === "observed" ? (
              <>
                <strong>
                  {t("调用 {n} 次", { n: tools.calls })}
                  {tools.switches != null &&
                    " · " + t("切换类别 {n} 次", { n: tools.switches })}
                </strong>
                {tools.failures != null && tools.failures > 0 && (
                  <p>
                    {t("失败 {n} 次", { n: tools.failures })}
                    {tools.recoveries != null &&
                      " · " +
                        t("同类操作紧接着成功 {n} 次", { n: tools.recoveries })}
                  </p>
                )}
                {tests && (
                  <p>
                    {t("改动后测试通过 {passed} 项，失败 {failed} 项。", tests)}
                  </p>
                )}
                <p>
                  {distance != null
                    ? t(
                        "与前两轮的工具占比差异为 {value}。0 表示相同，1 表示完全不同。",
                        {
                          value: distance.toLocaleString(locale, {
                            maximumFractionDigits: 3,
                          }),
                        },
                      )
                    : t("工具记录不足，无法比较三轮变化。")}
                </p>
              </>
            ) : (
              <p>{t("工具记录不足，无法比较三轮变化。")}</p>
            )}
          </dd>
        </div>
      </dl>
    </section>
  );
}

export function MatchReport({ row, view }: { row: Row; view: View }) {
  const { t, locale } = useI18n();
  const { display, ranked, source, picked } = view;
  const rank = view.position;
  const kind = picked
    ? t("所选模型")
    : {
        inferred: view.sent
          ? t("发送时预览")
          : view.caption
            ? t("终稿指纹")
            : t("指纹推测"),
        reported: view.multiple_reports
          ? t("本轮服务端报告了多个型号")
          : t("服务端报告的模型"),
        configured: t("Codex 配置的模型"),
        requested: t("本轮请求的模型"),
        reference: t("参考模型"),
        unknown: t("证据不足"),
      }[source];
  const value = display?.percent?.toLocaleString(locale, {
    maximumFractionDigits: 1,
  });
  const raw: Explanation | undefined = row.match_explanation;
  const score = raw?.score;
  const reference: Record<string, number> =
    row.reference_match?.candidate_shares ?? {};
  const classes = view.catalog ? Object.keys(reference).length : ranked.length;
  const expected =
    view.catalog && display ? reference[display.name] * 100 : display?.percent;
  const info =
    source === "inferred" &&
    raw &&
    score &&
    expected != null &&
    raw.model === display?.name &&
    rank > 0 &&
    score.classes === classes &&
    Math.abs(score.share * 100 - expected) < (view.catalog ? 1e-6 : 0.051) &&
    Math.abs(
      score.baseline + score.structure + (score.wording ?? 0) - score.share,
    ) < 1e-6
      ? raw
      : null;
  const inside = orderedTraits(info, true);
  const outside = orderedTraits(info, false);
  const language =
    info?.language === "zh"
      ? t("中文")
      : info?.language === "en"
        ? t("英文")
        : info?.language === "mixed"
          ? t("中英混合")
          : t("同语种");
  return (
    <div className="match-report">
      <div className="report-intro">
        <div className="report-result">
          <ScoreSwitch id={row.id} view={view} detail />
          <div className="report-source">
            <Glyph
              name={source === "inferred" ? "fingerprint" : "monitor"}
              size={19}
            />
            {kind}
            {rank > 0 && (
              <span>
                {t("第 {rank} / {count} 名", { rank, count: ranked.length })}
              </span>
            )}
          </div>
          <h2 className="match-main-title">
            {view.multiple_reports ? (
              <ReportedNames models={view.models} />
            ) : (
              <span>
                {display?.name || "—"}
                {display?.gray && (
                  <span className="match-gray">{t("【灰测】")}</span>
                )}
              </span>
            )}
            {value != null && (
              <strong data-label={t("相对匹配度")}>
                {value}
                <em>%</em>
              </strong>
            )}
          </h2>
          {view.sent && <CaptionNearby models={view.models} />}
          {!view.catalog && !view.sent && (
            <Takeaway inside={inside} outside={outside} />
          )}
          {view.sent ? null : view.multiple_reports ? (
            <p>{t("无法确定哪个型号生成了最终回复。")}</p>
          ) : view.catalog && rank > 0 ? (
            <p>
              {t(
                "在 {count} 款模型中比较用词和写作结构。百分比表示相对匹配度。",
                { count: ranked.length },
              )}
            </p>
          ) : !info && source !== "reported" ? (
            <p>{value != null ? t("暂无分项得分") : t("暂无指纹评分")}</p>
          ) : null}
        </div>
        {info && !view.catalog ? (
          <ScoreReason score={info.score} result={value + "%"} />
        ) : (
          <IdentityCheck
            row={row}
            summary={view.identity}
            sentLead={view.sent ? display : undefined}
            compact
          />
        )}
      </div>
      {info && !view.catalog && (
        <IdentityCheck row={row} summary={view.identity} />
      )}
      {info && (
        <section className="trait-comparison">
          {view.catalog && (
            <div className="report-intro">
              <div className="report-result">
                <h3>{t("{count} 款模型的独立结构对照", { count: classes })}</h3>
                <p>{t("组内分数仅比较这几款模型，和全型号排名分开计算。")}</p>
                <Takeaway inside={inside} outside={outside} />
              </div>
              <ScoreReason
                score={info.score}
                result={pct(info.score.share)}
                separate
              />
            </div>
          )}
          <div className="comparison-heading">
            <h2>{t("本条回复与样本对比")}</h2>
            {!!info.traits.length && (
              <p>
                {t("{count} 条{language}样本", {
                  count: info.samples,
                  language,
                })}
              </p>
            )}
          </div>
          {info.traits.length ? (
            <div className="trait-columns">
              <Traits items={inside} score={info.score} similar={true} />
              <Traits items={outside} score={info.score} similar={false} />
            </div>
          ) : (
            <p>
              {info.samples < 4
                ? t("这条记录没有足够的同语种样本可供逐项比较。")
                : t("暂无可单独比较的特征。")}
            </p>
          )}
        </section>
      )}
      {!view.sent && row.multi_check?.leader && (
        <ExperimentalComparison check={row.multi_check} />
      )}
    </div>
  );
}
