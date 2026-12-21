import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";
import type { LocalApi } from "./gray-lab";

const keys = ["hook", "terminal"] as const;
type Key = (typeof keys)[number];
type Review =
  "trusted" | "untrusted" | "modified" | "disabled" | "missing" | "unknown";
type Reason = "other_events" | "other_location" | "no_record";
type Footer = "seen" | "missing" | "none" | "paused";
type ReviewResult = Record<Key, Review> & {
  reasons?: Partial<Record<Key, Reason>>;
  footer?: Footer;
};
type Hooks = Record<Key, string>;
const reminder = "startrace.hook-review.pending";

export function availableHooks(setup: Hooks) {
  return keys.filter((k) => setup[k] === "installed" || setup[k] === "legacy");
}

// This is only a shortcut back to unfinished setup, never a trust record.
// v0.3.6 wrote "1" even when an existing user just dismissed the instructions.
function readReminder() {
  return localStorage.getItem(reminder) ?? "";
}
function pendingKeys(raw: string) {
  const saved = raw.split(",");
  return keys.filter((key) => saved.includes(key));
}
function changedInOtherTab(event: StorageEvent) {
  return (
    event.storageArea === localStorage && (!event.key || event.key === reminder)
  );
}
function subscribe(update: () => void) {
  const sync = (event: StorageEvent) => {
    if (changedInOtherTab(event)) update();
  };
  window.addEventListener("storage", sync);
  window.addEventListener(reminder, update);
  return () => {
    window.removeEventListener("storage", sync);
    window.removeEventListener(reminder, update);
  };
}
function remember(affected: Key[], outstanding: Key[]) {
  const raw = readReminder();
  const previous = pendingKeys(raw);
  const next = keys
    .filter((key) =>
      affected.includes(key)
        ? outstanding.includes(key)
        : previous.includes(key),
    )
    .join(",");
  if (next === raw) return;
  if (next) localStorage.setItem(reminder, next);
  else localStorage.removeItem(reminder);
  window.dispatchEvent(new Event(reminder));
}
export function useHookGuide() {
  const raw = useSyncExternalStore(subscribe, readReminder);
  const items = pendingKeys(raw);
  const [showing, show] = useState(false);
  useEffect(() => {
    if (raw === "1" && readReminder() === raw) remember([], []);
  }, [raw]);
  return {
    pending: items.length > 0,
    pendingFor: (hooks: Key[]) => hooks.some((k) => items.includes(k)),
    showing,
    show,
    remember,
  };
}

