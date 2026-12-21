import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";
import { InferenceSettings } from "./inference";
import { ReceiptHelp, ReleaseSettings } from "./release-settings";
import { ThemeRules } from "./theme";
import { Access, type Probes } from "./dubias-lab";
import type { LocalApi } from "./gray-lab";
import type { MonitorReport } from "./codex-monitor";

type Component = "startup" | "notifications" | "receipts" | "hook" | "terminal";
type State =
  "installed" | "absent" | "conflict" | "legacy" | "repair" | "unavailable";
type Setup = Record<Component, State> & {
  windows: boolean;
  supervised: boolean;
  connection: "listening" | "unattached" | "repair" | "restart";
};
type Weekly = {
  automatic: boolean;
  updating: boolean;
  failed: boolean;
  due: string;
};
type Fields = Record<string, boolean | number>;
type Props = {
  api: LocalApi;
  connected: boolean;
  settings: Fields;
  save: (patch: Fields) => Promise<void>;
  download: (kind: string) => Promise<void>;
  clear: () => Promise<void>;
};
const groups = [
  ["monitor", "monitor", "日常监控", "Monitoring"],
  ["scores", "fingerprint", "指纹与复核", "Fingerprints"],
  ["alerts", "bell", "变化提醒", "Alerts"],
  ["checks", "refresh", "体检与复测", "Checkups"],
  ["privacy", "history", "数据与隐私", "Privacy"],
  ["system", "display", "启动与接入", "Integrations"],
  ["app", "settings", "外观与更新", "Appearance"],
] as const;

function Switch({
  name,
  help,
  checked,
  change,
  disabled = false,
  warn = false,
}: {
  name: string;
  help: ReactNode;
  checked: boolean;
  change: (v: boolean) => void;
  disabled?: boolean;
  warn?: boolean;
}) {
  return (
    <label className="setting pref-line">
      <span>
        <b>{name}</b>
        <small className={warn ? "pref-warn" : ""}>{help}</small>
      </span>
      <input
        aria-label={name}
        type="checkbox"
        disabled={disabled}
        checked={checked}
        onChange={(e) => change(e.target.checked)}
      />
    </label>
  );
}

function useResource<T>(api: LocalApi, path: string) {
  const [data, set] = useState<T>();
  const [failed, fail] = useState(false);
  const rev = useRef(0);
  const update = useCallback((next: T) => {
    rev.current++;
    set(next);
    fail(false);
  }, []);
  const read = useCallback(async () => {
    const id = ++rev.current;
    try {
      const fresh = await api<T>(path);
      if (id === rev.current) update(fresh);
    } catch {
      if (id === rev.current) fail(true);
    }
  }, [api, path, update]);
  useEffect(() => {
    void read();
    return () => {
      rev.current++;
    };
  }, [read]);
  return { data, read, update, failed };
}

