import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";
import { availableHooks, HookReview, useHookGuide } from "./hook-review";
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
  supported?: boolean;
  auto_retest?: boolean;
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
  onConfigured: (settings: Fields) => void;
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

function useResource<T>(api: LocalApi, path: string, enabled = true) {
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
      return true;
    } catch {
      if (id === rev.current) fail(true);
      return false;
    }
  }, [api, path, update]);
  useEffect(() => {
    if (enabled) void read();
    return () => {
      rev.current++;
    };
  }, [read, enabled]);
  return { data, read, update, failed };
}

type SetupResult = {
  setup: Setup;
  settings: Fields;
  changed: Component[];
  issues?: Partial<Record<Component, string>>;
};
const localFeatures = [
  "monitor_enabled",
  "recovery_enabled",
  "capture_enabled",
  "codex_enabled",
  "features_enabled",
  "receipts_enabled",
  "rollouts_enabled",
  "inference_enabled",
  "probe_context_enabled",
  "drift_enabled",
  "reminders_enabled",
  "desktop_reminders",
  "reply_reminders",
];

export function QuickSetup({
  api,
  settings,
  connected,
  onConfigured,
  system,
  guide,
  home = false,
  onBusy,
}: Pick<Props, "api" | "settings" | "connected" | "onConfigured"> & {
  system?: ReturnType<typeof useResource<Setup>>;
  guide?: ReturnType<typeof useHookGuide>;
  home?: boolean;
  onBusy?: (active: boolean) => void;
}) {
  const { locale } = useI18n();
  const s = (zh: string, en: string) => (locale === "en" ? en : zh);
  const storing = !!(settings.save_raw || settings.store_vectors);
  const paused =
    storing ||
    !settings.capture_enabled ||
    !settings.codex_enabled ||
    !settings.features_enabled;
  const offer = !settings.monitor_enabled || paused;
  const localGuide = useHookGuide();
  const review = guide ?? localGuide;
  const local = useResource<Setup>(
    api,
    "setup/options",
    home && (offer || review.pending),
  );
  const service = system ?? local;
  const sys = service.data;
  const [running, setRunning] = useState(false);
  const [done, setDone] = useState<SetupResult>();
  const [error, setError] = useState(false);
  const [hidden, hide] = useState(false);
  if (home && !sys && local.failed && connected && (offer || review.pending))
    return (
      <div className="panel-connection" role="alert">
        <span>
          {s(
            "暂时无法读取启动设置。可以重试，已有配置会保留。",
            "Could not load startup options. Retry without changing existing settings.",
          )}
        </span>
        <button
          disabled={running}
          aria-busy={running}
          onClick={async () => {
            setRunning(true);
            try {
              await local.read();
            } finally {
              setRunning(false);
            }
          }}
        >
          {running ? s("正在刷新…", "Refreshing…") : s("重试", "Retry")}
        </button>
      </div>
    );
  if (!sys?.windows || !sys.supported) return null;
  const hooks = availableHooks(sys);
  const needsReview = review.pendingFor(hooks);
  const needsRestart =
    sys.receipts === "installed" && sys.connection !== "listening";
  const dialog =
    review.showing && hooks.length > 0 ? (
      <HookReview
        api={api}
        hooks={hooks}
        legacy={sys.hook === "legacy"}
        guide={review}
        refresh={async () => {
          await service.read();
        }}
        restart={needsRestart && sys.connection !== "repair"}
      />
    ) : null;
  const components: [Component, string][] = [
    ["startup", s("登录自启", "Start at sign-in")],
    ["notifications", s("桌面通知", "Desktop alerts")],
    ["receipts", s("型号回执", "Model receipts")],
    ["hook", s("回复链接", "Reply links")],
    ["terminal", s("终稿提示", "Final model notices")],
  ];
  const missing = components
    .filter(([key]) => !["installed", "legacy"].includes(sys[key]))
    .map(([, name]) => name);
  if (!sys.supervised) missing.push(s("异常重启", "Crash recovery"));
  const incomplete =
    !!missing.length || storing || localFeatures.some((k) => !settings[k]);
  if (hidden || (!done && !running && (home ? !offer : !incomplete))) {
    // Keep the dialog mounted while a successful check clears the reminder.
    return (
      <>
        {dialog}
        {home && needsReview && !hidden && (
          <div className="panel-connection hg-resume">
            <span>
              {s(
                "回复钩子已创建。若已在 Codex 信任，可直接检查状态。",
                "Reply hooks installed. Already trusted in Codex? Check their status.",
              )}
            </span>
            <button onClick={() => review.show(true)}>
              {s("继续核对", "Continue review")}
            </button>
          </div>
        )}
      </>
    );
  }
  const blocked = components.some(([key]) => sys[key] === "conflict");
  const enable = async () => {
    if (running || !connected) return;
    setRunning(true);
    onBusy?.(true);
    setError(false);
    try {
      const result = await api<SetupResult>("setup/recommended", "POST", {
        confirm: true,
        stop_storage: storing,
        resume_retests: !!sys.auto_retest,
      });
      service.update(result.setup);
      onConfigured(result.settings);
      setDone(result);
      const created = availableHooks(result.setup).filter((k) =>
        result.changed.includes(k),
      );
      if (created.length) {
        review.remember(created, created);
        review.show(true);
      }
    } catch {
      setError(true);
      void service.read();
    } finally {
      setRunning(false);
      onBusy?.(false);
    }
  };
  return (
    <>
      {dialog}
      <div
        className={home ? "quick-setup qs-home" : "quick-setup"}
        aria-busy={running}
      >
        <span className="qs-icon">
          <Glyph name={done && !incomplete ? "check" : "monitor"} size={24} />
        </span>
        <div className="qs-copy" aria-live="polite">
          <h2>
            {running
              ? s("正在配置星鉴…", "Setting up Startrace…")
              : done
                ? incomplete
                  ? s("部分功能未就绪", "Some features need attention")
                  : s("本机监控已配置", "Local monitoring is set up")
                : home
                  ? s("让星鉴在后台自动运行", "Run Startrace in the background")
                  : s("一次配好日常监控", "Set up everyday monitoring")}
          </h2>
          {running ? (
            <p>
              {s(
                "正在检查启动、通知和 Codex 接入，请稍候。",
                "Checking startup, notifications and Codex integration.",
              )}
            </p>
          ) : done ? (
            <>
              {!!missing.length && (
                <p>
                  {s("待处理", "Needs attention")} ·{" "}
                  {missing.join(s("、", ", "))}
                </p>
              )}
              {components.map(
                ([key, name]) =>
                  done.issues?.[key] && (
                    <p key={key}>
                      {name} ·{" "}
                      {s(
                        done.issues[key]!,
                        "Setup failed. Check access and installation in Integrations.",
                      )}
                    </p>
                  ),
              )}
              {done.issues?.receipts && (
                <p>
                  {s(
                    "已保留原来的 Codex 启动方式。日常监控可独立运行。",
                    "Your existing Codex launcher was kept. Monitoring can run independently.",
                  )}
                </p>
              )}
              {blocked && (
                <p>
                  {s(
                    "已保留冲突的配置。可在「启动与接入」查看。",
                    "Conflicting settings were left intact. See Integrations.",
                  )}
                </p>
              )}
              {!sys.supervised && (
                <p>
                  {s(
                    "双击 Start.cmd 连接后台守护。",
                    "Open Start.cmd to connect crash recovery.",
                  )}
                </p>
              )}
              {needsRestart && (
                <p>
                  {s(
                    "请保存工作，完全退出并重启 Codex，让型号回执生效。",
                    "Save your work, fully quit and restart Codex to receive model reports.",
                  )}
                </p>
              )}
              {needsReview && (
                <p>
                  {s(
                    "回复钩子已创建。若已在 Codex 信任，可直接检查状态。",
                    "Reply hooks installed. Already trusted in Codex? Check their status.",
                  )}
                </p>
              )}
              {sys.receipts === "installed" && (
                <p className="qs-note">
                  {s(
                    "重启后如果 Codex 提示连接中断，请在「启动与接入」选择「恢复 Codex 默认启动」。",
                    "If Codex disconnects after restarting, choose Restore Codex startup in Integrations.",
                  )}
                </p>
              )}
              {!incomplete && !needsRestart && !needsReview && (
                <p>
                  {s(
                    "可以关闭面板。下次登录 Windows 后星鉴会自动运行。",
                    "You can close this panel. Startrace will start at Windows sign-in.",
                  )}
                </p>
              )}
            </>
          ) : (
            <>
              <p>
                {s(
                  "登录 Windows 后自动启动，异常退出时自动重启。记录新回复的型号和指纹，发现变化时在桌面和回复旁提醒。",
                  "Start at Windows sign-in, recover from crashes and track new replies. Get alerts on the desktop and beside replies.",
                )}
              </p>
              <p className="qs-note">
                {s(
                  "只在本机分析 Codex 主会话，不保存原文和语义向量。先检查回执连接，通过后才设置启动入口。回复钩子需在 Codex 审核。",
                  "Analyze Codex main threads locally without saving text or vectors. A local connection check runs before changing the launcher. Review reply hooks in Codex.",
                )}
              </p>
              {storing && (
                <p>
                  {s(
                    "将停止保存原文和语义向量，已有记录保留。",
                    "New text and vector storage will stop. Existing records are kept.",
                  )}
                </p>
              )}
              <p className="qs-cost">
                {sys.auto_retest
                  ? s(
                      "之前授权的自动复测可能恢复，发题会消耗订阅额度。",
                      "Previously authorized automatic retests may resume and use quota.",
                    )
                  : s(
                      "日常监控不耗额度，不自动发题。",
                      "Monitoring uses no quota. No automatic tests.",
                    )}
              </p>
              <details>
                <summary>
                  {s("查看权限与影响", "Permissions and changes")}
                </summary>
                <p>
                  {s(
                    "仅更改当前用户的自启、通知、CODEX_CLI_PATH 和 hooks.json。诊断流可能含对话，仅在本机内存处理。开启回执、指纹、灰测线索与变化提醒。不会代替你批准 Codex 权限。",
                    "Changes sign-in, notifications, CODEX_CLI_PATH and hooks.json for your user. Diagnostics may contain messages and are processed in memory. Enables receipts, fingerprints, rollout checks and alerts. Codex permissions remain yours to approve.",
                  )}
                </p>
              </details>
            </>
          )}
          {error && (
            <p role="alert">
              {s(
                "未能确认设置。请检查服务连接和权限，再试一次。",
                "Could not verify setup. Check service access and retry.",
              )}
            </p>
          )}
        </div>
        <div className="qs-actions">
          {!done ? (
            <button
              className="qs-start"
              disabled={!connected || running}
              aria-busy={running}
              onClick={enable}
            >
              {running
                ? s("配置中…", "Setting up…")
                : s("一键启用", "Enable all")}{" "}
              <Glyph name="arrow" size={16} />
            </button>
          ) : needsReview ? (
            <button className="qs-start" onClick={() => review.show(true)}>
              {s("继续核对", "Continue review")}
            </button>
          ) : (
            <button
              className="qs-start"
              onClick={() => {
                setDone(undefined);
                if (home) hide(true);
              }}
            >
              {s("知道了", "Got it")}
            </button>
          )}
          {home &&
            !running &&
            (done ? (
              <a href="#analysis-settings?section=system">
                {s("查看设置", "View settings")}
              </a>
            ) : (
              <button onClick={() => hide(true)}>
                {s("暂不启用", "Not now")}
              </button>
            ))}
        </div>
      </div>
    </>
  );
}

