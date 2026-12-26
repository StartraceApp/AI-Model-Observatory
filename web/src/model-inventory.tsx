import { useEffect, useState } from "react";
import { useI18n } from "./i18n";

const states = {
  ready: "可评分",
  low: "样本不足",
  alias: "别名",
  unsupported: "非通用文本",
  unverified: "尚未实测",
  unavailable: "实测未完成",
} as const;

const kinds = {
  text: "文本模型",
  special: "专用模型",
  internal: "内部模型",
  search: "搜索模型",
} as const;

type Model = {
  id: string;
  api: boolean;
  codex: "list" | "hide" | null;
  kind: keyof typeof kinds;
  base: string;
  canonical: string | null;
  samples: number;
  state: keyof typeof states;
};

type AuditCounts = {
  n: number;
  hits: number;
  alt_hits: number;
  weak: number;
};

type TrialCounts = {
  n: number;
  hits: number;
  base_hits: number;
  gained: number;
  lost: number;
};

type BalancedTrial = TrialCounts & {
  model: string;
  short_n: number;
  short_base_hits: number;
  short_hits: number;
};

type ChannelCounts = {
  n: number;
  primary: number;
  auxiliary: number;
  combined: number;
  gained: number;
  lost: number;
  both_wrong: number;
};

type Confusion = {
  reported: string;
  first: string;
  n: number;
  short_n: number;
  primary: number;
  auxiliary: number;
  both: number;
};

type DailyAudit = AuditCounts & {
  version: string;
  total: number;
  missing: number;
  excluded: number;
  unscored: number;
  top3: number;
  weak_hits: number;
  pooled: number;
  models: number;
  threads: number;
  preview_n: number;
  preview_hits: number;
  preview_changed?: number;
  preview_final_hits?: number;
  channels?: { all?: ChannelCounts; zh_short?: ChannelCounts; confusions?: Confusion[] };
  rows: (AuditCounts & { model: string })[];
  lengths?: { band: "short" | "medium" | "long"; n: number; hits: number }[];
  calibration?: TrialCounts;
  short_context?: TrialCounts & { used: number };
  zh_offset?: (TrialCounts & { model: string })[];
  balanced?: BalancedTrial[];
  signature?: BalancedTrial[];
  recent?: BalancedTrial[];
};

type Inventory = {
  models: Model[];
  daily?: { n: number; hits: number };
  audit?: DailyAudit;
};

type Props = {
  load: (signal: AbortSignal) => Promise<Inventory>;
  reply?: { catalog_shares?: Record<string, number> | null };
};

const eligible = (model: Model) =>
  model.kind === "text" && model.state === "ready";

export function ModelInventory({ load, reply }: Props) {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(false);
  if (!reply)
    return (
      <section className="model-inventory" aria-label={t("模型目录")}>
        <h2>{t("模型目录")}</h2>
        <InventoryTable load={load} />
      </section>
    );
  return (
    <div className="model-inventory">
      <details onToggle={(event) => setExpanded(event.currentTarget.open)}>
        <summary>{t("全型号对照")}</summary>
        {expanded && <InventoryTable load={load} reply={reply} />}
      </details>
    </div>
  );
}

function trialChanges(en: boolean, gained: number, lost: number) {
  return en
    ? `${gained} corrected · ${lost} new ${lost === 1 ? "error" : "errors"}`
    : `改对 ${gained} 条 · 改错 ${lost} 条`;
}

