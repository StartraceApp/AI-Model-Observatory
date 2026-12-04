import {
  cleanSignal,
  isNotice,
  label,
  notices,
  object,
  redact,
  textLimit,
} from "./protocol.ts";
import type { Observation } from "./protocol.ts";

const storage = chrome.storage.local;
const ready = storage.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
const pending = new Set<AbortController>();
let lastSequence = 0;

async function api(path: "/api/pair" | "/api/events", body: unknown, token?: string) {
  const controller = new AbortController();
  pending.add(controller);
  const timeout = setTimeout(() => controller.abort(), 15_000);
  try {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) headers.Authorization = "Bearer " + token;
    const response = await fetch(AMO_API + path, {
      method: "POST",
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
      headers,
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!response.ok) throw Error("HTTP " + response.status);
    return await response.json();
  } finally {
    clearTimeout(timeout);
    pending.delete(controller);
  }
}

async function settings() {
  await ready;
  const value = await storage.get(["token", "enabled", "questions", "last", "halted"]);
  return {
    token: value.token as string | undefined,
    enabled: !!value.enabled && !!value.token,
    questions: value.questions === true,
    last: value.last,
    halted: value.halted,
  };
}

async function notifyTabs(enabled: boolean) {
  const tabs = await chrome.tabs.query({ url: AMO_SITE + "/*" });
  await Promise.allSettled(
    tabs
      .filter((tab) => tab.id !== undefined)
      .map((tab) =>
        chrome.tabs.sendMessage(tab.id!, { type: "active", enabled }, { frameId: 0 }),
      ),
  );
}

async function control(message: Record<string, unknown>) {
  const state = await settings();
  if (message.type === "status") {
    const { notice } = await chrome.storage.session.get("notice");
    return {
      paired: !!state.token,
      enabled: state.enabled,
      questions: state.enabled && state.questions,
      last: state.last,
      notice,
      halted: state.halted,
    };
  }
  if (message.type === "pair" && typeof message.code === "string") {
    const answer = await api("/api/pair", { code: message.code.trim() });
    if (!answer || typeof answer.token !== "string" || !answer.token) throw Error();
    await storage.set({
      token: answer.token,
      enabled: false,
      questions: false,
      last: null,
      halted: null,
    });
    await notifyTabs(false);
    return { ok: true };
  }
  if (
    message.type === "enable" &&
    message.authorized === true &&
    state.token &&
    !state.enabled
  ) {
    await chrome.storage.session.remove("notice");
    await storage.set({ enabled: true, questions: message.questions === true, halted: null });
    await notifyTabs(true);
    return { ok: true };
  }
  if (message.type === "disable" || message.type === "unpair") {
    await storage.set({ enabled: false, questions: false, last: null, halted: null });
    await chrome.storage.session.remove("notice");
    for (const request of pending) request.abort();
    if (message.type === "unpair") await storage.remove("token");
    await notifyTabs(false);
    return { ok: true };
  }
  throw Error();
}

function summary(data: unknown, messageId: string) {
  if (!object(data) || !object(data.record)) throw Error();
  const record = data.record;
  const inference = object(record.inference) ? record.inference : {};
  const probabilities: Record<string, number> = {};
  if (object(inference.probabilities)) {
    for (const [name, value] of Object.entries(inference.probabilities).slice(0, 64)) {
      if (label(name) && typeof value === "number" && value >= 0 && value <= 1)
        probabilities[name] = value;
    }
  }
  return {
    evidence: cleanSignal({ ...record, message_id: messageId }),
    reported: label(record.reported_model),
    status: label(record.status),
    comparison: label(record.comparison),
    conflicts: Array.isArray(record.conflicts)
      ? record.conflicts.map(label).filter(Boolean)
      : [],
    inference: label(inference.status),
    candidate: inference.status === "known" ? label(inference.label) : undefined,
    reason: label(inference.reason),
    calibration: label(inference.calibration_scope),
    scheme: label(inference.primary ?? inference.scheme),
    probabilities,
  };
}

async function handle(message: unknown, sender: chrome.runtime.MessageSender) {
  if (sender.id !== chrome.runtime.id || !object(message)) return;
  if (sender.url === chrome.runtime.getURL("popup.html")) return control(message);
  if (!sender.tab?.id || sender.frameId !== 0 || sender.origin !== AMO_SITE) return;
  const state = await settings();
  if (!state.enabled || !state.token) return { enabled: false };
  if (message.type === "notice" && isNotice(message.issue)) {
    await chrome.storage.session.set({
      notice: { time: Date.now(), message: notices[message.issue] },
    });
    return { ok: true };
  }
  if (message.type === "start") {
    try {
      await chrome.scripting.executeScript({
        target: { tabId: sender.tab.id, frameIds: [0] },
        world: "MAIN",
        files: ["observer.js"],
        injectImmediately: true,
      });
      return { enabled: true, stream: true, questions: state.questions };
    } catch {
      return { enabled: true, stream: false, questions: state.questions };
    }
  }
  if (message.type !== "observe") return;
  const signal = cleanSignal(message.value);
  if (!signal?.conversation_id) return;
  const observed = Date.now();
  lastSequence = Math.max(lastSequence + 1, observed * 1000);
  const event: Omit<Observation, "tools"> & Partial<Pick<Observation, "tools">> = {
    ...signal,
    conversation_id: signal.conversation_id,
    event_id:
      typeof message.id === "string" && /^[a-f0-9-]{36}$/.test(message.id)
        ? message.id
        : crypto.randomUUID(),
    client: "chatgpt",
    source: AMO_SOURCE,
    sequence: lastSequence,
    observed_at: new Date(observed).toISOString(),
  };
  if (!signal.tools.length) delete event.tools;
  if (typeof message.text === "string" && message.text.length <= textLimit)
    event.text = redact(message.text);
  if (
    state.questions &&
    typeof message.prompt === "string" &&
    message.prompt.length <= textLimit
  )
    event.prompt = redact(message.prompt);
  let result;
  try {
    result = summary(await api("/api/events", event, state.token), event.message_id);
  } catch (error) {
    const status = error instanceof Error ? error.message : "";
    if (status !== "HTTP 401" && status !== "HTTP 409") throw error;
    const current = await settings();
    if (current.enabled && current.token === state.token) {
      const expired = status === "HTTP 401";
      const halted = expired
        ? "配对已失效，监控已停止。请重新配对。"
        : "本机服务暂停接收，监控已停止。请先在仪表板恢复采集，再开启扩展。";
      await storage.set({
        enabled: false,
        questions: false,
        last: null,
        halted,
        ...(expired ? { token: null } : {}),
      });
      for (const request of pending) request.abort();
      await notifyTabs(false);
    }
    return { enabled: false };
  }
  if (!(await settings()).enabled) return { enabled: false };
  const last = {
    reported: result.reported ?? null,
    status: result.status ?? null,
    time: event.observed_at,
    fields: [...Object.keys(event.metadata), ...Object.keys(event.timing)],
  };
  await storage.set({ last });
  return { ok: true, result };
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  void handle(message, sender).then(reply, (error) => {
    const reason =
      error instanceof Error && /^HTTP \d{3}$/.test(error.message)
        ? error.message
        : "本地服务不可用";
    reply({ ok: false, error: reason });
  });
  return true;
});