export function Preferences({
  api,
  connected,
  settings: f,
  save,
  onConfigured,
  download,
  clear,
}: Props) {
  const { t, locale, date } = useI18n();
  const s = (zh: string, en: string) => (locale === "en" ? en : zh);
  const windows = useResource<Setup>(api, "setup/options");
  const guide = useHookGuide();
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
    let frame = 0;
    const followSection = () => {
      const [path, query] = location.hash.split("?", 2);
      if (path !== "#analysis-settings") return;
      const params = new URLSearchParams(query);
      const target = params.get("section");
      if (!target) return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => openSection(target, false));
      if (target === "system" && params.get("review") === "hooks") {
        // A shared link can open the instructions, never perform a check.
        params.delete("review");
        history.replaceState(history.state, "", path + "?" + params);
        guide.show(true);
      }
    };
    followSection();
    window.addEventListener("hashchange", followSection);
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
      window.removeEventListener("hashchange", followSection);
      window.removeEventListener("scroll", scroll);
    };
  }, [guide.show]);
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
  async function readAll() {
    const statuses = await Promise.all([
      monitor.read(),
      probes.read(),
      windows.read(),
      weekly.read(),
    ]);
    return statuses.every(Boolean);
  }
  function refresh() {
    void apply(
      "refresh",
      async () => {
        if (!(await readAll())) throw Error();
      },
      t("已刷新"),
      s(
        "部分状态未更新。请检查后台连接。",
        "Some statuses could not be refreshed. Check the local service.",
      ),
    );
  }
  async function apply(
    key: string,
    work: () => Promise<void>,
    success = t("已保存"),
    failure = s(
      "无法确认更改。请先刷新状态，再核对连接及本机权限。",
      "Could not verify changes. Refresh the status and check the connection and local permissions.",
    ),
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
        message: failure,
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
      sys?.receipts === "installed" || sys?.receipts === "repair"
        ? s(
            "接入后若 Codex 提示连接中断，可恢复原启动方式。日常监控继续运行，部分型号回执可能缺失。",
            "If Codex disconnects after setup, restore its default startup. Monitoring continues, but model receipts may be unavailable.",
          )
        : s(
            "先验证本机连接，通过后才更改启动入口。请完全退出 Codex 再打开，必要时重新登录 Windows。",
            "Checks the local connection before changing how Codex starts. Fully restart Codex and sign back into Windows if needed.",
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
    const action = (remove: boolean) => {
      const restore = component === "receipts" && remove;
      const caption = restore
        ? s("恢复 Codex 默认启动", "Restore Codex startup")
        : label;
      return (
        <button
          aria-label={restore ? caption : label + " " + name}
          disabled={busy}
          onClick={() => {
            const question = restore
              ? s(
                  "恢复 Codex 默认启动？只撤销星鉴设置的当前用户启动入口。监控和记录保留。请保存工作后完全退出并重启 Codex。",
                  "Restore Codex startup? Only the launcher set by Startrace will be removed. Your monitoring and records stay intact. Save your work and restart Codex.",
                )
              : label + " " + name + "？\n" + detail + "\n" + help;
            if (!confirm(question)) return;
            void apply(
              component,
              async () => {
                const next = await api<Setup>("setup/options", "POST", {
                  component,
                  enabled: !remove,
                  confirm: true,
                });
                windows.update(next);
                void probes.read();
                if (next[component] !== (remove ? "absent" : "installed"))
                  throw Error();
                if (component === "hook" || component === "terminal") {
                  guide.remember([component], remove ? [] : [component]);
                  if (!remove) guide.show(true);
                }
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
          {pending === component ? s("处理中…", "Working…") : caption}
        </button>
      );
    };
    return (
      <div className="pref-integration" key={component}>
        <div>
          <b>{name}</b>
          <small>{help}</small>
          {component === "receipts" && state === "repair" && action(true)}
        </div>
        <span data-ok={installed}>{labels[state]}</span>
        {!disabled && action(installed)}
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
          <span role="status">
            {pending ? t("正在处理…") : saved ? t("已保存") : ""}
          </span>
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
          <Glyph name={pending ? "refresh" : "check"} size={15} />
          {pending
            ? t("正在处理…")
            : saved
              ? t("已保存")
              : s("日常监控不消耗额度", "Monitoring uses no quota")}
        </div>
      </aside>
      <div className="pref-panels">
        <QuickSetup
          api={api}
          system={windows}
          guide={guide}
          settings={f}
          connected={connected && !pending}
          onBusy={(v) => lock(v ? "preset" : "")}
          onConfigured={(settings) => {
            onConfigured(settings);
            void monitor.read();
            void probes.read();
          }}
        />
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
            aria-busy={pending === "refresh"}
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
            <button disabled={busy} onClick={refresh}>
              {pending === "refresh" ? t("正在刷新…") : s("重试", "Retry")}
            </button>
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
                    plan.screening,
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
                  disabled={busy}
                  key={k}
                  aria-busy={pending === k}
                  onClick={() =>
                    void apply(
                      k,
                      () => download(k),
                      s("已交给浏览器下载", "Download sent to your browser"),
                      s(
                        "导出未完成。请检查后台连接，再重新导出。",
                        "Export failed. Check the local service and export again.",
                      ),
                    )
                  }
                >
                  {pending === k
                    ? s("正在导出…", "Exporting…")
                    : k.toUpperCase()}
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
                aria-busy={pending === "clear"}
                className="danger"
                onClick={() => {
                  if (
                    prompt(
                      t(
                        "清空所有观测、诊断、基线和采集进度。独立备份和训练产物将保留。输入 CLEAR 确认",
                      ),
                    ) === "CLEAR"
                  )
                    void apply(
                      "clear",
                      async () => {
                        await clear();
                        await readAll();
                      },
                      t("已清空观测记录"),
                    );
                }}
              >
                {pending === "clear" ? t("正在处理…") : t("清空观测数据库")}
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
                {sysItems.slice(1, 4).map(integration)}
                {sys.supported && availableHooks(sys).length > 0 && (
                  <div className="hg-settings">
                    <span>
                      {s(
                        "这里可以检查钩子的授权状态，已信任的项目无需再次授权。",
                        "Check hook access here. Already trusted hooks need no further approval.",
                      )}
                    </span>
                    <button disabled={busy} onClick={() => guide.show(true)}>
                      {guide.pendingFor(availableHooks(sys))
                        ? s("继续核对", "Continue review")
                        : s("查看授权指引", "Review hook access")}
                    </button>
                  </div>
                )}
                {integration(sysItems[4])}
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
                    "退出不会停止后台监控。双击 Start.cmd 可重新连接默认浏览器。",
                    "Monitoring continues after you sign out. Double-click Start.cmd to reconnect your default browser.",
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