function RankingChecks({
  rows,
  kind = "balanced",
}: {
  rows: BalancedTrial[];
  kind?: "balanced" | "signature" | "recent";
}) {
  const { locale } = useI18n();
  const en = locale === "en";
  const samples = rows.filter((row) => row.n > 0);
  if (!samples.length) return null;
  const title = kind === "recent"
    ? en ? "Did recent checks help?" : "近期专测有帮助吗？"
    : kind === "signature"
    ? en ? "34-model fingerprint ranking · Candidate" : "34 款指纹排名 · 候选版对照"
    : en ? "Trial · Training balanced by language and length" : "按语种和长度平衡训练 · 实验";
  const note = kind === "recent"
    ? en
      ? "Text alone → combined pick, grouped by final receipt. Includes all replies with two agreeing checks, even if the leader stayed the same. Several replies may share one checkup."
      : "按终稿回执分组，对比同批回复的首位命中数（只看文字 → 加入专测）。两项专测一致的回复都计入，包括首位没变的。多条回复可能共用同一次体检。"
    : kind === "signature"
    ? en
      ? "Top matches on the same replies, grouped by the model in the final response body (current → candidate). The candidate only runs for comparison and leaves the current ranking unchanged. Small samples are inconclusive."
      : "按终稿响应体回报的型号分组，比较同批回复的首位命中数（正式版 → 候选版）。候选版只做对照，不改变正式排名。样本少时无法判断优劣。"
    : en
      ? "Top matches by final receipt, current → trial. Short Chinese replies are identified locally and included in all replies. The trial leaves the displayed ranking unchanged."
      : "按终稿回执分组，对比首位命中数（正式版 → 实验版）。全部回复包含本机识别的中文短答。实验不影响即时结果。";
  const compare = (label: string, n: number, before: number, after: number) => (
    <span className="audit-comparison">
      {label}{" "}
      {n > 0 ? (
        <b>
          {before}/{n} → {after}/{n}
          {after < before && (
            <em>{en ? `${before - after} fewer` : `少认对 ${before - after} 条`}</em>
          )}
        </b>
      ) : (
        <small>{en ? "No samples" : "暂无样本"}</small>
      )}
    </span>
  );
  return (
    <div className="audit-balanced" data-trial={kind}>
      <h4>{title}</h4>
      <p>{note}</p>
      {samples.map((r) => (
        <div className="audit-trial" key={r.model}>
          <strong>{r.model}</strong>
          {compare(en ? "All replies" : "全部回复", r.n, r.base_hits, r.hits)}
          {compare(en ? "Short Chinese replies" : "中文短答", r.short_n, r.short_base_hits, r.short_hits)}
          <span>{trialChanges(en, r.gained, r.lost)}</span>
        </div>
      ))}
    </div>
  );
}

function AuditTrial({ trial }: { trial: TrialCounts & { used?: number } }) {
  const { locale } = useI18n();
  const en = locale === "en";
  const { n, hits, base_hits, gained, lost, used } = trial;
  const short = used !== undefined;
  const replies = n === 1 ? "reply" : "replies";
  const copy = short
    ? {
        title: en ? "Short reply trial" : "短回复实验",
        detail: en
          ? `Context used for ${used}/${n} new short ${replies}`
          : `同批 ${n} 条新短回复中，${used} 条用了前文`,
        label: en ? "With context" : "结合前文",
        pending: en
          ? "Waiting for new short replies."
          : "等待新短回复参与对照。",
      }
    : {
        title: en ? "Codex calibration trial" : "Codex 校正实验",
        detail: en
          ? `Top matches on the same ${n} ${replies}`
          : `同批 ${n} 条回复的首位命中`,
        label: en ? "Calibrated" : "校正后",
        pending: en ? "Waiting for new replies." : "等待新回复参与对照。",
      };
  return (
    <div
      className={
        short
          ? "audit-trial audit-short-context"
          : "audit-trial audit-calibration"
      }
    >
      <strong>
        {copy.title}
        {n > 0 && <small>{copy.detail}</small>}
      </strong>
      {n > 0 ? (
        <>
          <span>
            {en ? "Current" : "正式版"}{" "}
            <b>
              {base_hits}/{n}
            </b>
          </span>
          <span>
            {copy.label}{" "}
            <b>
              {hits}/{n}
            </b>
          </span>
          <span>{trialChanges(en, gained, lost)}</span>
        </>
      ) : (
        <span className="audit-pending">{copy.pending}</span>
      )}
    </div>
  );
}