export function HookReview({
  api,
  hooks,
  legacy,
  restart,
  guide,
  refresh,
}: {
  api: LocalApi;
  hooks: Key[];
  legacy: boolean;
  restart: boolean;
  guide: ReturnType<typeof useHookGuide>;
  refresh: () => Promise<void>;
}) {
  const { locale } = useI18n();
  const s = (zh: string, en: string) => (locale === "en" ? en : zh);
  const dialog = useRef<HTMLDialogElement>(null);
  const status = useRef<HTMLDivElement>(null);
  const [result, setResult] = useState<ReviewResult>();
  const [checking, check] = useState(false);
  const [opened, markOpened] = useState(false);
  const active = useRef(true);
  useEffect(() => {
    const panel = dialog.current!;
    active.current = true;
    panel.showModal();
    const invalidate = (event: StorageEvent) => {
      if (changedInOtherTab(event)) setResult(undefined);
    };
    window.addEventListener("storage", invalidate);
    return () => {
      window.removeEventListener("storage", invalidate);
      active.current = false;
      panel.close();
    };
  }, []);
  useEffect(() => {
    if (result) status.current?.scrollIntoView({ block: "nearest" });
  }, [result]);
  const names: Record<Review, string> = {
    trusted: s("已信任", "Trusted"),
    untrusted: s("待审核", "Needs review"),
    modified: s("需重新审核", "Review changes"),
    disabled: s("已停用", "Disabled"),
    missing: s("未找到", "Missing"),
    unknown: s("未确认", "Not verified"),
  };
  const reasons: Record<Reason, string> = {
    other_events: s(
      "找到的授权记录只属于其他钩子事件。",
      "The saved approvals are for other hook events.",
    ),
    other_location: s(
      "相同钩子的授权记录对应其他配置位置或排列顺序。",
      "The same hook was approved in a different location or position.",
    ),
    no_record: s(
      "本机未找到匹配的授权记录。",
      "No matching local approval record was found.",
    ),
  };
  function reason(key: Key) {
    const why = result?.reasons?.[key];
    return result?.[key] === "unknown" &&
      typeof why === "string" &&
      Object.hasOwn(reasons, why)
      ? reasons[why]
      : "";
  }
  const commonReason =
    hooks.length > 1 && reason("hook") === reason("terminal")
      ? reason("hook")
      : "";
  const footerText: Record<Footer, string> = {
    seen: s(
      "最近一条新回复已检测到指标链接。",
      "The latest new reply included a metrics link.",
    ),
    missing: s(
      "最近一条新回复未见指标，可能是格式豁免。请在 Codex 的「设置 → 钩子」点「重新加载钩子」，再用普通问题验证。",
      "No metrics link in the latest new reply. Its format may be exempt. In Codex Settings → Hooks, select Reload hooks and verify with a normal question.",
    ),
    none: s("暂无新回复可验证。", "No new replies to check yet."),
    paused: s("监控未运行。", "Monitoring is not running."),
  };
  const footer =
    typeof result?.footer === "string" &&
    Object.hasOwn(footerText, result.footer)
      ? result.footer
      : undefined;
  const trusted = hooks.filter((k) => result?.[k] === "trusted").length;
  const verified = !!hooks.length && trusted === hooks.length;
  function close() {
    guide.show(false);
  }
  const has = (status: Review) => hooks.some((k) => result?.[k] === status);
  const reviewRequired = has("untrusted") || has("modified");
  const guideFirst = result ? reviewRequired : guide.pendingFor(hooks);
  async function verify() {
    if (checking) return;
    const before = readReminder();
    check(true);
    setResult(undefined);
    let next: ReviewResult;
    try {
      next = await api<ReviewResult>("setup/hook-review", "POST", {
        confirm: true,
      });
      if (
        !keys.every(
          (k) => typeof next?.[k] === "string" && Object.hasOwn(names, next[k]),
        )
      )
        throw Error();
    } catch {
      next = { hook: "unknown", terminal: "unknown" };
    }
    // A newer check in another tab or a fresh install takes precedence.
    if (readReminder() !== before) {
      if (active.current) check(false);
      return;
    }
    guide.remember(
      hooks,
      hooks.filter((k) => next[k] === "untrusted" || next[k] === "modified"),
    );
    if (!active.current) return;
    setResult(next);
    check(false);
    if (hooks.every((k) => next[k] === "trusted")) await refresh();
  }
  const message = verified
    ? s("已确认本机审核记录。", "Trust confirmed locally.")
    : has("unknown")
      ? s(
          "暂时无法核实。请以 Codex 的「钩子」页面为准，若已信任无需再次操作。",
          "Could not verify. Check Hooks in Codex. If already trusted, no further action is needed.",
        )
      : has("missing")
        ? s(
            "未找到对应钩子。请在星鉴的「启动与接入」中核对配置。",
            "Check missing hooks in Startrace’s Integrations settings.",
          )
        : has("disabled")
          ? s(
              "有钩子已停用。如需使用，可在 Codex 中启用。",
              "A hook is disabled. If needed, enable it in Codex.",
            )
          : result
            ? s(
                "只需核对 Codex 标为待审核的项目，再回来检查。",
                "Review only the hooks flagged by Codex, then check again.",
              )
            : s(
                "检查授权只核对本机记录，不更改设置，不消耗额度。",
                "Checking approval reads local records only. No settings change or quota use.",
              );

  return (
    <dialog
      className="hook-guide"
      ref={dialog}
      aria-labelledby="hook-title"
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <div className="hg-head">
        <span>
          <Glyph name={verified ? "check" : "settings"} size={19} />
          Codex Hooks
        </span>
        {!verified && (
          <button type="button" onClick={close}>
            {guideFirst ? s("稍后再说", "Later") : s("关闭", "Close")}
          </button>
        )}
      </div>
      <h2 id="hook-title">
        {verified
          ? s("钩子已获信任", "Hooks trusted")
          : guideFirst
            ? s("在 Codex 中确认授权", "Review in Codex")
            : s("核对 Codex 授权", "Check Codex approval")}
      </h2>
      {restart && (
        <p className="hg-restart">
          {s(
            "若刚接入型号回执，请先保存工作，完全退出 Codex（包括托盘），再从原图标打开。",
            "Save your work, quit Codex including the system tray, then reopen it from its regular icon for model receipts.",
          )}
        </p>
      )}
      {!verified && (
        <p>
          <b>
            {s(
              "设置 → 钩子 → 用户配置",
              "Settings → Hooks → User configuration",
            )}
          </b>
          <br />
          {guideFirst
            ? s(
                "只核对下方星鉴项目。确认命令指向自己的星鉴安装目录后，仅点待审核行的「信任」。请勿点「全部信任」。",
                "Check only the Startrace entries below. Verify each command points to your installation, then click Trust on the rows pending review. Avoid Trust all.",
              )
            : s(
                "只核对下方星鉴项目。已信任的项目无需操作，请勿点「全部信任」。",
                "Check only the Startrace entries below. Trusted hooks need no action. Avoid Trust all.",
              )}
        </p>
      )}
      <div className="hg-list">
        {hooks.map((k) => (
          <div className="hg-item" key={k}>
            <span className="hg-icon">
              <Glyph name={k === "hook" ? "fingerprint" : "bell"} size={21} />
            </span>
            <div>
              <strong>
                {k === "hook" ? "AMO · 回复指标" : "AMO · 终稿回执"}
              </strong>
              {k === "hook" && legacy && (
                <small>
                  {s(
                    "旧版可能显示为「AMO 本条回复的监测链接」。",
                    "Older versions may display “AMO 本条回复的监测链接”.",
                  )}
                </small>
              )}
              <small>
                {k === "hook"
                  ? s(
                      "在回复旁显示模型、指纹和详情链接",
                      "Model, fingerprint and details beside replies",
                    )
                  : s(
                      "回复完成后提示已核实的型号",
                      "Confirmed model after a reply finishes",
                    )}
              </small>
              <code>{k === "hook" ? "UserPromptSubmit" : "Stop"}</code>
              {!commonReason && reason(k) && (
                <small className="hg-reason">{reason(k)}</small>
              )}
            </div>
            {result && (
              <span className="hg-state" data-state={result[k]}>
                {names[result[k]]}
              </span>
            )}
          </div>
        ))}
      </div>
      {!verified && (
        <p className="hg-fallback">
          {s("没跳转？在 Codex 按 ", "If the link doesn’t open, press ")}
          <kbd>Ctrl</kbd> + <kbd>,</kbd>
          {s(" 打开设置。CLI 用户输入 ", " in Codex. In the CLI, enter ")}
          <code>/hooks</code>
          {s("。", ".")}
        </p>
      )}
      <div className="hg-message" role="status" ref={status}>
        {checking ? (
          s("正在核对本机审核记录…", "Checking local review records…")
        ) : (
          <>
            {result && !has("unknown") && (
              <b>
                {trusted}/{hooks.length} {s("已信任", "trusted")} ·{" "}
              </b>
            )}
            {commonReason && <b>{commonReason} </b>}
            {message}
            {footer && (
              <div className="hg-footer" data-state={footer}>
                {footerText[footer]}
              </div>
            )}
          </>
        )}
      </div>
      <div className="hg-bottom">
        {(!verified || footer === "missing") && (
          <a
            href="codex://settings"
            className={opened || !guideFirst ? "" : "primary"}
            onClick={() => markOpened(true)}
          >
            {s("打开 Codex 设置", "Open Codex Settings")}
            <Glyph name="arrow" size={17} />
          </a>
        )}
        {verified ? (
          <button className="primary" onClick={close}>
            {s("完成", "Done")}
          </button>
        ) : (
          <button
            disabled={checking}
            aria-busy={checking}
            className={opened || !guideFirst ? "primary" : ""}
            onClick={() => void verify()}
          >
            {checking
              ? s("检查中…", "Checking…")
              : s("检查授权", "Check approval")}
          </button>
        )}
      </div>
    </dialog>
  );
}
