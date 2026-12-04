import {
  bridge,
  cleanSignal,
  conversationFrom,
  identifier,
  label,
  redact,
  stopSignal,
  textLimit,
} from "./protocol.ts";
import type { Signal } from "./protocol.ts";

type Result = {
  reported?: string;
  status?: string;
  inference?: string;
  candidate?: string;
  probabilities?: Record<string, number>;
  comparison?: string;
  conflicts?: string[];
};
type Row = {
  host: HTMLElement;
  title: HTMLElement;
  body: HTMLElement;
  signature?: string;
  busy?: boolean;
  failures: number;
  nextTry: number;
  dirty: boolean;
  pendingId?: string;
  pendingSignature?: string;
};
const selector = '[data-message-author-role="assistant"][data-message-id]';
const network = new Map<string, Signal>();
const historical = new Set<string>();
const rows = new Map<HTMLElement, Row>();
let active = false;
let generation = 0;
let scheduled = 0;
let retry = 0;
let networkAvailable = false;
let inFlight = 0;
const observer = new MutationObserver((changes) => {
  for (const change of changes) {
    const target = change.target instanceof Element ? change.target : change.target.parentElement;
    const container = target?.closest('article,[data-testid^="conversation-turn"]');
    const node =
      target?.closest<HTMLElement>(selector) ?? container?.querySelector<HTMLElement>(selector);
    const row = node && rows.get(node);
    if (row) row.dirty = true;
  }
  schedule();
});
const labels: Record<string, string> = {
  insufficient: "证据不足",
  insufficient_evidence: "证据不足",
  unknown: "未知",
  untrained: "未训练",
  unverified: "未验证",
  normal: "正常",
  anomaly: "异常",
  partial: "生成中",
  final: "完成",
  cancelled: "已中断",
  error: "出错",
};
function describe(key?: string) {
  return key ? (labels[key] ?? key) : "证据不足";
}

function makeRow(node: HTMLElement): Row {
  const host = document.createElement("amo-reply");
  const shadow = host.attachShadow({ mode: "closed" });
  const style = document.createElement("style");
  style.textContent =
    ":host{display:block;margin:8px 0;font:12px/1.5 system-ui;color:inherit}details{max-width:100%;overflow-wrap:anywhere}summary{cursor:pointer;width:fit-content;padding:3px 9px;border:1px solid #8495a477;border-radius:7px;background:#729eb012}div{padding:8px 12px;white-space:pre-wrap;font-variant-numeric:tabular-nums}";
  const details = document.createElement("details");
  const title = document.createElement("summary");
  title.textContent = "AMO · 等待可见回复";
  const body = document.createElement("div");
  details.append(title, body);
  shadow.append(style, details);
  node.after(host);
  const row = { host, title, body, failures: 0, nextTry: 0, dirty: true };
  rows.set(node, row);
  return row;
}

// Reconstruct common formatting cues for feature extraction. Never inspect link targets,
// hidden descendants, tool internals, account UI, or raw HTML.
function rendered(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? "";
  if (
    !(node instanceof HTMLElement) ||
    node.matches(
      'button,script,style,template,textarea,input,select,nav,svg,amo-reply,[hidden],[aria-hidden="true"],[data-testid*="thought"],[data-testid*="reasoning"],[data-testid*="tool-call"]',
    )
  )
    return "";
  const style = getComputedStyle(node);
  if (style.display === "none" || style.visibility !== "visible" || style.opacity === "0")
    return "";
  if (node.tagName === "BR") return "\n";
  if (node.tagName === "DETAILS" && !node.hasAttribute("open")) return "";
  const body = Array.from(node.childNodes, rendered).join("");
  if (/^H[1-6]$/.test(node.tagName)) return "#".repeat(Number(node.tagName[1])) + " " + body + "\n";
  switch (node.tagName) {
    case "PRE":
      return "\n\x60\x60\x60\n" + body + "\n\x60\x60\x60\n";
    case "CODE":
      return node.closest("pre") ? body : "\x60" + body + "\x60";
    case "LI":
      return "- " + body + "\n";
    case "P":
      return body + "\n\n";
    case "TR":
    case "DIV":
      return body + "\n";
    case "TD":
    case "TH":
      return body + " | ";
    default:
      return body;
  }
}