function ChannelCheck({ channels }: { channels: DailyAudit["channels"] }) {
  const en = useI18n().locale === "en";
  const all = channels?.all;
  if (!all?.n) return null;
  const short = channels?.zh_short;
  const misses = channels?.confusions;
  const rows: [string, ChannelCounts][] = [[en ? "All paired replies" : "可对照回复", all]];
  if (short?.n) rows.push([en ? "Short Chinese replies" : "普通中文短答", short]);
  return (
    <section className="audit-channels">
      <h4>{en ? "Which score matched the receipt?" : "哪种评分认得更准？"}</h4>
      <p>
        {en
          ? "Each row compares the same replies. A hit means the top match agreed with the final receipt."
          : "只比较两路分数都能核实的回复。每行用同一批回复，首位与终稿回报一致算命中。"}
      </p>
      <table aria-label={en ? "Hits by scoring method" : "各评分方式命中条数"}>
        <thead>
          <tr>
            <th scope="col">{en ? "Replies" : "回复范围"}</th>
            <th scope="col">{en ? "Primary" : "主评分"}</th>
            <th scope="col">{en ? "Auxiliary" : "辅助"}</th>
            <th scope="col">{en ? "Combined" : "合并后"}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, row]) => (
            <tr key={label}>
              <th scope="row">{label}</th>
              <td data-label={en ? "Primary" : "主评分"}>{row.primary}/{row.n}</td>
              <td data-label={en ? "Auxiliary" : "辅助"}>{row.auxiliary}/{row.n}</td>
              <td data-label={en ? "Combined" : "合并后"}>{row.combined}/{row.n}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>
        {en
          ? `Compared with the primary score, combining corrected ${all.gained} and introduced ${all.lost} new errors. Both scores missed ${all.both_wrong}.`
          : `相比只用主评分，合并后改对 ${all.gained} 条、改错 ${all.lost} 条。两路都没猜对的有 ${all.both_wrong} 条。`}
      </p>
      {!!misses?.length && (
        <div className="audit-misses">
          <h5>{en ? "Common differences · receipt → top match" : "常见分歧 · 终稿回报 → 指纹首位"}</h5>
          {misses.map((m) => (
            <div key={m.reported + "/" + m.first}>
              <strong>{m.reported} <span>→</span> {m.first}</strong>
              <span>
                {en
                  ? `${m.n} replies · ${m.short_n} short Chinese`
                  : `${m.n} 条，其中普通中文短答 ${m.short_n} 条`}
              </span>
              <small>
                {en
                  ? `Also ranked it first · primary ${m.primary}, auxiliary ${m.auxiliary}, both ${m.both}`
                  : `主评分也把它排第一的有 ${m.primary} 条，辅助评分 ${m.auxiliary} 条，两路都选它的有 ${m.both} 条。`}
              </small>
            </div>
          ))}
        </div>
      )}
      {!!short?.n && (
        <small>
          {en
            ? "Short Chinese replies include 32–255 estimated tokens, excluding assisted turns and branches."
            : "普通中文短答按本机估算长度 32–255 筛选，排除子代理参与和分支会话。"}
        </small>
      )}
    </section>
  );
}

