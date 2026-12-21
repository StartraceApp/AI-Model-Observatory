import { useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n";
import "./inference.css";

type API = (path: string, method?: string, body?: unknown) => Promise<any>;
type Mode = "basic" | "local" | "api" | "codex";
type Config = {
  mode: Mode;
  reader: "configured" | "no_head" | "missing";
  api_configured: boolean;
  api_model: string;
  codex_model: string;
  codex_models: string[];
};
type Ticket = {
  mode: Mode;
  model: string | null;
  ticket: string;
  rows: number[][];
  instruction: string | null;
};
type Result = {
  mode: Mode;
  candidate: string | null;
  agreement: boolean;
  input_tokens: number;
  output_tokens: number;
};
function useCopy() {
  const { locale } = useI18n();
  const s = (zh: string, en: string) => (locale === "en" ? en : zh);
  const title: Record<Mode, string> = {
    basic: s("基础指纹", "Basic fingerprint"),
    local: s("本地增强", "Local analysis"),
    api: "OpenAI API",
    codex: s("Codex 额度", "Codex plan"),
  };
  return { s, title };
}

export function InferenceSettings({
  api,
  enabled,
}: {
  api: API;
  enabled: boolean;
}) {
  const { s, title } = useCopy();
  const [config, set] = useState<Config>();
  const [busy, lock] = useState(false);
  const [failure, fail] = useState(false);
  const [tries, retry] = useState(0);
  useEffect(() => {
    let active = true;
    fail(false);
    api("inference").then(
      (state: Config) => {
        if (active) set(state);
      },
      () => {
        if (active) fail(true);
      },
    );
    return () => {
      active = false;
    };
  }, [api, tries]);
  async function save(mode: Mode, codex_model: string) {
    if (busy || !config) return;
    const previous = config;
    set({ ...previous, mode, codex_model });
    lock(true);
    fail(false);
    try {
      set(await api("inference/config", "POST", { mode, codex_model }));
    } catch {
      set(previous);
      fail(true);
    } finally {
      lock(false);
    }
  }
  const heading = s("推理方式", "Inference");
  const descriptions: Record<Mode, string> = {
    basic: s(
      "比较用词和句式，无需下载。",
      "Compare wording and structure on this device. No model download.",
    ),
    local: s(
      "离线复核，支持 READER。",
      "Check both rankings offline. READER needs a compatible reference pack.",
    ),
    api: s(
      "按次调用，可能产生费用。",
      "Uses the API per review. Charges may apply.",
    ),
    codex: s(
      "使用当前账户的订阅额度。",
      "Uses your signed-in Codex allowance.",
    ),
  };
  const remote = config?.mode === "api" || config?.mode === "codex";
  return (
    <section className="inference-panel" aria-labelledby="inference-title">
      <h2 id="inference-title">{heading}</h2>
      {!config && !failure && (
        <p role="status">{s("读取设置中…", "Loading…")}</p>
      )}
      {config && (
        <>
          <fieldset
            className="inference-options"
            aria-label={heading}
            disabled={busy}
          >
            {(["basic", "local", "api", "codex"] as const).map((mode) => (
              <label key={mode} className="inference-option">
                <input
                  type="radio"
                  name="fingerprint-inference"
                  value={mode}
                  checked={config.mode === mode}
                  onChange={() => void save(mode, config.codex_model)}
                />
                <span>
                  <b>{title[mode]}</b>
                  <small>{descriptions[mode]}</small>
                </span>
              </label>
            ))}
          </fieldset>
          {config.mode === "codex" && (
            <label className="inference-model">
              {s("复核模型", "Review model")}
              <select
                value={config.codex_model}
                disabled={busy}
                onChange={(e) => void save("codex", e.target.value)}
              >
                {config.codex_models.map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </label>
          )}
          <div className="inference-note" role="status" aria-live="polite">
            {busy ? (
              s("保存中…", "Saving…")
            ) : !enabled ? (
              s(
                "推断已关闭。保留此选择，重新开启后生效。",
                "Inference is off. Your selection is saved for later.",
              )
            ) : config.mode === "basic" ? (
              s(
                "每条回复自动评分，不占用额度。",
                "Automatic local scores. No quota used.",
              )
            ) : config.mode === "local" ? (
              <>
                <b>
                  {config.reader === "configured"
                    ? s("已配置 READER", "READER configured")
                    : s("本地排名复核可用", "Offline ranking check available")}
                </b>
                {config.reader === "configured"
                  ? s(
                      "新短回复在模型就绪后使用增强评分，首次加载时先显示基础指纹。",
                      "New short replies use READER when ready. Basic scores remain visible during startup.",
                    )
                  : config.reader === "no_head"
                    ? s(
                        "尚缺对应 34 款模型的 READER 指纹包。可在回复详情核对两组排名。",
                        "No READER pack for this 34-model library yet. Compare both rankings in reply details.",
                      )
                    : s(
                        "READER 文件或依赖未就绪，暂用基础指纹。",
                        "READER files or dependencies are missing. Basic scoring remains on.",
                      )}
              </>
            ) : remote ? (
              <>
                {config.mode === "api" && (
                  <b>
                    {config.api_model} ·{" "}
                    {config.api_configured
                      ? s("已配置密钥", "Key configured")
                      : s("未配置密钥", "No key configured")}
                  </b>
                )}
                {config.mode === "api" && !config.api_configured
                  ? s(
                      "请为星鉴服务设置 OPENAI_API_KEY 后重新启动。密钥不用填入网页。",
                      "Set OPENAI_API_KEY for Startrace and restart the service. No key is entered here.",
                    )
                  : s(
                      "在回复详情确认后才调用一次。仅发送匿名排名和分数，聊天原文留在本机。",
                      "Confirm each call in reply details. Only anonymous ranks and scores leave your device.",
                    )}
              </>
            ) : null}
          </div>
        </>
      )}
      {failure && (
        <p className="inference-error" role="alert">
          {s("设置未同步。", "Could not sync settings.")}
          <button type="button" onClick={() => retry((x) => x + 1)}>
            {s("重新读取", "Reload")}
          </button>
        </p>
      )}
    </section>
  );
}

export function InferenceReview({
  api,
  rid,
  mode,
  reader,
}: {
  api: API;
  rid: string;
  mode?: Mode;
  reader?: boolean;
}) {
  const { s, title } = useCopy();
  const [preview, show] = useState<Ticket>();
  const [result, done] = useState<Result>();
  const [busy, lock] = useState(false);
  const [error, fail] = useState("");
  const guard = useRef(false);
  const local = mode === "local";
  const errors: Record<string, string> = {
    expired: s(
      "设置或数据有变化，请重新预览。",
      "Settings or data changed. Preview again.",
    ),
    no_evidence: s(
      "这条回复缺少可对照的两组分数。",
      "Two comparable rankings are unavailable for this reply.",
    ),
    no_key: s("未配置 OpenAI API 密钥。", "OpenAI API key not configured."),
    subscription: s(
      "Codex 复核未完成，请检查登录状态和所选模型。",
      "Codex could not complete the check. Verify sign-in and model.",
    ),
    busy: s("已有一条回复正在复核。", "Another review is in progress."),
    disabled: s("复核已关闭。", "Review is off."),
  };
  async function run() {
    if (guard.current) return;
    guard.current = true;
    lock(true);
    fail("");
    done(undefined);
    try {
      const ticket: Ticket =
        preview ?? (await api("inference/preview", "POST", { reply_id: rid }));
      if (ticket.mode !== mode) throw Error("expired");
      if (!local && !preview) {
        show(ticket);
        return;
      }
      const result: Result = await api("inference/run", "POST", {
        ticket: ticket.ticket,
        confirmed: true,
      });
      done(result);
      show(undefined);
    } catch (err) {
      show(undefined);
      const code = err instanceof Error ? err.message : "";
      fail(
        Object.hasOwn(errors, code)
          ? errors[code]
          : s(
              "未获得有效结果。未重试，原排名保持不变。",
              "No valid result. No retry. The original ranking is unchanged.",
            ),
      );
    } finally {
      lock(false);
      guard.current = false;
    }
  }
  if (!mode || mode === "basic")
    return reader ? (
      <p className="inference-origin">
        {s(
          "本条评分使用了本地 READER。",
          "Local READER contributed to this score.",
        )}
      </p>
    ) : null;
  return (
    <section
      className="inference-check"
      aria-label={s("指纹复核", "Fingerprint review")}
    >
      <div className="inference-action">
        <div>
          <h3>
            {s("指纹复核", "Fingerprint review")} <span>{title[mode]}</span>
          </h3>
          <p>
            {reader &&
              s(
                "本条评分使用了本地 READER。",
                "Local READER contributed to the score. ",
              )}
            {local
              ? s(
                  "检查两组指纹的首位是否一致。",
                  "Check whether both rankings agree.",
                )
              : s(
                  "独立复核两组分数，保留原排名和回执。",
                  "Review two sets of scores without changing the ranking or receipt.",
                )}
          </p>
        </div>
        {!preview && !result && (
          <button type="button" disabled={busy} onClick={() => void run()}>
            {busy
              ? s("处理中…", "Working…")
              : local
                ? s("本地复核", "Check locally")
                : s("预览复核", "Preview review")}
          </button>
        )}
      </div>
      {preview && (
        <div className="inference-preview">
          <b>{preview.model}</b> ·{" "}
          {mode === "api"
            ? s(
                "发送 1 次 API 请求，可能产生费用。",
                "One API request. Charges may apply.",
              )
            : s(
                "使用 1 次 Codex 订阅调用。",
                "One call using your Codex plan.",
              )}
          <p>
            {s(
              "仅发固定说明和 34 组匿名数字。不会发送正文、历史、候选名称或回执。",
              "Only fixed instructions and 34 anonymous rows. No chat text, history, candidate names or receipt.",
            )}
          </p>
          <details>
            <summary>{s("查看发送内容", "Show request content")}</summary>
            <p>
              {s(
                "每行依次是随机编号、第一组名次和万分比、第二组名次和万分比。",
                "Columns show a random ID, then rank and basis points for each ranking.",
              )}
            </p>
            <pre>
              {preview.instruction + "\n" + JSON.stringify(preview.rows)}
            </pre>
          </details>
          <div className="inference-buttons">
            <button
              type="button"
              disabled={busy}
              onClick={() => show(undefined)}
            >
              {s("取消", "Cancel")}
            </button>
            <button
              type="button"
              className="inference-submit"
              disabled={busy}
              onClick={() => void run()}
            >
              {busy
                ? s("正在复核…", "Reviewing…")
                : s("确认并复核一次", "Confirm one review")}
            </button>
          </div>
        </div>
      )}
      {result && (
        <div className="inference-result" role="status">
          <b>
            {result.candidate
              ? (result.agreement
                  ? s("两组首位一致", "Both leaders agree")
                  : s("复核倾向", "Review favors")) +
                " · " +
                result.candidate
              : s(
                  "证据不足，未确定单一候选",
                  "Insufficient evidence for one candidate",
                )}
          </b>
          {!local && (
            <small>
              {s("输入", "Input")} {result.input_tokens} · {s("输出", "Output")}{" "}
              {result.output_tokens} tokens
            </small>
          )}
          <p>
            {s(
              "仅供参考，不能证明服务端切换了模型。",
              "Advisory only. This cannot establish a routing change.",
            )}
          </p>
          {!local && (
            <button type="button" onClick={() => done(undefined)}>
              {s("收起", "Dismiss")}
            </button>
          )}
        </div>
      )}
      {error && (
        <p className="inference-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