export function Preferences({
  api,
  connected,
  settings: f,
  save,
  download,
  clear,
}: Props) {
  const { t, locale, date } = useI18n();
  const s = (zh: string, en: string) => (locale === "en" ? en : zh);
  const windows = useResource<Setup>(api, "setup/options");
  const monitor = useResource<MonitorReport>(api, "codex-monitor");
  const probes = useResource<Probes>(api, "probes");
  const weekly = useResource<{ weekly?: Weekly }>(api, "gray-lab");
  const sys = windows.data,
    plan = probes.data?.config,
    schedule = weekly.data?.weekly;
  const [pending, lock] = useState("");
  const [feedback, notify] = useState<{ error: boolean; message: string }>();
  const [active, select] = useState("monitor");
  const [days, setDays] = useState(String(f.retention_days));
  const busy = !!pending || !connected;
  const monitorOn = !!f.monitor_enabled;
  const recOn = f.receipts_enabled !== false;
  const muted = f.reminders_enabled === false;
  const noAlerts = f.desktop_reminders === false && f.reply_reminders === false;
  const openSection = (id: string, smooth = true) => {
    const element = document.getElementById("pref-" + id);
    if (!element) return;
    select(id);
    element.scrollIntoView({
      block: "start",
      behavior:
        smooth && !matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "smooth"
          : "instant",
    });
    element.focus({ preventScroll: true });
  };
  useEffect(() => {
    const target = new URLSearchParams(location.hash.split("?")[1]).get(
      "section",
    );
    const frame = requestAnimationFrame(() => {
      if (target) openSection(target, false);
    });
    let queued = 0;
    const update = () => {
      queued = 0;
      const line = window.innerWidth < 800 ? 196 : 132;
      const current = groups
        .filter(
          ([key]) =>
            (document.getElementById("pref-" + key)?.getBoundingClientRect()
              .top ?? Infinity) <= line,
        )
        .at(-1);
      select(
        window.innerHeight + window.scrollY >=
          document.documentElement.scrollHeight - 3
          ? "app"
          : (current?.[0] ?? "monitor"),
      );
    };
    const scroll = () => {
      if (!queued) queued = requestAnimationFrame(update);
    };
    window.addEventListener("scroll", scroll, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      cancelAnimationFrame(queued);
      window.removeEventListener("scroll", scroll);
    };
  }, []);
  useEffect(() => setDays(String(f.retention_days)), [f.retention_days]);
  useEffect(() => {
    if (!feedback || feedback.error) return;
    const id = setTimeout(() => notify(undefined), 2300);
    return () => clearTimeout(id);
  }, [feedback]);
  useEffect(() => {
    if (!schedule?.updating) return;
    const id = setTimeout(() => void weekly.read(), 4000);
    return () => clearTimeout(id);
  }, [schedule, weekly.read]);
  useEffect(() => {
    if (!connected || pending) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") {
        void monitor.read();
        void probes.read();
      }
    }, 15000);
    return () => clearInterval(timer);
  }, [connected, pending, monitor.read, probes.read]);
  function refresh() {
    void monitor.read();
    void probes.read();
    void windows.read();
    void weekly.read();
  }
  async function apply(
    key: string,
    work: () => Promise<void>,
    success = t("已保存"),
  ) {
    if (busy) return false;
    lock(key);
    notify(undefined);
    try {
      await work();
      notify({ error: false, message: success });
      return true;
    } catch {
      notify({
        error: true,
        message: s(
          "没有保存。请刷新状态，检查连接及本机权限。",
          "Could not save. Refresh and check the connection and local permissions.",
        ),
      });
      return false;
    } finally {
      lock("");
    }
  }
  function patch(values: Fields) {
    return apply("settings", async () => {
      await save(values);
      void monitor.read();
      void probes.read();
    });
  }
  const blocked = [
    !f.capture_enabled && t("接收观测事件"),
    !f.codex_enabled && t("允许 Codex 只读采集"),
    !f.features_enabled && t("提取行为特征"),
  ].filter(Boolean);
  const storing = [
    f.save_raw && t("保存过滤后的问答原文"),
    f.store_vectors && t("保存语义向量"),
  ].filter(Boolean);
  const paused = !!(blocked.length || storing.length);
  const needs = [
    blocked.length ? s("开启", "Enable ") + blocked.join(s("、", ", ")) : "",
    storing.length ? s("关闭", "Disable ") + storing.join(s("、", ", ")) : "",
  ]
    .filter(Boolean)
    .join(s("，", ", "));
  const report = monitor.data;
  const running =
    connected &&
    monitorOn &&
    !paused &&
    !monitor.failed &&
    report?.state === "running";
  const unknown = s("未能读取", "Unavailable"),
    wait = s("检查中", "Checking"),
    off = s("已关闭", "Off");
  const monLabel = !connected
    ? s("连接中断", "Disconnected")
    : !monitorOn
      ? off
      : paused
        ? s("已暂停", "Paused")
        : monitor.failed
          ? unknown
          : running
            ? s("运行中", "Running")
            : report?.state === "degraded"
              ? s("需检查", "Check service")
              : s("启动中", "Starting");
  const connection = plan?.receipt ?? sys?.connection;
  const receiptLabel = !recOn
    ? off
    : !running
      ? s("等待监控", "Waiting")
      : connection === "listening"
        ? s("正在监听", "Listening")
        : connection === "restart"
          ? s("需重启 Codex", "Restart Codex")
          : connection === "repair"
            ? s("需修复", "Repair needed")
            : connection === "unattached"
              ? s("未接入", "Not linked")
              : windows.failed && probes.failed
                ? unknown
                : wait;
  const auto = plan?.enabled && plan.auto;
  const retestLabel = probes.failed
    ? unknown
    : !plan
      ? wait
      : !auto
        ? off
        : !running || !recOn || !plan.ready
          ? s("已暂停", "Paused")
          : plan.remaining === 0
            ? s("今日已达上限", "Daily limit reached")
            : s("已开启", "Enabled");
  const quota = s("不消耗额度", "No quota");
  function toggle(
    key: string,
    name: string,
    help: string,
    opts: { warning?: string; defaultOn?: boolean } = {},
  ) {
    return (
      <Switch
        name={name}
        help={help}
        checked={!!(f[key] ?? opts.defaultOn)}
        disabled={busy}
        warn={!!opts.warning}
        change={(value) => {
          if (value && opts.warning && !confirm(opts.warning)) return;
          void patch({ [key]: value });
        }}
      />
    );
  }
  function title(id: string, heading: string, note?: string) {
    return (
      <div className="pref-heading">
        <h2 id={"heading-" + id}>{heading}</h2>
        {note && <small>{note}</small>}
      </div>
    );
  }
  function block(id: string, children: ReactNode) {
    return (
      <div
        key={id}
        id={"pref-" + id}
        role="region"
        aria-labelledby={"heading-" + id}
        tabIndex={-1}
        className="pref-block"
      >
        {children}
      </div>
    );
  }
  const panels = [
    [
      "monitor",
      "monitor",
      s("后台监控", "Monitoring"),
      monLabel,
      running,
      monitorOn && !running,
    ],
    [
      "system",
      "display",
      s("型号回执", "Model receipts"),
      receiptLabel,
      recOn && running && connection === "listening",
      recOn && running && connection !== "listening",
    ],
    [
      "checks",
      "refresh",
      s("自动复测", "Automatic retests"),
      retestLabel,
      auto && running && recOn && plan?.ready && !!plan.remaining,
      auto && (!running || !recOn || !plan?.ready),
    ],
  ] as const;
  const sysItems: [Component, string, string, string][] = [
    [
      "startup",
      s("登录 Windows 时启动星鉴", "Start at sign-in"),
      s(
        "登录后在后台运行，沿用监控开关。",
        "Runs in the background and keeps your monitoring choice.",
      ),
      s(
        "仅更改当前用户的启动快捷方式。",
        "Changes only your Windows startup shortcut.",
      ),
    ],
    [
      "receipts",
      s("从原图标接入 Codex", "Connect the regular Codex shortcut"),
      s(
        "让星鉴收到服务端型号。更改后请完全退出 Codex 再打开，必要时重新登录 Windows。",
        "Receive model reports. Fully restart Codex, then sign back into Windows if needed.",
      ),
      s(
        "这会更改当前用户的 CODEX_CLI_PATH。启用后，可能含正文的诊断流会经过本机内存，不保存原报文。",
        "Changes your CODEX_CLI_PATH. When enabled, diagnostics may contain text and are processed in memory without saving raw traffic.",
      ),
    ],
    [
      "hook",
      s("在回复旁显示指标链接", "Show a link beside replies"),
      s(
        "让 Codex 显示型号、指纹和详情链接。启用后需在 Codex 审核。",
        "Adds model, fingerprint and detail links. Review the change in Codex.",
      ),
      s(
        "这会更改当前用户的 Codex 提交钩子。启用后星鉴可在本机分析最终答复。",
        "Changes your Codex submit hook to allow local analysis of final answers.",
      ),
    ],
    [
      "terminal",
      s("回复完成后补充型号", "Show a final model notice"),
      s(
        "等最终回执到达后追加提示，需开启回复提醒并在 Codex 审核。",
        "Adds a notice when the final receipt arrives. Requires reply alerts and Codex approval.",
      ),
      s(
        "这会更改当前用户的 Codex 完成钩子。",
        "Changes your Codex completion hook.",
      ),
    ],
    [
      "notifications",
      s("注册 Windows 通知", "Register Windows notifications"),
      s(
        "允许系统显示星鉴通知。接收哪些提醒在「变化提醒」中选择。",
        "Registers the app with Windows. Choose delivery in Alerts.",
      ),
      s(
        "这会更改当前用户的通知快捷方式和应用注册。",
        "Changes this user's notification shortcut and app registration.",
      ),
    ],
  ];
  function integration([
    component,
    name,
    help,
    detail,
  ]: (typeof sysItems)[number]) {
    const state = sys?.[component] || "unavailable";
    const installed = state === "installed";
    const disabled =
      state === "unavailable" || state === "conflict" || state === "legacy";
    const labels: Record<State, string> = {
      installed: s("已配置", "Configured"),
      absent: s("未配置", "Not set up"),
      repair: s("需修复", "Repair needed"),
      conflict: s("已有其他配置，已保护", "Other configuration protected"),
      legacy: s(
        "已保留旧版配置，请在 Codex 核对",
        "Existing setup kept. Check in Codex.",
      ),
      unavailable: s("当前环境不可用", "Unavailable here"),
    };
    const label = installed
      ? s("撤销", "Remove")
      : state === "repair"
        ? s("修复", "Repair")
        : s("启用", "Enable");
    return (
      <div className="pref-integration" key={component}>
        <div>
          <b>{name}</b>
          <small>{help}</small>
        </div>
        <span data-ok={installed}>{labels[state]}</span>
        {!disabled && (
          <button
            aria-label={label + " " + name}
            disabled={busy}
            onClick={() => {
              if (!confirm(label + " " + name + "？\n" + detail + "\n" + help))
                return;
              void apply(
                component,
                async () => {
                  const next = await api<Setup>("setup/options", "POST", {
                    component,
                    enabled: !installed,
                    confirm: true,
                  });
                  windows.update(next);
                  void probes.read();
                  if (next[component] !== (installed ? "absent" : "installed"))
                    throw Error();
                },
                component === "receipts"
                  ? s(
                      "已保存。请完全退出 Codex 再打开，必要时重新登录 Windows。",
                      "Restart Codex. Sign back into Windows if needed.",
                    )
                  : t("已保存"),
              );
            }}
          >
            {pending === component ? s("处理中…", "Working…") : label}
          </button>
        )}
      </div>
    );
  }
  const connectionIssue =
    windows.failed || monitor.failed || probes.failed || weekly.failed;
  const saved = feedback && !feedback.error && feedback.message === t("已保存");
  return (
    <div className="preferences">
      {feedback && !saved && (
        <div className="pref-toast" role={feedback.error ? "alert" : "status"}>
          {!feedback.error && <Glyph name="check" />}
          {feedback.message}
          {feedback.error && (
            <button
              onClick={() => {
                notify(undefined);
                refresh();
              }}
            >
              {s("刷新", "Refresh")}
            </button>
          )}
        </div>
      )}
      <aside className="pref-sidebar">
        <div className="pref-mobile">
          <label htmlFor="pref-jump">{s("设置分区", "Sections")}</label>
          <span role="status">{saved ? t("已保存") : ""}</span>
          <select
            id="pref-jump"
            value={active}
            onChange={(e) => openSection(e.target.value, false)}
          >
            {groups.map(([id, , zh, en]) => (
              <option key={id} value={id}>
                {s(zh, en)}
              </option>
            ))}
          </select>
        </div>
        <nav aria-label={s("设置分区", "Settings sections")}>
          {groups.map(([id, glyph, zh, en]) => (
            <button
              key={id}
              aria-current={id === active ? "location" : undefined}
              onClick={() => openSection(id)}
            >
              <Glyph name={glyph} size={18} />
              <span>{s(zh, en)}</span>
            </button>
          ))}
        </nav>
        <div className="pref-aside-foot" role="status">
          <Glyph name="check" size={15} />
          {saved
            ? t("已保存")
            : s("日常监控不消耗额度", "Monitoring uses no quota")}
        </div>
      </aside>
      <div className="pref-panels">
        <div className="pref-health">
          {panels.map(([id, glyph, label, value, good, warn]) => (
            <button
              key={id}
              onClick={() => openSection(id)}
              data-kind={good ? "good" : warn ? "check" : "idle"}
            >
              <Glyph name={glyph} size={24} />
              <span>
                {label}
                <b>
                  <i />
                  {value}
                </b>
              </span>
              <Glyph name="next" size={15} />
            </button>
          ))}
          <button
            className="pref-sync"
            aria-label={s("刷新运行状态", "Refresh status")}
            title={s("刷新运行状态", "Refresh status")}
            disabled={busy}
            onClick={refresh}
          >
            <Glyph name="refresh" size={17} />
          </button>
        </div>
        {connectionIssue && (
          <div className="pref-advice" role="alert">
            {s(
              "部分状态无法读取。若刚刚升级，请重新启动星鉴。",
              "Some statuses are unavailable. Restart Startrace if you just upgraded.",
            )}
            <button onClick={refresh}>{s("重试", "Retry")}</button>
          </div>
        )}
        {block(
          "monitor",
          <section>
            {title("monitor", s("日常监控", "Monitoring"), quota)}
            {toggle(
              "monitor_enabled",
              t("启用 Codex 后台监控"),
              s(
                "自动记录新完成的回复。关掉后保留已有记录，仍能手动体检。",
                "Track newly completed replies. Turning this off keeps history and manual checkups.",
              ),
            )}
            {paused && (
              <div className="pref-advice" role="status">
                <span>
                  <b>
                    {monitorOn
                      ? s("监控已暂停", "Monitoring paused")
                      : s("启用监控前需调整", "Before monitoring can start")}
                  </b>
                  {needs}。
                </span>
                <button
                  disabled={busy}
                  onClick={() => {
                    if (
                      confirm(
                        s(
                          "恢复本机采集并启用后台监控？将",
                          "Enable local monitoring? This will ",
                        ) +
                          needs +
                          s(
                            "。已有记录不变。",
                            " without changing existing records.",
                          ),
                      )
                    )
                      void patch({
                        monitor_enabled: true,
                        codex_enabled: true,
                        capture_enabled: true,
                        features_enabled: true,
                        store_vectors: false,
                        save_raw: false,
                      });
                  }}
                >
                  {s("调整并开启", "Fix and enable")}
                </button>
              </div>
            )}
            {monitorOn && !paused && report?.state === "degraded" && (
              <div className="pref-advice">
                {s(
                  "后台检查异常，请查看运行详情。",
                  "The monitor needs attention.",
                )}
                <a href="#analysis-monitor">{s("查看原因", "See details")} ↗</a>
              </div>
            )}
            {toggle(
              "receipts_enabled",
              s("接收服务端型号回执", "Collect model receipts"),
              s(
                "记录服务端返回的型号。关闭后无法核对型号，自动复测也会暂停。",
                "Keep the reported model. Turning this off pauses automatic retests and model checks.",
              ),
              { defaultOn: true },
            )}
            {recOn && running && sys?.windows && connection !== "listening" && (
              <div className="pref-connect">
                {connection === "restart"
                  ? s(
                      "接入已配置。请重启 Codex，必要时重新登录 Windows。",
                      "Restart Codex and sign back into Windows if needed.",
                    )
                  : s(
                      "还没收到实时回执，检查 Codex 是否已接入。",
                      "No live receipt connection yet. Check the Codex integration.",
                    )}
                <button onClick={() => openSection("system")}>
                  {s("检查接入", "Check setup")} <Glyph name="next" size={14} />
                </button>
              </div>
            )}
            {toggle(
              "inference_enabled",
              t("在本机分析回复指纹"),
              s(
                "按用词和句式估计最像的型号。关闭后仍可看回执。",
                "Compare wording and style. Receipts stay available when off.",
              ),
            )}
            {toggle(
              "probe_context_enabled",
              s("用近期体检辅助识别", "Use recent checkups"),
              s(
                "在回复旁显示同一型号 24 小时内的专测结果。只有数字指纹和 TraceOne 同组一致，才会辅助区分相近候选。不会发题或消耗额度。",
                "Show this model’s last check within 24 hours. Both tests must agree in the same run to break a close tie. No requests or credits used.",
              ),
            )}
            {toggle(
              "rollouts_enabled",
              t("检测 Codex 灰测线索"),
              s(
                "关注分批开放的型号和实验标记。关闭后仍可接收回执、手动体检。",
                "Watch for rollout labels and experiments. Does not control receipts or manual tests.",
              ),
            )}
            {toggle(
              "drift_enabled",
              t("监测回复特征变化"),
              s(
                "比较一段时间内的回答习惯。变化不代表一定换了模型。",
                "Look for shifts in writing over time. A shift alone cannot prove a model switch.",
              ),
            )}
          </section>,
        )}
        {block(
          "scores",
          <div aria-labelledby="inference-title">
            <span className="pref-sr" id="heading-scores">
              {s("指纹与复核", "Fingerprints")}
            </span>
            <InferenceSettings api={api} enabled={!!f.inference_enabled} />
          </div>,
        )}
        {block(
          "alerts",
          <section>
            {title("alerts", s("变化提醒", "Alerts"), quota)}
            {toggle(
              "reminders_enabled",
              s("模型变化提醒", "Model change alerts"),
              s(
                "和首页铃铛同步。静音保留记录与下方选择，不会停止复测。",
                "Same as the home bell. Muting keeps history and preferences. Retests are unaffected.",
              ),
            )}
            {(muted || noAlerts) && (
              <p className="pref-connect">
                {muted
                  ? s(
                      "当前静音。取消静音后按下面的方式提醒，不补发旧消息。",
                      "Muted. New alerts will use the channels below after unmuting.",
                    )
                  : s(
                      "目前只保留记录，选择下方渠道即可接收提醒。",
                      "History only. Select a channel below to receive alerts.",
                    )}
              </p>
            )}
            {toggle(
              "desktop_reminders",
              s("桌面通知", "Desktop notifications"),
              s(
                "面板关闭后也能收到。遵循 Windows 通知和勿扰设置。",
                "Works with the dashboard closed. Respects Windows notification preferences.",
              ),
              { defaultOn: true },
            )}
            {toggle(
              "reply_reminders",
              s("回复旁提醒", "Alerts beside replies"),
              s(
                "提示异常、灰测和补充回执。关闭后仍显示常规型号与指纹。",
                "Show warnings, rollouts and final notices. Ordinary model labels and fingerprints stay visible.",
              ),
              { defaultOn: true },
            )}
            {sys?.windows &&
              f.desktop_reminders &&
              sys.notifications !== "installed" && (
                <div className="pref-connect">
                  {s(
                    "Windows 通知尚未就绪。",
                    "Windows notifications are not ready.",
                  )}
                  <button onClick={() => openSection("system")}>
                    {s("查看接入", "Check setup")}{" "}
                    <Glyph name="next" size={14} />
                  </button>
                </div>
              )}
          </section>,
        )}
        {block(
          "checks",
          <section>
            {title(
              "checks",
              s("体检与复测", "Checkups & retests"),
              s("发题时使用对应渠道额度", "Usage applies when sending tests"),
            )}
            <div className="pref-connect">
              {s(
                "手动体检按所选项目发题，不占自动复测的每日上限。",
                "Manual checkups run selected tests outside the automatic limit.",
              )}
              <a href="#checkup">{s("去体检", "Check up")} ↗</a>
            </div>
            {toggle(
              "active_enabled",
              t("启用主动诊断"),
              s(
                "在「详细分析」里出题、录入答案并评分。开关本身不发题，也不控制体检站。",
                "Generate and grade tasks under Detailed analysis. This switch sends nothing and does not control checkups.",
              ),
            )}
            {schedule && (
              <Switch
                name={s("每周自动更新闭卷题库", "Update questions weekly")}
                checked={schedule.automatic}
                disabled={busy}
                help={
                  s(
                    "联网读取公开资料，不调用模型。",
                    "Fetch public sources without calling a model. ",
                  ) +
                  (schedule.updating
                    ? s("正在更新…", "Updating…")
                    : schedule.failed
                      ? s(
                          "更新失败，已保留原题。",
                          "Update failed. Current questions kept.",
                        )
                      : schedule.automatic && schedule.due
                        ? s("下次更新 ", "Next update ") + date(schedule.due)
                        : "")
                }
                change={(v) =>
                  void apply("weekly", async () => {
                    weekly.update({
                      weekly: await api<Weekly>("gray-lab/weekly", "POST", {
                        automatic: v,
                      }),
                    });
                  })
                }
              />
            )}
            <div className="pref-links">
              <a href="#gray-lab">{s("查看题库", "Question bank")} ↗</a>
              <a href="#checkup-queue">
                {s("查看复测记录", "Retest history")} ↗
              </a>
            </div>
            {plan && (
              <>
                {auto && (!plan.ready || !monitorOn || !recOn || paused) && (
                  <div className="pref-advice">
                    {plan.reason === "cli_unavailable"
                      ? s(
                          "找不到 Codex CLI，自动复测暂不可用。",
                          "Codex CLI is unavailable.",
                        )
                      : plan.reason === "bank_unavailable"
                        ? s(
                            "缺少参考库，请检查安装。",
                            "Reference library missing. Check installation.",
                          )
                        : s(
                            "自动复测需要后台监控正常运行并开启型号回执。",
                            "Automatic retests need monitoring and model receipts.",
                          )}
                    {plan.reason !== "cli_unavailable" &&
                      plan.reason !== "bank_unavailable" && (
                        <button onClick={() => openSection("monitor")}>
                          {s("查看监控", "Monitoring")}
                        </button>
                      )}
                  </div>
                )}
                <Access
                  key={[
                    plan.enabled,
                    plan.auto,
                    plan.limit,
                    plan.traceone,
                    plan.digital,
                    plan.tokenizer,
                  ].join("-")}
                  traceAvailable={!!probes.data?.traceone}
                  config={plan}
                  busy={busy || !!plan.busy}
                  change={async (action, body) =>
                    action === "config" &&
                    apply("checks", async () => {
                      probes.update(
                        await api<Probes>("probes/config", "POST", body),
                      );
                    })
                  }
                />
                <small>
                  {s("今天自动复测已用 ", "Automatic retests today ")}
                  {plan.used} / {plan.limit}
                  {s(
                    " 组。手动体检另计。",
                    " sets. Manual checkups count separately.",
                  )}
                </small>
              </>
            )}
          </section>,
        )}
        {block(
          "privacy",
          <section>
            {title("privacy", s("数据与隐私", "Data & privacy"), quota)}
            <p>
              {s(
                "后台只存特征和指标。关闭下列任一采集权限会暂停日常监控。",
                "Monitoring stores features and metrics only. Turning off any permission below pauses monitoring.",
              )}
            </p>
            {toggle(
              "capture_enabled",
              t("接收观测事件"),
              s(
                "允许星鉴接收新记录。关闭后已有数据仍可查看。",
                "Accept new events. Existing records stay available.",
              ),
            )}
            {toggle(
              "codex_enabled",
              t("允许 Codex 只读采集"),
              s(
                "只读本机 Codex 会话，不修改聊天内容。",
                "Read local Codex sessions without changing them.",
              ),
            )}
            {toggle(
              "features_enabled",
              t("提取行为特征"),
              s(
                "统计长度、措辞和排版。关闭后也无法计算回复指纹。",
                "Measure length, wording and layout. Required for fingerprint scoring.",
              ),
            )}
            <h2 className="pref-subhead">
              {s("对话分支", "Conversation branches")}
            </h2>
            {toggle(
              "monitor_new_branches",
              s("自动监控新建的对话分支", "Include new branches"),
              s(
                "只看开启后新建分支里的新回复，不读取原对话。关闭后仅保留单独授权的分支。",
                "Only new replies in branches created after opt-in. The parent chat is excluded. Turning off keeps individual grants.",
              ),
              {
                warning: s(
                  "将符合条件的新建分支纳入日常监控？不补采旧分支，也不读取原对话或子代理任务。",
                  "Include eligible new branches? Existing branches, parent chats and subagent tasks are excluded.",
                ),
              },
            )}
            <h2 className="pref-subhead">
              {s("额外保存", "Additional storage")}
            </h2>
            <p>
              {s(
                "仅影响之后写入的记录。需要日常监控时，请保持以下两项关闭。",
                "Applies to future records only. Leave both off for background monitoring.",
              )}
            </p>
            {toggle(
              "store_vectors",
              t("保存语义向量"),
              s(
                "将内容含义转换成数字留在本机。开启会暂停后台监控。",
                "Keep a numeric representation of meaning on this computer. Pauses background monitoring.",
              ),
              {
                warning: s(
                  "保存语义向量会暂停后台监控、回执采集和自动复测。已有记录不受影响。确认开启？",
                  "Storing vectors pauses monitoring, receipts and automatic retests. Existing records are unchanged. Continue?",
                ),
              },
            )}
            {toggle(
              "save_raw",
              t("保存过滤后的问答原文"),
              s(
                "过滤后仍可能包含个人信息。开启会暂停后台监控。",
                "Filtered text can still contain personal information. Pauses background monitoring.",
              ),
              {
                warning: s(
                  "后续问答可能以过滤后的原文保存在本机，后台监控、回执采集和自动复测将暂停。已有记录不受影响。确认开启？",
                  "Future records can store filtered text locally. Monitoring, receipts and automatic retests will pause. Existing records are unaffected. Continue?",
                ),
              },
            )}
            {storing.length > 0 && (
              <div className="pref-connect">
                {s("后台采集受限", "Background capture restricted")}
                <button onClick={() => openSection("monitor")}>
                  {s("处理暂停原因", "Resolve")}
                </button>
              </div>
            )}
            <label className="setting pref-line">
              <span>
                <b>{s("详细记录保留天数", "Keep detailed records (days)")}</b>
                <small>
                  {s(
                    "填 0 表示长期保留。缩短后会清理过期记录。",
                    "Use 0 to keep indefinitely. Shortening the period removes expired records.",
                  )}
                </small>
              </span>
              <input
                type="number"
                min={0}
                max={36500}
                disabled={busy}
                value={days}
                onChange={(e) => setDays(e.target.value)}
                onBlur={(e) => {
                  const value = Number(days);
                  if (
                    !days ||
                    !e.target.validity.valid ||
                    !Number.isInteger(value)
                  ) {
                    setDays(String(f.retention_days));
                    notify({
                      error: true,
                      message: s(
                        "保留天数需为 0 到 36500 的整数。",
                        "Enter 0 to 36500 whole days.",
                      ),
                    });
                    return;
                  }
                  if (value === f.retention_days) return;
                  if (!confirm(t("立即按新的保留期清理过期记录？"))) {
                    setDays(String(f.retention_days));
                    return;
                  }
                  void patch({ retention_days: value }).then((ok) => {
                    if (!ok) setDays(String(f.retention_days));
                  });
                }}
              />
            </label>
            <h2 className="pref-subhead">{t("导出观测记录")}</h2>
            <p>{t("全部筛选结果 · 特征和证据 · 不含原文")}</p>
            <div className="actions">
              {["json", "csv", "parquet"].map((k) => (
                <button
                  disabled={!connected}
                  key={k}
                  onClick={() => void download(k)}
                >
                  {k.toUpperCase()}
                </button>
              ))}
            </div>
            <div className="pref-danger">
              <span>
                {s(
                  "删除本机的记录、诊断和基线，保留独立备份与训练产物。",
                  "Delete local records, diagnostics and baselines. Separate backups and trained models remain.",
                )}
              </span>
              <button
                disabled={busy}
                className="danger"
                onClick={() => {
                  if (
                    prompt(
                      t(
                        "清空所有观测、诊断、基线和采集进度。独立备份和训练产物将保留。输入 CLEAR 确认",
                      ),
                    ) === "CLEAR"
                  )
                    void clear().then(refresh);
                }}
              >
                {t("清空观测数据库")}
              </button>
            </div>
          </section>,
        )}
        {block(
          "system",
          <section>
            {title("system", s("启动与接入", "Startup & integrations"), quota)}
            <p>
              {s(
                "以下选项只影响当前 Windows 用户。启用或撤销前都会请你确认。",
                "Changes apply to the current Windows user. Review each change before confirming.",
              )}
            </p>
            {!sys ? (
              <p role="status">{windows.failed ? unknown : wait}</p>
            ) : sys.windows ? (
              <>
                {integration(sysItems[0])}
                {toggle(
                  "recovery_enabled",
                  s("后台异常退出后自动重启", "Recover after a crash"),
                  s(
                    "只在监控有效时重试，最多 3 次。手动停止后不重启。",
                    "Up to three attempts while monitoring is active. Never restarts after a manual stop.",
                  ) +
                    (sys.supervised
                      ? s("守护进程已连接。", " Supervisor connected.")
                      : s(
                          "当前未连接守护进程，下次用 Start.cmd 启动后可用。",
                          " Start with Start.cmd to connect the supervisor.",
                        )),
                  { defaultOn: true },
                )}
                {sysItems.slice(1).map(integration)}
              </>
            ) : (
              <p>
                {s(
                  "当前系统不支持 Windows 接入。",
                  "Windows integration is unavailable on this system.",
                )}
              </p>
            )}
            <ReceiptHelp />
          </section>,
        )}
        {block(
          "app",
          <>
            <span className="pref-sr" id="heading-app">
              {s("外观与更新", "Appearance & updates")}
            </span>
            <ThemeRules />
            <ReleaseSettings api={api} />
            <section className="pref-exit">
              <div>
                <b>{t("实例管理")}</b>
                <small>
                  {s(
                    "退出后需要重新配对，不会停止后台监控。",
                    "You will need to pair again. Monitoring keeps running.",
                  )}
                </small>
              </div>
              <button
                onClick={() => {
                  localStorage.removeItem("amo");
                  location.reload();
                }}
              >
                {t("退出本机面板")}
              </button>
            </section>
          </>,
        )}
      </div>
    </div>
  );
}