function AuditSummary({ audit }: { audit: DailyAudit }) {
  const { locale } = useI18n();
  const en = locale === "en";
  const { n, total, models, threads, weak, weak_hits, preview_n, calibration } =
    audit;
  const ranks = [
    [en ? "Current top 1" : "正式版首位命中", audit.hits],
    [en ? "3-turn top 1" : "三轮首位命中", audit.alt_hits],
  ] as const;
  const heading = en ? "Daily reply checks" : "日常回复核对";
  const rate = (hits: number, count: number) =>
    (hits / count).toLocaleString(locale, {
      style: "percent",
      maximumFractionDigits: 1,
    });
  const bands = {
    short: [en ? "Short" : "短回复", "<256"],
    medium: [en ? "Medium" : "中等长度", "256–511"],
    long: [en ? "Long" : "长回复", "≥512"],
  };
  return (
    <div className="inventory-audit" role="region" aria-label={heading}>
      <div className="audit-heading">
        <h3>{heading}</h3>
        {total > 0 && (
          <small>
            {en
              ? `${n} of ${total} checked · Chats ${threads} · Models ${models}`
              : `可核对 ${n}/${total} 条 · ${threads} 个会话 · ${models} 款模型`}
          </small>
        )}
      </div>
      <p>
        {en
          ? "Both versions rank the latest 60 replies since the update, then check their top matches against the reported models."
          : "两版分别给升级后最近 60 条回复排名，再和服务端回报的型号核对。"}
      </p>
      {n > 0 ? (
        <>
          <div className="audit-ranks">
            {ranks.map(([label, hits]) => (
              <div key={label}>
                <span>{label}</span>
                <progress aria-hidden="true" value={hits} max={n} />
                <span>
                  {hits}/{n}
                </span>
                <strong>{rate(hits, n)}</strong>
              </div>
            ))}
          </div>
          <p>
            {en
              ? `The 3-turn trial used earlier turns from the same chat for ${audit.pooled}/${n} replies. It keeps the current ranking for the rest.`
              : `三轮实验有 ${audit.pooled}/${n} 条结合了同一会话中的前几轮回复，其余沿用正式版排名。`}
          </p>
          <div className="audit-key">
            <span>
              {en ? "Current top 3" : "正式版前三命中"}{" "}
              <b>
                {audit.top3}/{n}
              </b>
            </span>
            <span>
              {en ? "Uncertain" : "难以区分"}{" "}
              <b>
                {weak}/{n}
              </b>
              {weak > 0 &&
                (en
                  ? ` · ${weak_hits} correct on the current version. Includes tentative results as originally assessed. Both rates count these replies.`
                  : `，其中正式版命中 ${weak_hits} 条。含弱倾向，按当时判定，均计入两版命中率。`)}
            </span>
          </div>
          {models === 1 && (
            <p className="audit-limit">
              {en
                ? "Only one model reported. These checks cannot establish accuracy across models."
                : "服务端只回报过一种型号，暂时无法判断能否区分不同模型。"}
            </p>
          )}
        </>
      ) : (
        <p className="audit-waiting">
          {en
            ? "Waiting for a scored reply with a final receipt. New checks will appear automatically."
            : "暂时没有可核对的回复。收到带评分和服务端回执的回复后，这里会自动更新。"}
        </p>
      )}
      {(total > 0 || audit.short_context) && (
        <details>
          <summary>{en ? "Models and coverage" : "查看核对明细"}</summary>
          <ChannelCheck channels={audit.channels} />
          <p>
            {preview_n > 0
              ? en
                ? `Among replies with a send-time preview, the first choice matched ${audit.preview_hits}/${preview_n} final receipts.`
                : `其中 ${preview_n} 条保留了发送时预览，预览首位命中 ${audit.preview_hits} 条。`
              : en
                ? "No comparable send-time previews."
                : "暂无可核对的发送时预览。"}
            {preview_n > 0 && audit.preview_changed != null && audit.preview_final_hits != null &&
              (en
                ? ` The final ranking matched ${audit.preview_final_hits}/${preview_n}. The first choice changed on ${audit.preview_changed}.`
                : `同一批终稿命中 ${audit.preview_final_hits} 条，页脚与终稿首位不同的有 ${audit.preview_changed} 条。`)}
          </p>
          {audit.short_context && (
            <p>
              {en
                ? "Each trial compares top matches on the same replies. Trials leave the displayed ranking unchanged."
                : "每项实验都与正式版核对同一批回复的首位命中，不影响即时结果。"}
            </p>
          )}
          {calibration && <AuditTrial trial={calibration} />}
          {!!audit.lengths?.length && (
            <div className="audit-lengths">
              <strong>
                {en
                  ? "Current top matches by reply length"
                  : "按回复长度 · 正式版首位命中"}
              </strong>
              {audit.lengths.map(({ band, hits, n }) => {
                const [label, range] = bands[band];
                return (
                  <span
                    key={band}
                    title={
                      en
                        ? `Estimated length in local units: ${range}`
                        : `本机估算长度 ${range} 单位`
                    }
                  >
                    {label} {hits}/{n} <b>{rate(hits, n)}</b>
                  </span>
                );
              })}
            </div>
          )}
          {audit.short_context && <AuditTrial trial={audit.short_context} />}
            {!!audit.recent?.length && <RankingChecks rows={audit.recent} kind="recent" />}
            {!!audit.signature?.length && <RankingChecks rows={audit.signature} kind="signature" />}
          {!!audit.balanced?.length && <RankingChecks rows={audit.balanced} />}
          {!!audit.zh_offset?.length && (
            <section className="audit-offset">
              <h4>{en ? "Chinese short replies · Fixed bias check" : "中文短回复 · 固定偏移核对"}</h4>
              <p>
                {en
                  ? "Grouped by final receipt. The trial removes the primary bias for every model. Both columns count first-place matches on the same new replies."
                  : "按终稿回执分组。对同一批新回复，比较保留和去掉所有模型的主评分固定偏移后，各自认对了几条。"}
              </p>
              {audit.zh_offset.map(({ model, n, hits, base_hits, gained, lost }) => (
                <div key={model} className="audit-trial">
                  <strong>{model}</strong>
                  <span>{en ? "Current" : "正式版"} <b>{base_hits}/{n}</b></span>
                  <span>{en ? "Without bias" : "去掉偏移"} <b>{hits}/{n}</b></span>
                  <span>{trialChanges(en, gained, lost)}</span>
                </div>
              ))}
            </section>
          )}
          {audit.rows.length > 0 && (
            <ul>
              {audit.rows.map((row) => (
                <li key={row.model}>
                  <strong>{row.model}</strong>
                  <span>
                    {en ? "Current" : "正式版"} {row.hits}/{row.n}
                  </span>
                  <span>
                    {en ? "3-turn trial" : "三轮实验"} {row.alt_hits}/{row.n}
                  </span>
                  <span>
                    {en ? "Uncertain" : "难以区分"} {row.weak}/{row.n}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <small>
            {en
              ? `Missing receipts ${audit.missing} · Excluded ${audit.excluded} · Unscored ${audit.unscored}`
              : `缺少回执 ${audit.missing} 条 · 已排除 ${audit.excluded} 条 · 未评分 ${audit.unscored} 条`}
          </small>
        </details>
      )}
    </div>
  );
}

function InventoryTable({ load, reply }: Props) {
  const { t, locale } = useI18n();
  const [inventory, setInventory] = useState<Inventory | null>();
  const [stale, setStale] = useState(false);
  const [retry, setRetry] = useState(0);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  const overview = !reply;
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer = 0;
    let watch = false;
    async function read() {
      if (!watch || !document.hidden) {
        try {
          const data = await load(signal);
          if (signal.aborted) return;
          if (!Array.isArray(data.models)) throw Error();
          setInventory(data);
          setStale(false);
          watch = overview && !!data.audit;
        } catch {
          if (signal.aborted) return;
          if (watch) setStale(true);
          else setInventory(null);
        }
      }
      if (watch) timer = window.setTimeout(read, 30000);
    }
    void read();
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [load, retry, overview]);

  if (inventory === undefined)
    return <p role="status">{t("正在读取模型目录…")}</p>;
  if (inventory === null)
    return (
      <p role="alert">
        {t("无法读取模型目录。")}{" "}
        <button
          onClick={() => {
            setInventory(undefined);
            setRetry((n) => n + 1);
          }}
        >
          {t("重新读取")}
        </button>
      </p>
    );
  const { models, daily, audit } = inventory;
  const localCheck = overview && (
    <>
      {audit && <AuditSummary audit={audit} />}
      {stale && (
        <p role="status">
          {locale === "en"
            ? "Refresh failed. Showing the last check."
            : "刷新失败，当前显示上次核对结果。"}
        </p>
      )}
      {daily && (!audit || (audit.n === 0 && daily.n > 0)) && (
        <p className="inventory-note inventory-daily">
          {daily.n > 0 ? (
            <>
              <span>
                {locale === "en"
                  ? "Before the update (up to 60 replies)"
                  : "升级前历史回放（最多 60 条）"}
              </span>
              <span>
                {t(
                  "本机最近 {n} 条有回报的回复，指纹首位命中 {hits} 条",
                  daily,
                )}
              </span>
            </>
          ) : (
            t("新版本还没有可核对的本机回复")
          )}
        </p>
      )}
    </>
  );
  if (!models.length)
    return (
      <>
        {localCheck}
        <p role="status">{t("模型目录暂无记录。")}</p>
      </>
    );

  // Rank the whole scored set before filtering. Missing scores stay distinct from zero.
  const rows = models
    .map((model) => {
      const share = reply?.catalog_shares?.[model.id];
      const score =
        eligible(model) &&
        share != null &&
        Number.isFinite(share) &&
        share >= 0 &&
        share <= 1
          ? share
          : null;
      return { model, score, rank: 0 };
    })
    .sort(
      (a, b) =>
        (b.score ?? -1) - (a.score ?? -1) ||
        (a.model.id < b.model.id ? -1 : a.model.id > b.model.id ? 1 : 0),
    );
  let ranked = 0;
  for (const [i, row] of rows.entries()) {
    if (row.score == null) break;
    row.rank = rows[i - 1]?.score === row.score ? rows[i - 1].rank : i + 1;
    ranked++;
  }

  const term = search.trim().toLowerCase();
  const visible = rows.filter(
    ({ model: m, score }) =>
      [m.id, m.canonical, m.base].some((name) =>
        name?.toLowerCase().includes(term),
      ) &&
      (!filter ||
        (filter === "api" && m.api) ||
        (filter === "codex" && m.codex) ||
        (filter === "ranked" && score != null) ||
        m.state === filter),
  );
  const showScores = ranked > 0;
  return (
    <>
      {localCheck}
      {reply && (
        <p className="inventory-note">
          {showScores
            ? t(
                "本条回复在 {count} 款模型中的相对匹配度。排名只反映回复特征，不能确认实际型号。",
                { count: ranked },
              )
            : t("这条回复没有全型号评分，仍可查阅模型目录。")}
        </p>
      )}
      <div className="inventory-tools">
        <input
          type="search"
          aria-label={t("搜索型号或别名")}
          placeholder={t("搜索型号或别名")}
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <select
          aria-label={t("筛选模型目录")}
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        >
          <option value="">{t("全部型号")}</option>
          {showScores && <option value="ranked">{t("本条有评分")}</option>}
          <option value="ready">{t("可评分")}</option>
          <option value="api">API</option>
          <option value="codex">Codex</option>
          <option value="alias">{t("别名")}</option>
          <option value="low">{t("样本不足")}</option>
          <option value="unsupported">{t("非通用文本")}</option>
        </select>
        <small role="status">
          {t("显示 {n} / {total} 个型号", {
            n: visible.length,
            total: rows.length,
          })}
        </small>
      </div>
      {!visible.length ? (
        <p>{t("没有符合条件的型号。")}</p>
      ) : (
        <div
          className="inventory-scroll"
          key={filter + ":" + term}
          tabIndex={0}
          role="region"
          aria-label={t("目录结果")}
        >
          <table aria-label={t(showScores ? "本条全型号排名" : "型号与样本")}>
            <thead>
              <tr>
                <th scope="col">{t("型号与来源")}</th>
                <th scope="col">{t("对照状态")}</th>
                {showScores && <th scope="col">{t("排名与占比")}</th>}
              </tr>
            </thead>
            <tbody>
              {visible.map(({ model: m, score, rank }) => {
                const source = [
                  m.api && "API",
                  m.codex === "list" && "Codex",
                  m.codex === "hide" && t("Codex 隐藏"),
                  m.kind !== "text" && t(kinds[m.kind]),
                ]
                  .filter(Boolean)
                  .join(" · ");
                return (
                  <tr key={m.id}>
                    <td>
                      {m.id}
                      <small>{source}</small>
                    </td>
                    <td>
                      <span data-state={m.state}>{t(states[m.state])}</span>
                      {m.state === "alias"
                        ? m.canonical && <small>→ {m.canonical}</small>
                        : m.kind === "text" && (
                            <small>
                              {t("{n} 份样本", {
                                n: m.samples.toLocaleString(locale),
                              })}
                            </small>
                          )}
                    </td>
                    {showScores && (
                      <td>
                        {score == null ? (
                          "—"
                        ) : (
                          <>
                            <strong>
                              {score.toLocaleString(locale, {
                                style: "percent",
                                maximumFractionDigits: 2,
                              })}
                            </strong>
                            <small>#{rank}</small>
                          </>
                        )}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
