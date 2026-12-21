import { useEffect, useRef, useState, type ComponentType } from "react";
import type { LocalApi } from "./gray-lab";
import type { Digital } from "./dubias-lab";
import { useI18n } from "./i18n";
import { Glyph } from "./reply-match";

type Target = {
  site: "compatible" | "openwebui" | "librechat";
  url: string;
  model: string;
};
type Run = {
  id: string;
  mode: "digital" | "models";
  model: string;
  status: "running" | "complete" | "failed" | "cancelled";
  stage:
    | "opening"
    | "login"
    | "selecting"
    | "sending"
    | "receiving"
    | "scoring"
    | "done";
  calls: number;
  completed: number;
  result?: Digital | null;
  error?: string | null;
};
type Snapshot = {
  ready: boolean;
  reason?: string | null;
  job: (Run & Target & { models: string[] }) | null;
};
type Station = {
  config: { ready: boolean; reason?: string; busy: boolean };
  model: string | null;
  trace_models: string[];
  marked_models?: string[];
  jobs: {
    id: string;
    status: Run["status"] | "partial" | "scheduled";
    model: string;
    calls: number;
    items: string[];
    error?: string;
    results: { digital?: { data?: Digital; error?: string } };
  }[];
};

// Never stop a multi-check session from the one-check control.
function digitalRun(station?: Station): Run | undefined {
  const j = station?.jobs.find(
    (j) => j.items?.length === 1 && j.items[0] === "digital",
  );
  if (!j) return;
  const result = j.results.digital?.data;
  return {
    id: j.id,
    model: j.model,
    mode: "digital",
    calls: j.calls,
    result,
    status:
      j.status === "scheduled"
        ? "running"
        : j.status === "partial"
          ? result
            ? "complete"
            : "failed"
          : j.status,
    stage: !j.calls ? "opening" : result ? "done" : "receiving",
    completed: result ? 3 : Math.max(0, j.calls - 1),
    error: j.results.digital?.error || j.error,
  };
}

