import {
  bridge,
  cleanSignal,
  conversationFrom,
  identifier,
  isNotice,
  label,
  redact,
  stopSignal,
  textLimit,
} from "./protocol.ts";
import type { Signal } from "./protocol.ts";

type Result = {
  evidence?: Signal;
  reported?: string;
  status?: string;
  inference?: string;
  candidate?: string;
  reason?: string;
  calibration?: string;
  scheme?: string;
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
  previousTurn?: Element | null;
};
const selector = '[data-message-author-role="assistant"][data-message-id]';
const turnSelector = 'article,[data-testid^="conversation-turn"]';
const excluded =
  'button,script,style,template,textarea,input,select,nav,svg,amo-reply,[hidden],[inert],[aria-hidden="true"],[contenteditable],[role="textbox"],[data-testid*="thought"],[data-testid*="reasoning"],[data-testid*="tool-call"]';
const network = new Map<string, Signal>();
const origin = new Map<string, "history" | "fallback">();
const rows = new Map<HTMLElement, Row>();
let active = false;
let questions = false;
let generation = 0;
let scheduled = 0;
let retry = 0;
let networkAvailable = false;
let inFlight = 0;
const observer = new MutationObserver((changes) => {
  for (const change of changes) {
    const target =
      change.target instanceof Element ? change.target : change.target.parentElement;
    const container = target?.closest(turnSelector);
    const node =
      target?.closest<HTMLElement>(selector) ?? container?.querySelector<HTMLElement>(selector);
    const row = node && rows.get(node);
    if (row) row.dirty = true;
    if (questions && container) {
      const next = container.nextElementSibling?.querySelector<HTMLElement>(selector);
      const adjacent = next && rows.get(next);
      if (adjacent) adjacent.dirty = true;
    }
  }
  schedule();
});
const labels: Record<string, string> = {
  insufficient: "证据不足",
  insufficient_evidence: "证据不足",
  unknown: "未知",
  untrained: "未训练",
  unverified: "未验证",
  known: "符合已登记画像",
  matching_prefix: "按相同前缀长度校准",
  full_response_transfer: "沿用完整回复校准，前缀结果暂定",
  full_response: "按完整回复校准",
  short_response: "回复过短",
  unsupported_language_or_task: "语言或任务超出验证范围",
  too_few_calibration_groups: "校准样本组不足",
  ambiguous_candidates: "多个候选无法区分",
  outside_registered_profiles: "偏离已登记画像",
  unique_supported_candidate: "单一候选通过判定",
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
    !visibleElement(node) ||
    node.matches('[data-message-author-role="user"]')
  )
    return "";
  if (node.tagName === "BR") return "\n";
  const body = Array.from(node.childNodes, rendered).join("");
  if (/^H[1-6]$/.test(node.tagName))
    return "#".repeat(Number(node.tagName[1])) + " " + body + "\n";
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

function visibleElement(element: Element): boolean {
  if (
    !(element instanceof HTMLElement) ||
    element.matches(excluded) ||
    element.isContentEditable
  )
    return false;
  const style = getComputedStyle(element);
  return (
    style.display !== "none" &&
    style.visibility === "visible" &&
    style.opacity !== "0" &&
    style.contentVisibility !== "hidden" &&
    style.clipPath === "none" &&
    style.clip === "auto" &&
    !(element.tagName === "DETAILS" && !element.hasAttribute("open")) &&
    !(style.overflow === "hidden" && (element.clientHeight <= 1 || element.clientWidth <= 1))
  );
}

function visibleBranch(element: Element): boolean {
  for (let parent: Element | null = element; parent; parent = parent.parentElement)
    if (!visibleElement(parent)) return false;
  return element.getClientRects().length > 0;
}

function visibleQuestion(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) {
    const range = document.createRange();
    range.selectNodeContents(node);
    if (
      ![...range.getClientRects()].some(
        (rect) => rect.height > 0 && rect.width > 0 && rect.right > 0,
      )
    )
      return "";
    const parent = node.parentElement!;
    const style = getComputedStyle(parent);
    if (
      style.fontSize === "0px" ||
      style.color === "rgba(0, 0, 0, 0)" ||
      style.webkitTextFillColor === "rgba(0, 0, 0, 0)"
    )
      return "";
    return node.textContent ?? "";
  }
  if (!(node instanceof HTMLElement) || !visibleElement(node)) return "";
  const text = Array.from(node.childNodes, visibleQuestion).join("");
  return /^(BR|P|LI|DIV|PRE)$/.test(node.tagName) ? text + "\n" : text;
}

