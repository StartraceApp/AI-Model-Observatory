export type Phase = "partial" | "final" | "cancelled" | "error";
export const modelFields = [
  "model_slug",
  "default_model_slug",
  "requested_model_slug",
  "resolved_model_slug",
  "reasoning_effort",
  "model_version",
] as const;
type Field =
  | (typeof modelFields)[number]
  | "selected_model"
  | "dom_model_slug"
  | "client_version"
  | "error_code";
export type Metadata = Partial<Record<Field, string>> & {
  historical_dom?: boolean;
  web_capture?: "dom" | "history_json" | "sse" | "sse_fallback";
  sse_reported?: boolean;
};
export type Timing = {
  started_at?: string;
  ttft_ms?: number;
  total_ms?: number;
  reasoning_ms?: number;
  network_ms?: number;
  headers_ms?: number;
  page_hidden?: boolean;
  long_task_ms?: number;
  intervals_ms?: number[];
};
export type Tool = { name: string; status: string; duration_ms?: number };
export type Signal = {
  message_id: string;
  conversation_id?: string;
  phase: Phase;
  metadata: Metadata;
  timing: Timing;
  tools: Tool[];
};
export type Observation = Signal & {
  conversation_id: string;
  event_id: string;
  sequence: number;
  observed_at: string;
  client: "chatgpt";
  source: "live" | "replay";
  text?: string;
  prompt?: string;
};
export const bridge = "amo.observation.v1";
export const notices = {
  limit: "观察达到资源上限，后续依赖页面字段",
  transport: "响应格式暂不支持，当前依赖页面字段",
  tooMany: "会话请求返回 HTTP 429，可能触及频率或额度限制",
  unavailable: "会话服务暂不可用（HTTP 503）",
  failed: "会话请求或响应读取失败",
  parse: "部分响应无法解析，当前依赖页面字段",
};
export type Notice = keyof typeof notices;
export function isNotice(value: unknown): value is Notice {
  return typeof value === "string" && Object.hasOwn(notices, value);
}
export const stopSignal = "amo.stop.v1";
export const textLimit = 128_000;
export const object = (x: unknown): x is Record<string, unknown> =>
  x !== null && typeof x === "object" && !Array.isArray(x);

export function identifier(x: unknown): string | undefined {
  return typeof x === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(x) && !secretPrefix.test(x)
    ? x
    : undefined;
}
const secretPrefix = /^(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|eyJ)/i;
export function label(x: unknown): string | undefined {
  if (typeof x !== "string") return;
  const v = x.trim();
  if (redact(v) !== v) return;
  if (!secretPrefix.test(v) && /^[\p{L}\d][\p{L}\d._ +:/()-]{0,95}$/u.test(v)) return v;
}
export function numberMs(x: unknown): number | undefined {
  return typeof x === "number" && Number.isFinite(x) && x >= 0 && x < 86_400_000
    ? Math.round(x)
    : undefined;
}

// Never forward arbitrary page objects or raw exception strings.
export function cleanSignal(x: unknown): Signal | undefined {
  if (!object(x)) return;
  const id = identifier(x.message_id);
  const phase = x.phase;
  if (
    !id ||
    (phase !== "partial" && phase !== "final" && phase !== "error" && phase !== "cancelled")
  )
    return;
  const metadata: Metadata = {};
  if (object(x.metadata)) {
    if (typeof x.metadata.historical_dom === "boolean")
      metadata.historical_dom = x.metadata.historical_dom;
    const path = x.metadata.web_capture;
    if (path === "dom" || path === "history_json" || path === "sse" || path === "sse_fallback")
      metadata.web_capture = path;
    if ((path === "sse" || path === "sse_fallback") && typeof x.metadata.sse_reported === "boolean")
      metadata.sse_reported = x.metadata.sse_reported;
    for (const key of [
      ...modelFields,
      "selected_model",
      "dom_model_slug",
      "client_version",
      "error_code",
    ] as const) {
      const value = label(x.metadata[key]);
      if (value) metadata[key] = value;
    }
  }
  const timing: Timing = {};
  if (object(x.timing)) {
    const start = x.timing.started_at;
    if (
      typeof start === "string" &&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(start) &&
      Number.isFinite(Date.parse(start))
    )
      timing.started_at = start;
    for (const key of [
      "ttft_ms",
      "total_ms",
      "reasoning_ms",
      "headers_ms",
      "long_task_ms",
    ] as const) {
      const value = numberMs(x.timing[key]);
      if (value !== undefined) timing[key] = value;
    }
    const rtt = numberMs(x.timing.network_ms);
    if (rtt) timing.network_ms = rtt;
    if (typeof x.timing.page_hidden === "boolean") timing.page_hidden = x.timing.page_hidden;
    if (Array.isArray(x.timing.intervals_ms)) {
      timing.intervals_ms = x.timing.intervals_ms
        .slice(0, 512)
        .flatMap((v) => numberMs(v) ?? []);
    }
  }
  const tools: Tool[] = [];
  if (Array.isArray(x.tools)) {
    for (const tool of x.tools.slice(0, 64)) {
      if (!object(tool)) continue;
      const name = label(tool.name);
      const status = label(tool.status);
      if (name && status) {
        const duration = numberMs(tool.duration_ms);
        tools.push(
          duration === undefined ? { name, status } : { name, status, duration_ms: duration },
        );
      }
    }
  }
  return {
    message_id: id,
    conversation_id: identifier(x.conversation_id),
    phase,
    metadata,
    timing,
    tools,
  };
}

export function redact(text: string): string {
  return text
    .replace(
      /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g,
      "[private key]",
    )
    .replace(
      /\b(?:authorization|cookie|set-cookie|password|passwd|api[_-]?key|access[_-]?token|refresh[_-]?token|secret)["']?\s*[:=]\s*[^\r\n]*/gi,
      "[credential]",
    )
    .replace(
      /\b(?:bearer\s+\S+|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|eyJ)[\w.-]*)/gi,
      "[credential]",
    )
    .replace(/\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi, "[email]")
    .replace(/https?:\/\/\S+/gi, "[url]")
    .replace(/\b1[3-9]\d{9}\b/g, "[phone]");
}

export function conversationFrom(path: string): string | undefined {
  return identifier(path.match(/(?:^|\/)c\/([^/]+)/)?.[1]);
}
