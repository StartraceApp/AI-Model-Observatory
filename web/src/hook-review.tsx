import { useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";
import type { LocalApi } from "./gray-lab";

const keys = ["hook", "terminal"] as const;
type Key = (typeof keys)[number];
type Review =
  "trusted" | "untrusted" | "modified" | "disabled" | "missing" | "unknown";
type ReviewResult = Record<Key, Review>;
type Hooks = Record<Key, string>;
const reminder = "startrace.hook-review.pending";

export function availableHooks(setup: Hooks) {
  return keys.filter((k) => setup[k] === "installed" || setup[k] === "legacy");
}

// Remember only that setup was interrupted. Trust is never stored in the browser.
export function useHookGuide() {
  const [pending, setPending] = useState(
    () => localStorage.getItem(reminder) === "1",
  );
  const [showing, show] = useState(false);
  function remember(value: boolean) {
    setPending(value);
    if (value) localStorage.setItem(reminder, "1");
    else localStorage.removeItem(reminder);
  }
  return { pending, showing, show, remember };
}

export function HookReview({
  api,
  hooks,
  restart,
  guide,
  refresh,
}: {
  api: LocalApi;
  hooks: Key[];
  restart: boolean;
  guide: ReturnType<typeof useHookGuide>;
  refresh: () => Promise<void>;
}) {
  const { locale } = useI18n();
  const s = (zh: string, en: string) => (locale === "en" ? en : zh);
  const dialog = useRef<HTMLDialogElement>(null);
  const [result, setResult] = useState<ReviewResult>();
  const [checking, check] = useState(false);
  const [opened, markOpened] = useState(false);
  const active = useRef(true);
  useEffect(() => {
    const panel = dialog.current!;
    active.current = true;
    panel.showModal();
    return () => {
      active.current = false;
      panel.close();
    };
  }, []);
  const names: Record<Review, string> = {
    trusted: s("已信任", "Trusted"),
    untrusted: s("待审核", "Needs review"),
    modified: s("需重新审核", "Review changes"),
    disabled: s("已停用", "Disabled"),
    missing: s("未找到", "Missing"),
    unknown: s("未确认", "Not verified"),
  };
  const trusted = hooks.filter((k) => result?.[k] === "trusted").length;
  const verified = !!hooks.length && trusted === hooks.length;
  function close() {
    guide.remember(!verified);
    guide.show(false);
  }
  const has = (status: Review) => hooks.some((k) => result?.[k] === status);
  async function verify() {
    if (checking) return;
    check(true);
    let next: ReviewResult;
    try {
      next = await api<ReviewResult>("setup/hook-review", "POST", {
        confirm: true,
      });
      if (!keys.every((k) => Object.hasOwn(names, next[k]))) throw Error();
    } catch {
      next = { hook: "unknown", terminal: "unknown" };
    }
    if (!active.current) return;
    setResult(next);
    check(false);
    if (hooks.some((k) => ["untrusted", "modified"].includes(next[k])))
      guide.remember(true);
    if (hooks.every((k) => next[k] === "trusted")) await refresh();
  }
  const message = verified
    ? s(
        "已确认本机审核记录。实际运行情况可在下次聊天时查看。",
        "Trust confirmed locally. Check actual operation in your next chat.",
      )
    : has("unknown")
      ? s(
          "暂时无法核实。请以 Codex 的 Hooks 页面为准，可稍后再检查。",
          "Could not verify. Check Hooks in Codex or try again later.",
        )
      : has("missing")
        ? s(
            "未找到对应钩子。请在星鉴的「启动与接入」中核对配置。",
            "Check missing hooks in Startrace’s Integrations settings.",
          )
        : has("disabled")
          ? s(
              "有钩子已停用。如需使用，请在 Codex 中启用并审核。",
              "A hook is disabled. Enable and review it in Codex if you want to use it.",
            )
          : result
            ? s(
                "请在 Codex 中审核剩余项目，再回来检查。",
                "Review the remaining hooks in Codex, then check again.",
              )
            : s(
                "授权后回到这里检查。只核对本机记录，不消耗额度。",
                "Come back here to check approval. Local check only, no quota used.",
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
            {s("稍后再说", "Later")}
          </button>
        )}
      </div>
      <h2 id="hook-title">
        {verified
          ? s("钩子已获信任", "Hooks trusted")
          : s("在 Codex 中确认授权", "Review in Codex")}
      </h2>
      {restart && (
        <p className="hg-restart">
          {s(
            "请先保存工作，完全退出 Codex（包括托盘），再从原图标打开。",
            "Save your work, quit Codex including the system tray, then reopen it from its regular icon for model receipts.",
          )}
        </p>
      )}
      {!verified && (
        <p>
          {s(
            "在设置里选择「Hooks」。核对下方项目，确认命令指向你安装的星鉴，再逐项选择信任。",
            "Choose Hooks in Settings. Check that each command points to your Startrace installation before trusting it.",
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
          {s(
            " 打开设置。也可点输入框旁的「审核钩子」。CLI 用户输入 ",
            " in Codex or choose Review hooks in the composer. In the CLI, enter ",
          )}
          <code>/hooks</code>
          {s("。", ".")}
        </p>
      )}
      <div className="hg-message" role="status">
        {checking ? (
          s("正在核对本机审核记录…", "Checking local review records…")
        ) : (
          <>
            {result && (
              <b>
                {trusted}/{hooks.length} {s("已信任", "trusted")} ·{" "}
              </b>
            )}
            {message}
          </>
        )}
      </div>
      <div className="hg-bottom">
        {verified ? (
          <button className="primary" onClick={close}>
            {s("完成", "Done")}
          </button>
        ) : (
          <>
            <a
              href="codex://settings"
              className={opened ? "" : "primary"}
              onClick={() => markOpened(true)}
            >
              {s("打开 Codex 设置", "Open Codex Settings")}
              <Glyph name="arrow" size={17} />
            </a>
            <button
              disabled={checking}
              aria-busy={checking}
              className={opened ? "primary" : ""}
              onClick={() => void verify()}
            >
              {checking
                ? s("检查中…", "Checking…")
                : s("检查授权", "Check approval")}
            </button>
          </>
        )}
      </div>
    </dialog>
  );
}