function adjacentQuestion(answer: HTMLElement): string | undefined {
  const turn = answer.closest(turnSelector);
  const previous = turn?.previousElementSibling;
  if (!turn || !previous?.matches(turnSelector)) return;
  const roles = "[data-message-author-role]";
  const responses = turn.querySelectorAll(roles);
  const messages = previous.querySelectorAll<HTMLElement>(roles);
  if (responses.length !== 1 || responses[0] !== answer || messages.length !== 1) return;
  const question = messages[0];
  if (
    question.dataset.messageAuthorRole !== "user" ||
    !identifier(question.dataset.messageId) ||
    question.dataset.messageId === answer.dataset.messageId
  )
    return;
  if (
    document.querySelectorAll('[data-message-id="' + question.dataset.messageId + '"]')
      .length !== 1
  )
    return;
  const index = (element: Element) =>
    element.getAttribute("data-testid")?.match(/^conversation-turn-(\d+)$/)?.[1];
  const earlier = index(previous),
    current = index(turn);
  if ((earlier || current) && (!earlier || !current || Number(earlier) + 1 !== Number(current)))
    return;
  if (!visibleBranch(question)) return;
  const text = visibleQuestion(question).trim();
  return text && text.length <= textLimit ? redact(text) : undefined;
}

function draw(row: Row, observed: Signal, length: number, result: Result) {
  const signal = result.evidence ?? observed;
  const recovered =
    observed.metadata.historical_dom && signal.metadata.historical_dom === false;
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
    "页面  " + length + " 字符（可见内容重建）",
    ...(recovered ? ["已关联先前的实时观察，阶段、推断和计时沿用存档"] : []),
    "采集  " +
      (origin.get(signal.message_id) === "history"
        ? "页面与历史响应"
        : network.has(signal.message_id)
          ? "页面与事件流"
          : networkAvailable
            ? "仅页面，尚无匹配的流事件"
            : "仅页面，流观察不可用"),
    ...Object.entries(m)
      .filter(([k, v]) => k !== "historical_dom" && !!v)
      .map(([k, v]) => k + "  " + v),
    "行为判断  " + describe(result.inference),
    ...(result.reason ? ["依据  " + describe(result.reason)] : []),
    ...(result.scheme ? ["方案  " + result.scheme] : []),
    ...(result.calibration ? ["校准  " + describe(result.calibration)] : []),
    ...(Object.keys(result.probabilities ?? {}).length ? ["已登记类别内的条件概率"] : []),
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
  const t = signal.timing;
  if (t.headers_ms !== undefined)
    details.push("响应头可用  " + t.headers_ms + " ms（网络、排队及服务处理等共同影响）");
  if (t.network_ms !== undefined)
    details.push("浏览器估计往返时间  " + t.network_ms + " ms（近期网络粗估）");
  if (t.page_hidden !== undefined)
    details.push("观察期间页面曾隐藏  " + (t.page_hidden ? "是" : "否"));
  if (t.long_task_ms !== undefined)
    details.push("可观测主线程长任务累计  " + t.long_task_ms + " ms（可能延迟事件处理）");
  if (signal.timing.total_ms !== undefined)
    details.push("流总耗时  " + signal.timing.total_ms + " ms");
  const duration = (signal.timing.total_ms ?? 0) - (signal.timing.ttft_ms ?? Infinity);
  if (!recovered && duration > 0 && length <= textLimit)
    details.push("估算速度  " + ((1000 * length) / duration).toFixed(1) + " 重建字符/秒");
  if (signal.timing.reasoning_ms !== undefined)
    details.push("报告的推理耗时  " + signal.timing.reasoning_ms + " ms");
  if (signal.tools.length)
    details.push(
      "工具  " + signal.tools.map((t) => t.name + " (" + t.status + ")").join(" → "),
    );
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
  metadata.historical_dom = !net || origin.get(id) === "history";
  // Attribute the join here, where the matching DOM node is actually present.
  metadata.web_capture = !net
    ? "dom"
    : origin.get(id) === "history"
      ? "history_json"
      : origin.get(id) === "fallback"
        ? "sse_fallback"
        : "sse";
  delete metadata.sse_reported;
  if (!metadata.historical_dom)
    metadata.sse_reported = !!(metadata.model_slug || metadata.resolved_model_slug);
  const dom = label(node.dataset.messageModelSlug);
  if (dom) metadata.dom_model_slug = dom;
  const version = label(document.documentElement.dataset.build);
  if (version) metadata.client_version = version;
  const signal: Signal = {
    message_id: id,
    conversation_id: conversation,
    phase:
      !net || (origin.has(id) && net.phase === "partial") ? fallbackPhase(node) : net.phase,
    metadata,
    timing: net?.timing ?? {},
    tools: net?.tools ?? [],
  };
  const markdown = node.querySelectorAll<HTMLElement>(".markdown");
  const roots = [...markdown].filter(
    (n) =>
      !n.parentElement?.closest(".markdown") && !n.closest('[data-message-author-role="user"]'),
  );
  if (markdown.length && !roots.length) return;
  const visibleRoots = (roots.length ? roots : [node]).filter(visibleBranch);
  if (!visibleRoots.length) return;
  const visible = visibleRoots.map(rendered).join("\n").trim();
  // An explicit empty snapshot clears any earlier partial features on the service.
  const text = visible.length <= textLimit ? redact(visible) : "";
  const prompt = questions ? adjacentQuestion(node) : undefined;
  row.busy = true;
  inFlight++;
  row.dirty = false;
  const current = generation;
  try {
    const hash = await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(JSON.stringify([signal, text, prompt])),
    );
    const signature = Array.from(new Uint8Array(hash)).join(".");
    if (generation !== current || !active || !node.isConnected || signature === row.signature)
      return;
    if (questions && row.dirty) return;
    if (signature !== row.pendingSignature) {
      row.pendingId = crypto.randomUUID();
      row.pendingSignature = signature;
    }
    const answer = await chrome.runtime.sendMessage({
      type: "observe",
      id: row.pendingId,
      value: signal,
      text,
      prompt,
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
        (error instanceof Error && /^HTTP \d{3}$/.test(error.message)
          ? " · " + error.message
          : "");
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
    if (
      !id ||
      !node.getClientRects().length ||
      node.closest(
        '[hidden],[aria-hidden="true"],[data-message-author-role="user"],[contenteditable],[role="textbox"]',
      )
    )
      continue;
    const row = rows.get(node) ?? makeRow(node);
    if (questions) {
      const previous = node.closest(turnSelector)?.previousElementSibling;
      if (previous !== row.previousTurn) row.dirty = true;
      row.previousTurn = previous;
    }
    void update(node, row, id);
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
  if (isNotice(event.data.issue)) {
    void chrome.runtime
      .sendMessage({ type: "notice", issue: event.data.issue })
      .catch(() => {});
    return;
  }
  const signal = cleanSignal(event.data.value);
  if (!signal) return;
  if (network.size >= 512 && !network.has(signal.message_id)) {
    const first = network.keys().next().value!;
    network.delete(first);
    origin.delete(first);
  }
  if (event.data.history === true) {
    if (network.has(signal.message_id) && origin.get(signal.message_id) !== "history") return;
    origin.set(signal.message_id, "history");
  } else if (event.data.fallback === true) origin.set(signal.message_id, "fallback");
  else origin.delete(signal.message_id);
  network.set(signal.message_id, signal);
  for (const [node, row] of rows)
    if (node.dataset.messageId === signal.message_id) row.dirty = true;
  schedule();
}
function disable() {
  generation++;
  active = false;
  questions = false;
  window.postMessage({ type: stopSignal }, AMO_SITE);
  window.removeEventListener("message", receive);
  observer.disconnect();
  clearTimeout(scheduled);
  clearTimeout(retry);
  scheduled = retry = 0;
  for (const row of rows.values()) row.host.remove();
  rows.clear();
  network.clear();
  origin.clear();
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
    questions = state.questions === true;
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
        ...(questions
          ? [
              "class",
              "style",
              "contenteditable",
              "open",
              "inert",
              "data-message-author-role",
              "data-testid",
            ]
          : []),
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
