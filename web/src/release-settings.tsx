import { useEffect, useState } from "react";
import type { LocalApi } from "./gray-lab";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";

const states = {
  idle: "尚未检查",
  current: "已是最新版",
  empty: "暂无正式发行版",
  available: "发现新版本",
  installing: "更新中，正在等待星鉴重启",
  installed: "更新已完成",
  error: "更新失败",
  manual: "需要手动安装",
} as const;
type Updates = {
  repo: string;
  current: string;
  latest: string | null;
  automatic: boolean;
  state: keyof typeof states;
  checked_at: string | null;
  error: string | null;
  managed: boolean;
  release_url: string | null;
};
type Action = "check" | "install" | "config";
function version(tag: string) {
  return /^v/i.test(tag) ? tag : "v" + tag;
}

export function ReleaseSettings({ api }: { api: LocalApi }) {
  const { t, date, message } = useI18n();
  const [data, setData] = useState<Updates>();
  const [busy, setBusy] = useState<Action>();
  const [failed, setFailed] = useState(false);
  const [attempt, retry] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const installing = data?.state === "installing";
  const locked = Boolean(busy) || installing || refreshing;

  useEffect(() => {
    let current = true;
    let timer: number;
    async function load() {
      try {
        const info = await api<Updates>("updates");
        if (current) {
          setData(info);
          setFailed(false);
          if (info.state === "installing")
            timer = window.setTimeout(load, 2500);
        }
      } catch {
        if (!current) return;
        if (installing) timer = window.setTimeout(load, 3500);
        setFailed(true);
      } finally {
        if (current) setRefreshing(false);
      }
    }
    if (installing) timer = window.setTimeout(load, 2500);
    else void load();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [api, attempt, installing]);
  async function update(action: Action) {
    if (!data || locked) return;
    setBusy(action);
    setFailed(false);
    try {
      const body =
        action === "install"
          ? { version: data.latest }
          : action === "config"
            ? { automatic: !data.automatic }
            : {};
      const info = await api<Updates>("updates/" + action, "POST", body);
      setData(info);
    } catch {
      setFailed(true);
    } finally {
      setBusy(undefined);
    }
  }

  const release = data?.release_url;
  return (
    <section className="release-settings" aria-labelledby="release-title">
      <div className="lab-row">
        <h2 id="release-title">{t("应用更新")}</h2>
        {data && (
          <small>
            {t("当前版本")} {version(data.current)}
          </small>
        )}
      </div>
      {data ? (
        <>
          <div className="release-status" role="status" data-state={data.state}>
            <b>
              {refreshing ? t("正在刷新…")
                : busy === "config" ? t("保存中…")
                : busy === "check"
                ? t("检查中…")
                : busy === "install"
                  ? t("正在准备更新…")
                  : t(states[data.state])}
              {data.latest &&
                data.latest !== data.current &&
                data.state !== "current" &&
                " · " + version(data.latest)}
            </b>
            {data.checked_at && (
              <small>
                {t("最近检查")} {date(data.checked_at)}
              </small>
            )}
          </div>
          <label className="setting">
            {data.managed ? t("自动更新") : t("自动检查更新")}
            <input
              type="checkbox"
              checked={busy === "config" ? !data.automatic : data.automatic}
              disabled={locked}
              aria-describedby="release-desc"
              onChange={() => void update("config")}
            />
          </label>
          <p id="release-desc">
            {data.managed
              ? t(
                  "开启后每 12 小时检查 GitHub。新版通过验证后自动安装，仅重启星鉴。",
                )
              : t(
                  "源码目录已保护。启用后每 12 小时检查 GitHub 并提醒，不覆盖本地修改。",
                )}
          </p>
          <small>
            {data.repo} · {t("私有仓库需使用已获授权的 GitHub CLI。")}
          </small>
          {data.error && <p role="alert">{message(data.error)}</p>}
          <div className="actions">
            <button onClick={() => void update("check")} disabled={locked} aria-busy={busy === "check"}>
              <Glyph name="refresh" size={16} />
              {busy === "check" ? t("检查中…") : t("检查更新")}
            </button>
            {data.managed && data.latest && data.state === "available" && (
              <button
                className="primary"
                onClick={() => void update("install")}
                disabled={locked}
                aria-busy={busy === "install"}
              >
                {busy === "install" ? t("正在准备更新…") : t("更新并重启星鉴")}
              </button>
            )}
            {release?.startsWith(
              "https://github.com/" + data.repo + "/releases",
            ) && (
              <a href={release} target="_blank" rel="noopener noreferrer">
                {t("查看发布页")} ↗
              </a>
            )}
            {data.state === "installed" && (
              <button onClick={() => location.reload()}>{t("刷新页面")}</button>
            )}
          </div>
        </>
      ) : failed ? null : (
        <p role="status">{t("正在读取更新状态…")}</p>
      )}
      {failed && (
        <p role="alert">
          {installing
            ? t("正在重新连接本地服务…")
            : t("无法获取更新状态。请检查本地服务。")}{" "}
          <button
            onClick={() => {
              setRefreshing(true);
              setFailed(false);
              retry((n) => n + 1);
            }}
          >
            {t("刷新")}
          </button>
        </p>
      )}
    </section>
  );
}

export function ReceiptHelp() {
  const { t } = useI18n();
  return (
    <details className="receipt-help">
      <summary>{t("用普通 Codex 图标接收型号回执")}</summary>
      <p>
        {t(
          "在星鉴安装目录双击 Codex-Receipts.cmd，输入 Y 启用，输入 R 撤销。完全退出 Codex，重新登录 Windows 后照常打开。",
        )}
      </p>
      <p>
        {t(
          "如需在回复结束后提示型号，双击 Codex-Hook.cmd，输入 T 并在 Codex 中审核 Stop 钩子。",
        )}
      </p>
    </details>
  );
}