const storageKey = "startrace.probe.targets.v1";
const blank: Target = { site: "compatible", url: "", model: "" };
const codexID = /^gpt-[0-9][a-zA-Z0-9_.-]{0,49}$/;
function validURL(raw: string) {
  if (
    raw.length > 512 ||
    !/^https?:\/\/[^/]/i.test(raw) ||
    /[?#\\\s]/.test(raw) ||
    raw.split("/")[2].includes("@")
  )
    return false;
  try {
    const url = new URL(raw);
    return !url.username && !url.password && url.origin !== location.origin;
  } catch {
    return false;
  }
}
function validModel(name: string) {
  return (
    name.trim().length > 0 && name.length <= 120 && !/[\p{Cc}]/u.test(name)
  );
}
function sameSite(a: Target, b: Target) {
  return a.site === b.site && a.url === b.url;
}
function profiles(): Target[] {
  try {
    const list = JSON.parse(localStorage.getItem(storageKey) || "[]");
    if (Array.isArray(list))
      return list.filter(
        (p) =>
          p &&
          typeof p.url === "string" &&
          validURL(p.url) &&
          typeof p.model === "string" &&
          validModel(p.model) &&
          ["openwebui", "compatible", "librechat"].includes(p.site),
      );
  } catch {
    /* Optional on browsers with local storage disabled. */
  }
  return [];
}

const reasons = {
  login: "登录未完成。请在独立浏览器窗口中登录。",
  model: "找不到同名模型，请核对网页上的完整名称。",
  not_blank: "网页已包含对话，请改用空白新对话的地址。",
  controls: "无法识别网页控件，请检查网站类型和新对话地址。",
  timeout: "等待超时，已停止后续发题。",
  invalid: "没有收到完整的数字回答。",
  tools: "请在目标网站关闭搜索和工具。",
  unavailable: "网页检测组件不可用，请检查星鉴安装。",
  origin: "网页跳转到了其他网站，检测已停止。",
  closed: "检测窗口已关闭。",
  browser: "无法启动浏览器，请检查 Edge 安装。",
  bank_unavailable: "未找到可用的 Dubias 参考库。",
  monitor_paused: "后台监测暂停，请检查监控和隐私设置。",
  cli_unavailable: "未找到可用的官方 Codex CLI，请检查安装与登录状态。",
  cli_failed: "请检查型号、登录和订阅额度。",
  invalid_response: "未收到可解析的回答。",
  inconsistent: "多次请求的回执不一致，无法合并判断。",
} as const;

function Progress({
  job,
  web,
  Ranking,
}: {
  job?: Run;
  web: boolean;
  Ranking: ComponentType<{ result: Digital }>;
}) {
  const { t } = useI18n();
  if (job?.status === "complete" && job.result)
    return (
      <div className="web-result" role="status">
        <strong>
          {t("本次检测")} · {job.model}
        </strong>
        <Ranking result={job.result} />
      </div>
    );
  const reading = job?.mode === "models";
  const running = job?.status === "running";
  const stages = {
    opening: web ? t("正在打开网页") : t("正在准备检测"),
    login: t("请在检测窗口登录"),
    selecting: reading ? t("正在读取模型") : t("正在核对模型"),
    sending: t("正在发题"),
    receiving: t("等待模型回答"),
    scoring: t("正在比对指纹"),
    done: t("已完成"),
  };
  const title = !job
    ? t("等待开始")
    : job.status === "cancelled"
      ? t("已停止")
      : job.status === "failed"
        ? t("检测中断")
        : reading && !running
          ? t("模型已读取")
          : stages[job.stage];
  const failure =
    job?.error && Object.hasOwn(reasons, job.error)
      ? t(reasons[job.error as keyof typeof reasons])
      : t("请检查检测目标及连接。");
  return (
    <div className="web-status" role="status" data-running={!!running}>
      <div className="lab-row">
        <span>{reading ? t("模型列表") : t("检测进度")}</span>
        <Glyph name={reading ? "display" : "fingerprint"} size={25} />
      </div>
      <strong>{title}</strong>
      {!reading && (
        <>
          <div className="web-steps" aria-hidden="true">
            {[0, 1, 2].map((n) => (
              <i
                key={n}
                data-state={
                  n < (job?.completed ?? 0)
                    ? "done"
                    : running && n === job?.completed
                      ? "active"
                      : "idle"
                }
              />
            ))}
          </div>
          <div className="lab-row">
            <span>{t("已发题 {n}/3", { n: job?.calls ?? 0 })}</span>
            <span>{t("已收答 {n}/3", { n: job?.completed ?? 0 })}</span>
          </div>
        </>
      )}
      <p>
        {job?.status === "failed"
          ? failure
          : job?.status === "cancelled"
            ? reading
              ? t("未发送测试题。")
              : t("不再发新题。已发送的请求仍可能计入用量。")
            : job?.stage === "login"
              ? t("完成登录后将自动继续。")
              : reading
                ? running
                  ? t("读取模型列表不会发题。")
                  : t("请在模型列表中选择要检测的型号。")
                : !running
                  ? t(
                      "分三次新建对话，每次发一道数字题。收齐回答后在本机比对。",
                    )
                  : t("可以离开此页，返回后继续查看。")}
      </p>
    </div>
  );
}

export function WebProbe({
  api,
  visible,
  Ranking,
}: {
  api: LocalApi;
  visible: boolean;
  Ranking: ComponentType<{ result: Digital }>;
}) {
  const { t } = useI18n();
  const [web, chooseWeb] = useState(false);
  const [site, setSite] = useState<Target>(blank);
  const [saved, setSaved] = useState(profiles);
  const [storageError, showStorageError] = useState(false);
  const [localModel, setLocal] = useState<string>();
  const [custom, edit] = useState(false);
  const [station, updateStation] = useState<Station>();
  const [snapshot, updateWeb] = useState<Snapshot>();
  const [action, setAction] = useState<"stop" | "models" | "digital">();
  const posting = action !== undefined;
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState(false);
  const [refresh, reload] = useState(0);
  const revision = useRef(0);
  const blocked = useRef(false);
  const hydrated = useRef(false);
  const [offline, lost] = useState({ web: false, local: false });

  const localJob = digitalRun(station);
  const webJob = snapshot?.job;
  const localRunning = localJob?.status === "running";
  const webRunning = webJob?.status === "running";
  const target = {
    site: site.site,
    url: site.url.trim(),
    model: site.model.trim(),
  };
  const localModels = Array.from(
    new Set(
      [
        station?.model,
        ...(station?.marked_models ?? []),
        ...(station?.trace_models ?? []),
      ].filter((m): m is string => !!m && codexID.test(m)),
    ),
  );
  const activeModel = web
    ? target.model
    : localRunning
      ? localJob.model
      : (localModel ?? localModels[0] ?? "");
  const job = web
    ? webJob &&
      sameSite(webJob, target) &&
      (webJob.mode === "models" || webJob.model === activeModel)
      ? webJob
      : undefined
    : localJob?.model === activeModel
      ? localJob
      : undefined;
  const running = job?.status === "running";
  const models = web
    ? job?.mode === "models"
      ? (webJob?.models ?? [])
      : []
    : localModels;
  const useInput =
    custom ||
    !models.length ||
    (!!activeModel && !models.includes(activeModel));
  const savedIndex = saved.findIndex(
    (s) => sameSite(s, target) && s.model === target.model,
  );
  const ready = web ? snapshot?.ready : station?.config.ready;
  const reason = web ? snapshot?.reason : station?.config.reason;
  const busy = running || posting;
  const goodURL = !web || validURL(target.url);
  const valid = web ? validModel(target.model) : codexID.test(activeModel);
  const disconnected = web ? offline.web : offline.local;
  const otherTask = !web && station?.config.busy && !running;
  const disabled =
    !ready ||
    busy ||
    otherTask ||
    !goodURL ||
    disconnected ||
    error ||
    refreshing;
  function receive(data: Snapshot, initial: boolean) {
    updateWeb(data);
    const j = data.job;
    if (!j) return;
    if (j.status === "running" || initial) {
      setSite({ site: j.site, url: j.url, model: j.model });
      edit(false);
    }
  }

  useEffect(() => {
    if (!visible || posting) return;
    const id = ++revision.current;
    let timer: number;
    async function read() {
      const [a, b] = await Promise.allSettled([
        api<Station>("probes/station"),
        api<Snapshot>("probes/web"),
      ]);
      if (id !== revision.current) return;
      const local =
        a.status === "fulfilled" &&
        Array.isArray(a.value.jobs) &&
        a.value.config
          ? a.value
          : undefined;
      const remote =
        b.status === "fulfilled" && typeof b.value.ready === "boolean"
          ? b.value
          : undefined;
      const activeLocal = digitalRun(local);
      const localActive = activeLocal?.status === "running";
      const remoteActive = remote?.job?.status === "running";
      if (local) {
        updateStation(local);
        if (localActive) setLocal(activeLocal.model);
      }
      if (remote) receive(remote, !hydrated.current);
      if (!hydrated.current && remoteActive && !localActive) chooseWeb(true);
      hydrated.current = true;
      lost({ local: !local, web: !remote });
      setRefreshing(false);
      timer = window.setTimeout(
        read,
        local?.config.busy || remoteActive || !local || !remote ? 1600 : 12000,
      );
    }
    void read();
    return () => {
      revision.current++;
      clearTimeout(timer);
    };
  }, [api, visible, posting, refresh]);

  function save() {
    const next =
      savedIndex < 0
        ? [target, ...saved]
        : saved.filter((_, i) => i !== savedIndex);
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
      setSaved(next);
      showStorageError(false);
    } catch {
      showStorageError(true);
    }
  }
  async function request(action: "stop" | "models" | "digital") {
    if (
      blocked.current ||
      (action === "stop"
        ? !running
        : disabled || (action === "digital" && !valid))
    )
      return;
    blocked.current = true;
    revision.current++;
    setAction(action);
    setError(false);
    const path =
      (web ? "probes/web/" : "probes/station/") +
      (action === "stop" ? "stop" : "run");
    const body =
      action === "stop"
        ? { job_id: job!.id }
        : {
            confirmed: true,
            request_id: crypto.randomUUID().replaceAll("-", ""),
            ...(web
              ? {
                  ...target,
                  mode: action,
                  model: action === "models" ? "" : activeModel,
                }
              : { model: activeModel, items: ["digital"] }),
          };
    try {
      if (web) {
        const data = await api<Snapshot>(path, "POST", body);
        receive(data, true);
      } else {
        setLocal(activeModel);
        updateStation(await api<Station>(path, "POST", body));
      }
    } catch {
      setError(true);
    } finally {
      blocked.current = false;
      setAction(undefined);
      reload((n) => n + 1);
    }
  }

  function switchTab(next: boolean) {
    chooseWeb(next);
    edit(false);
    setError(false);
  }
  function changeModel(model: string) {
    if (web) setSite({ ...site, model });
    else setLocal(model);
  }
  return (
    <div className="web-probe">
      <div className="web-fields">
        <div className="lab-row">
          <h2>{t("自动检测")}</h2>
          <div role="group" className="web-switch" aria-label={t("检测渠道")}>
            <button
              aria-pressed={!web}
              disabled={posting}
              onClick={() => switchTab(false)}
            >
              {t("本机 Codex")}
              {localRunning && <i />}
            </button>
            <button
              aria-pressed={web}
              disabled={posting}
              onClick={() => switchTab(true)}
            >
              {t("其他网站")}
              {webRunning && <i />}
            </button>
          </div>
        </div>
        {web && (
          <>
            {saved.length > 0 && (
              <label>
                {t("常用网站")}
                <select
                  value={savedIndex}
                  disabled={busy}
                  onChange={(e) => {
                    setSite(saved[Number(e.target.value)] ?? blank);
                    edit(false);
                  }}
                >
                  <option value={-1}>{t("填写新网站")}</option>
                  {saved.map((item, i) => (
                    <option key={i} value={i}>
                      {item.url} · {item.model}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <div className="web-address">
              <label>
                {t("网站类型")}
                <select
                  disabled={busy}
                  value={site.site}
                  onChange={(e) => {
                    setSite({
                      ...site,
                      site: e.target.value as Target["site"],
                    });
                    edit(false);
                  }}
                >
                  <option value="compatible">{t("兼容网页")}</option>
                  <option value="openwebui">Open WebUI</option>
                  <option value="librechat">LibreChat</option>
                </select>
              </label>
              <label>
                {t("新对话地址")}
                <input
                  type="url"
                  aria-invalid={!!target.url && !goodURL}
                  placeholder="https://chat.example.com/"
                  disabled={busy}
                  maxLength={512}
                  autoComplete="off"
                  spellCheck={false}
                  value={site.url}
                  onChange={(e) => {
                    setSite({ ...site, url: e.target.value });
                    edit(false);
                  }}
                />
              </label>
            </div>
            {target.url && !goodURL && (
              <p role="alert" className="probe-warning">
                {t(
                  "填写聊天网站的 HTTP 或 HTTPS 地址，去掉账号、查询参数和锚点。",
                )}
              </p>
            )}
          </>
        )}
        <div className="web-model">
          <div className="lab-row">
            <label htmlFor="web-model-id">{t("模型名称")}</label>
            {models.length > 0 && (
              <button
                className="probe-text"
                disabled={busy}
                onClick={() => {
                  edit(!useInput);
                  if (useInput && !models.includes(activeModel))
                    changeModel("");
                }}
              >
                {useInput ? t("返回列表") : t("手动输入")}
              </button>
            )}
          </div>
          <div className="web-picker">
            {useInput ? (
              <input
                id="web-model-id"
                autoComplete="off"
                spellCheck={false}
                maxLength={web ? 120 : 54}
                disabled={busy}
                placeholder={web ? t("输入网页显示的完整型号") : "gpt-…"}
                value={web ? site.model : activeModel}
                onChange={(e) => changeModel(e.target.value)}
              />
            ) : (
              <select
                id="web-model-id"
                disabled={busy}
                value={activeModel}
                onChange={(e) => changeModel(e.target.value)}
              >
                <option disabled value="">
                  {t("选择模型")}
                </option>
                {models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            )}
            {web && (
              <button
                disabled={disabled}
                aria-busy={action === "models"}
                onClick={() => request("models")}
              >
                {action === "models" ? t("正在读取…") : t("读取模型")}
              </button>
            )}
          </div>
          {!web && !valid && activeModel && (
            <p role="alert" className="probe-warning">
              {t("请输入可用的 gpt- 型号。")}
            </p>
          )}
        </div>
        {web && (
          <div className="lab-row web-save">
            <small>{t("首次使用时，按提示在独立浏览器窗口登录。")}</small>
            <button
              className="probe-text"
              disabled={busy || !valid || !goodURL}
              onClick={save}
            >
              {savedIndex < 0 ? t("存为常用") : t("移出常用")}
            </button>
          </div>
        )}
        {web && storageError && (
          <p role="alert" className="probe-warning">
            {t("无法更新常用网站，请检查本机存储权限。")}
          </p>
        )}
        <div className="web-action">
          {running ? (
            <button
              disabled={posting}
              aria-busy={action === "stop"}
              onClick={() => request("stop")}
            >
              {action === "stop" ? t("正在停止…") : t("停止检测")}
            </button>
          ) : (
            <button
              className="primary"
              disabled={disabled || !valid}
              aria-busy={action === "digital"}
              onClick={() => request("digital")}
            >
              {action === "digital" ? t("提交中…") : t("开始检测")}
              <Glyph name="arrow" size={17} />
            </button>
          )}
          <p>
            {web
              ? t("仅限自建或获授权的网页。发送 3 道题，可能消耗该网站的额度。")
              : t("使用 Codex 订阅发送 3 道测试题，不发送聊天记录。")}
          </p>
        </div>
        {(disconnected ||
          refreshing ||
          error ||
          (!running && (otherTask || ready === false))) && (
          <div className="lab-retry" role="alert">
            {refreshing ? (
              t("正在刷新…")
            ) : disconnected || error ? (
              <>
                {t("状态未确认，请刷新查看，避免重复发题。")}
                <button
                  disabled={posting}
                  onClick={() => {
                    setRefreshing(true);
                    setError(false);
                    reload((n) => n + 1);
                  }}
                >
                  {t("刷新")}
                </button>
              </>
            ) : otherTask ? (
              t("已有任务运行中，请稍候。")
            ) : reason && Object.hasOwn(reasons, reason) ? (
              t(reasons[reason as keyof typeof reasons])
            ) : (
              t("暂时无法发起请求。")
            )}
          </div>
        )}
      </div>
      <Progress job={job} web={web} Ranking={Ranking} />
    </div>
  );
}