function draw(row: Row, signal: Signal, length: number, result: Result) {
  const m = signal.metadata;
  const reported = result.reported ?? m.resolved_model_slug ?? m.model_slug;
  const identity = reported
    ? "报告 " + reported
    : m.dom_model_slug
      ? "页面 " + m.dom_model_slug
      : "报告未观测";
  const behavior = result.candidate ?? describe(result.inference);
  const phase = signal.phase === "final" ? "" : describe(signal.phase) + " · ";
  row.title.textContent =
    "AMO · " + phase + identity + " · 行为 " + behavior + " · " + describe(result.status);
  const details = [
    "阶段  " + describe(signal.phase),
    "样本  " + length + " 字符（可见内容重建）",
    "采集  " +
      (historical.has(signal.message_id)
        ? "页面与历史响应"
        : network.has(signal.message_id)
          ? "页面与事件流"
          : networkAvailable
            ? "仅页面，尚无匹配的流事件"
            : "仅页面，流观察不可用"),
    ...Object.entries(m)
      .filter(([, v]) => !!v)
      .map(([k, v]) => k + "  " + v),
    "行为判断  " + describe(result.inference),
    ...Object.entries(result.probabilities ?? {}).map(
      ([k, v]) => k + "  " + (v * 100).toFixed(1) + "%",
    ),
  ];
  if (result.comparison === "different_identifiers")
    details.push("选择与报告的标识不同，可能包含别名或自动选择");
  if (result.conflicts?.includes("report_fields_differ")) details.push("多个报告字段的值不同");
  if (
    m.dom_model_slug &&
    (m.resolved_model_slug || m.model_slug) &&
    m.dom_model_slug !== (m.resolved_model_slug ?? m.model_slug)
  ) {
    details.push("页面与流中的报告值不一致");
  }
  if (signal.timing.ttft_ms !== undefined)
    details.push("首个有效内容  " + signal.timing.ttft_ms + " ms");
  if (signal.timing.total_ms !== undefined)
    details.push("流总耗时  " + signal.timing.total_ms + " ms");
  const duration = (signal.timing.total_ms ?? 0) - (signal.timing.ttft_ms ?? Infinity);
  if (duration > 0 && length <= textLimit)
    details.push("估算速度  " + ((1000 * length) / duration).toFixed(1) + " 重建字符/秒");
  if (signal.timing.reasoning_ms !== undefined)
    details.push("报告的推理耗时  " + signal.timing.reasoning_ms + " ms");
  if (signal.tools.length)
    details.push("工具  " + signal.tools.map((t) => t.name + " (" + t.status + ")").join(" → "));
  if (length > textLimit) details.push("超过观察长度，仅上报元数据");
  row.body.textContent = details.join("\n");
}

function fallbackPhase(node: HTMLElement): Signal["phase"] {
  const turn = node.closest('article,[data-testid^="conversation-turn"]');
  if (
    node.dataset.isStreaming === "false" ||
    turn?.querySelector('[data-testid="copy-turn-action-button"]')
  )
    return "final";
  return "partial";
}

