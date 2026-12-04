import { cleanSignal, label, object, redact, textLimit } from "./protocol.ts";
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
  const value = await storage.get(["token", "enabled", "last"]);
  return {
    token: value.token as string | undefined,
    enabled: !!value.enabled && !!value.token,
    last: value.last,
  };
}

async function notifyTabs(enabled: boolean) {
  const tabs = await chrome.tabs.query({ url: AMO_SITE + "/*" });
  await Promise.allSettled(
    tabs
      .filter((tab) => tab.id !== undefined)
      .map((tab) => chrome.tabs.sendMessage(tab.id!, { type: "active", enabled }, { frameId: 0 })),
  );
}

async function control(message: Record<string, unknown>) {
  const state = await settings();
  if (message.type === "status")
    return { paired: !!state.token, enabled: state.enabled, last: state.last };
  if (message.type === "pair" && typeof message.code === "string") {
    const answer = await api("/api/pair", { code: message.code.trim() });
    if (!answer || typeof answer.token !== "string" || !answer.token) throw Error();
    await storage.set({ token: answer.token, enabled: false, last: null });
    await notifyTabs(false);
    return { ok: true };
  }
  if (message.type === "enable" && message.authorized === true && state.token) {
    await storage.set({ enabled: true });
    await notifyTabs(true);
    return { ok: true };
  }
  if (message.type === "disable" || message.type === "unpair") {
    await storage.set({ enabled: false, last: null });
    for (const request of pending) request.abort();
    if (message.type === "unpair") await storage.remove("token");
    await notifyTabs(false);
    return { ok: true };
  }
  throw Error();
}

function summary(data: unknown) {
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
    reported: label(record.reported_model),
    status: label(record.status),
    comparison: label(record.comparison),
    conflicts: Array.isArray(record.conflicts) ? record.conflicts.map(label).filter(Boolean) : [],
    inference: label(inference.status),
    candidate: label(inference.label),
    probabilities,
  };
}

async function handle(message: unknown, sender: chrome.runtime.MessageSender) {
  if (sender.id !== chrome.runtime.id || !object(message)) return;
  if (sender.url === chrome.runtime.getURL("popup.html")) return control(message);
  if (!sender.tab?.id || sender.frameId !== 0 || sender.origin !== AMO_SITE) return;
  const state = await settings();
  if (!state.enabled || !state.token) return { enabled: false };
  if (message.type === "start") {
    try {
      await chrome.scripting.executeScript({
        target: { tabId: sender.tab.id, frameIds: [0] },
        world: "MAIN",
        files: ["observer.js"],
        injectImmediately: true,
      });
      return { enabled: true, stream: true };
    } catch {
      return { enabled: true, stream: false };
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
  const result = summary(await api("/api/events", event, state.token));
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
