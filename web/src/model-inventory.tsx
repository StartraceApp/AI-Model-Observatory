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

type Inventory = {
  models: Model[];
  daily?: { n: number; hits: number; pair_n: number; pair_hits: number };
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
        <summary>
          {t("全型号对照")}
        </summary>
        {expanded && <InventoryTable load={load} reply={reply} />}
      </details>
    </div>
  );
}

function InventoryTable({ load, reply }: Props) {
  const { t, locale } = useI18n();
  const [inventory, setInventory] = useState<Inventory | null>();
  const [retry, setRetry] = useState(0);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    load(signal)
      .then((data) => {
        if (!signal.aborted)
          setInventory(Array.isArray(data.models) ? data : null);
      })
      .catch(() => {
        if (!signal.aborted) setInventory(null);
      });
    return () => controller.abort();
  }, [load, retry]);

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
  const { models, daily } = inventory;
  const localCheck = !reply && daily && (
    <p className="inventory-note inventory-daily">
      {daily.n > 0 ? (
        <>
          <span>{t("本版实测（最多 60 条）")}</span>
          <span>
            {t("本机最近 {n} 条有回报的回复，指纹首位命中 {hits} 条", daily)}
          </span>
          {daily.pair_n > 0 && (
            <span>{t("两款 6.2 二选一命中 {pair_hits}/{pair_n}", daily)}</span>
          )}
        </>
      ) : (
        t("新版本还没有可核对的本机回复")
      )}
    </p>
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