async function update(node: HTMLElement, row: Row, id: string) {
  if (inFlight >= 4 || row.busy || !row.dirty || Date.now() < row.nextTry) return;
  const net = network.get(id);
  const route = conversationFrom(location.pathname);
  if (route && net?.conversation_id && route !== net.conversation_id) return;
  const conversation = net?.conversation_id ?? route;
  if (!conversation) {
    row.title.textContent = "AMO · 缺少会话标识";
    return;
  }
  const metadata = { ...net?.metadata };
  const dom = label(node.dataset.messageModelSlug);
  if (dom) metadata.dom_model_slug = dom;
  const version = label(document.documentElement.dataset.build);
  if (version) metadata.client_version = version;
  const signal: Signal = {
    message_id: id,
    conversation_id: conversation,
    phase:
      !net || (historical.has(id) && net.phase === "partial") ? fallbackPhase(node) : net.phase,
    metadata,
    timing: net?.timing ?? {},
    tools: net?.tools ?? [],
  };
  const markdown = node.querySelectorAll<HTMLElement>(".markdown");
  const roots = [...markdown].filter(
    (n) =>
      !n.parentElement?.closest(
        '.markdown,[hidden],[aria-hidden="true"],[data-testid*="thought"],[data-testid*="reasoning"],[data-testid*="tool-call"]',
      ),
  );
  if (markdown.length && !roots.length) return;
  const visible = (roots.length ? roots : [node])
    .filter((n) => n.getClientRects().length)
    .map(rendered)
    .join("\n")
    .trim();
  const text = visible.length <= textLimit ? redact(visible) : undefined;
  row.busy = true;
  inFlight++;
  row.dirty = false;
  const current = generation;
  try {
    const hash = await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(JSON.stringify([signal, text])),
    );
    const signature = Array.from(new Uint8Array(hash)).join(".");
    if (generation !== current || !active || signature === row.signature) return;
    if (signature !== row.pendingSignature) {
      row.pendingId = crypto.randomUUID();
      row.pendingSignature = signature;
    }
    const answer = await chrome.runtime.sendMessage({
      type: "observe",
      id: row.pendingId,
      value: signal,
      text,
    });
    if (generation !== current || !active) return;
    if (answer?.enabled === false) {
      disable();
      return;
    }
    if (!answer?.ok) throw Error(answer?.error ?? "");
    row.signature = signature;
    row.pendingId = row.pendingSignature = undefined;
    row.failures = 0;
    draw(row, signal, [...visible].length, answer.result);
  } catch (error) {
    if (active && generation === current) {
      row.dirty = true;
      row.title.textContent =
        "AMO · 上报失败，等待重试" +
        (error instanceof Error && /^HTTP \d{3}$/.test(error.message) ? " · " + error.message : "");
      row.nextTry = Date.now() + Math.min(60_000, 1000 * 2 ** row.failures++);
      if (!retry) retry = window.setTimeout(retryFailed, 1000);
    }
  } finally {
    inFlight--;
    row.busy = false;
    schedule();
  }
}
function retryFailed() {
  retry = 0;
  if (!active) return;
  schedule();
  if ([...rows.values()].some((row) => row.failures > 0))
    retry = window.setTimeout(retryFailed, 1000);
}
function scan() {
  scheduled = 0;
  if (!active) return;
  for (const [node, row] of rows) {
    if (!node.isConnected || !row.host.isConnected || !node.matches(selector)) {
      row.host.remove();
      rows.delete(node);
    }
  }
  for (const node of document.querySelectorAll<HTMLElement>(selector)) {
    const id = identifier(node.dataset.messageId);
    if (!id || !node.getClientRects().length || node.closest('[hidden],[aria-hidden="true"]'))
      continue;
    void update(node, rows.get(node) ?? makeRow(node), id);
  }
}
function schedule() {
  if (active && !scheduled) scheduled = window.setTimeout(scan, 350);
}
function receive(event: MessageEvent) {
  if (
    !active ||
    event.source !== window ||
    event.origin !== AMO_SITE ||
    event.data?.type !== bridge
  )
    return;
  const signal = cleanSignal(event.data.value);
  if (!signal) return;
  if (network.size >= 512 && !network.has(signal.message_id)) {
    const first = network.keys().next().value!;
    network.delete(first);
    historical.delete(first);
  }
  if (event.data.history === true) {
    if (network.has(signal.message_id) && !historical.has(signal.message_id)) return;
    historical.add(signal.message_id);
  } else historical.delete(signal.message_id);
  network.set(signal.message_id, signal);
  for (const [node, row] of rows)
    if (node.dataset.messageId === signal.message_id) row.dirty = true;
  schedule();
}
function disable() {
  generation++;
  active = false;
  window.postMessage({ type: stopSignal }, AMO_SITE);
  window.removeEventListener("message", receive);
  observer.disconnect();
  clearTimeout(scheduled);
  clearTimeout(retry);
  scheduled = retry = 0;
  for (const row of rows.values()) row.host.remove();
  rows.clear();
  network.clear();
  historical.clear();
}
async function start() {
  if (location.origin !== AMO_SITE || active) return;
  const current = ++generation;
  window.addEventListener("message", receive);
  try {
    const state = await chrome.runtime.sendMessage({ type: "start" });
    if (current !== generation) {
      if (!active) window.postMessage({ type: stopSignal }, AMO_SITE);
      return;
    }
    if (!state?.enabled) {
      disable();
      return;
    }
    active = true;
    networkAvailable = !!state.stream;
    observer.observe(document, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
      attributeFilter: [
        "data-message-model-slug",
        "data-message-id",
        "data-is-streaming",
        "hidden",
        "aria-hidden",
      ],
    });
    schedule();
  } catch {
    disable();
  }
}
chrome.runtime.onMessage.addListener((message) => {
  if (message?.type !== "active") return;
  if (message.enabled) void start();
  else disable();
});
window.addEventListener("pageshow", (e) => {
  if (e.persisted) {
    disable();
    void start();
  }
});
void start();
