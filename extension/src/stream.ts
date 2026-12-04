import { identifier, label, modelFields, numberMs, object } from "./protocol.ts";
import type { Metadata, Phase, Signal, Timing, Tool } from "./protocol.ts";

export class SSE {
  private tail = "";
  private lines: string[] = [];
  private size = 0;
  private dispatch: (data: string) => void;

  constructor(dispatch: (data: string) => void) {
    this.dispatch = dispatch;
  }
  feed(chunk: string, end = false) {
    this.tail += chunk;
    let start = 0;
    for (let i = 0; i < this.tail.length; i++) {
      const c = this.tail[i];
      if (c !== "\n" && c !== "\r") continue;
      if (c === "\r" && i === this.tail.length - 1 && !end) break;
      this.line(this.tail.slice(start, i));
      if (c === "\r" && this.tail[i + 1] === "\n") i++;
      start = i + 1;
    }
    this.tail = this.tail.slice(start);
    if (this.tail.length > 262144) throw Error("frame_limit");
    if (end) {
      if (this.tail) this.line(this.tail);
      this.line("");
      this.tail = "";
    }
  }
  private line(value: string) {
    if (!value) {
      if (this.lines.length) this.dispatch(this.lines.join("\n"));
      this.lines = [];
      this.size = 0;
    } else if (value === "data" || value.startsWith("data:")) {
      this.size += value.length;
      if (this.size > 262144 || this.lines.length >= 4096) throw Error("frame_limit");
      this.lines.push(value.slice(5).replace(/^ /, ""));
    }
  }
}

function readMetadata(data: unknown, target: Metadata, timing: Timing) {
  if (!object(data)) return;
  for (const key of modelFields) {
    const value = label(data[key]);
    if (value) target[key] = value;
  }
  const ms = numberMs(data.reasoning_ms ?? data.reasoning_duration_ms);
  if (ms !== undefined) timing.reasoning_ms = ms;
}

// Only retain counts, times and explicitly permitted fields. Body text comes from visible DOM.
export class Turn {
  private start: number;
  private conversation?: string;
  private current?: Signal;
  private messages = new Map<string, Signal>();
  private streamMetadata: Metadata;
  private streamTiming: Timing = {};
  private tools: Tool[] = [];
  private calls = new Map<string, Tool>();
  private last = new Map<string, number>();
  private contentPath = "";
  private ended = false;
  private failed = false;

  constructor(start: number, selection?: string, startedAt?: string) {
    this.start = start;
    if (startedAt) this.streamTiming.started_at = startedAt;
    this.streamMetadata = selection ? { selected_model: selection } : {};
  }
  consume(data: string, now: number) {
    if (data.trim() === "[DONE]") {
      this.ended = true;
      return;
    }
    let event: unknown;
    try {
      event = JSON.parse(data);
    } catch {
      return;
    }
    this.visit(event, now, 0);
  }
  private visibleContent(now: number) {
    const current = this.current;
    if (!current) return;
    current.timing.ttft_ms ??= numberMs(now - this.start);
    const prior = this.last.get(current.message_id);
    if (prior !== undefined) {
      const intervals = (current.timing.intervals_ms ??= []);
      if (intervals.length < 512 && prior !== now)
        intervals.push(Math.max(0, Math.round(now - prior)));
    }
    this.last.set(current.message_id, now);
  }
  private message(message: Record<string, unknown>, now: number) {
    this.current = undefined;
    this.contentPath = "";
    const author = object(message.author) ? message.author : {};
    const meta = object(message.metadata) ? message.metadata : {};
    const content = object(message.content) ? message.content : {};
    const call = author.role === "assistant" && message.recipient && message.recipient !== "all";
    if (author.role === "tool" || call) {
      const id = identifier(message.id);
      const parent = identifier(message.parent_id ?? meta.parent_id);
      const related = author.role === "tool" && parent ? this.calls.get(parent) : undefined;
      let tool = related ?? (id ? this.calls.get(id) : undefined);
      const name = label(call ? message.recipient : author.name);
      if (!tool && name && this.tools.length < 64) {
        tool = { name, status: "observed" };
        this.tools.push(tool);
      }
      if (tool) {
        if (id && this.calls.size < 128) this.calls.set(id, tool);
        tool.status = label(message.status) ?? (call ? "requested" : "observed");
        const duration = numberMs(meta.duration_ms);
        if (duration !== undefined) tool.duration_ms = duration;
      }
      return;
    }
    const id = identifier(message.id);
    if (
      !id ||
      author.role !== "assistant" ||
      meta.is_visually_hidden_from_conversation === true ||
      (message.channel && message.channel !== "final") ||
      (message.recipient && message.recipient !== "all") ||
      (content.content_type && !["text", "multimodal_text"].includes(String(content.content_type)))
    )
      return;
    if (!this.messages.has(id) && this.messages.size >= 32) return;
    const signal: Signal = this.messages.get(id) ?? {
      message_id: id,
      phase: "partial",
      metadata: {},
      timing: {},
      tools: [],
    };
    readMetadata(meta, signal.metadata, signal.timing);
    this.messages.set(id, signal);
    this.current = signal;
    if (
      Array.isArray(content.parts) &&
      content.parts.some((v) => typeof v === "string" && v.trim())
    )
      this.visibleContent(now);
    this.status(message.status);
  }
  private status(value: unknown) {
    if (!this.current) return;
    if (value === "finished_successfully" || value === "completed") this.current.phase = "final";
    if (value === "cancelled" || value === "stopped" || value === "finished_partial_completion")
      this.current.phase = "cancelled";
    if (value === "failed" || value === "error") this.current.phase = "error";
  }
  private visit(node: unknown, now: number, depth: number) {
    if (depth > 8) return;
    if (Array.isArray(node)) {
      for (const item of node.slice(0, 1024)) this.visit(item, now, depth + 1);
      return;
    }
    if (!object(node)) return;
    this.conversation ??= identifier(node.conversation_id);
    if (object(node.message)) this.message(node.message, now);
    if (node.type === "server_ste_metadata" || (!node.message && object(node.metadata))) {
      readMetadata(node.metadata, this.streamMetadata, this.streamTiming);
    }
    if (node.error || node.type === "error") {
      this.failed = true;
      const error = object(node.error) ? node.error : {};
      const code = label(error.code);
      this.streamMetadata.error_code =
        code &&
        /^(capacity|model_at_capacity|rate_limit_exceeded|usage_limit_reached|overloaded|server_error)$/i.test(
          code,
        )
          ? code
          : "stream_error";
    }
    if (object(node.v) && (node.v.message || node.v.conversation_id))
      this.visit(node.v, now, depth + 1);
    if (Array.isArray(node.v)) this.visit(node.v, now, depth + 1);
    if (object(node.data)) this.visit(node.data, now, depth + 1);
    if (!this.current) return;
    if (typeof node.p === "string") this.contentPath = node.p;
    const path = this.contentPath;
    if (path === "/message/status") this.status(node.v);
    if (path === "/message/metadata")
      readMetadata(node.v, this.current.metadata, this.current.timing);
    if (path.startsWith("/message/metadata/")) {
      readMetadata(
        { [path.slice("/message/metadata/".length)]: node.v },
        this.current.metadata,
        this.current.timing,
      );
    }
    if (
      /^\/message\/content\/parts\/\d+$/.test(path) &&
      typeof node.v === "string" &&
      node.v.trim()
    )
      this.visibleContent(now);
  }
  snapshot(now: number, end?: "eof" | "cancelled" | "error"): Signal[] {
    return Array.from(this.messages.values(), (m) => {
      let phase = m.phase === "final" && !end ? "partial" : m.phase;
      if (this.failed || end === "error") phase = "error";
      else if (end === "cancelled") phase = "cancelled";
      else if (phase === "partial" && end === "eof") phase = this.ended ? "final" : "cancelled";
      const timing = { ...this.streamTiming, ...m.timing };
      if (end === "eof" && phase === "final") timing.total_ms = numberMs(now - this.start);
      return {
        message_id: m.message_id,
        conversation_id: this.conversation,
        phase,
        metadata: { ...this.streamMetadata, ...m.metadata },
        timing,
        tools: [...this.tools],
      };
    });
  }
}

export function historySignals(payload: unknown, conversation: string): Signal[] {
  if (!object(payload)) return [];
  const entries = object(payload.mapping)
    ? Object.values(payload.mapping)
    : Array.isArray(payload.messages)
      ? payload.messages
      : [];
  const results: Signal[] = [];
  for (const item of entries.slice(-512)) {
    if (!object(item)) continue;
    const message = object(item.message) ? item.message : item;
    const id = identifier(message.id);
    if (
      !id ||
      !object(message.author) ||
      message.author.role !== "assistant" ||
      (message.channel && message.channel !== "final") ||
      !object(message.metadata) ||
      message.metadata.is_visually_hidden_from_conversation === true
    )
      continue;
    const metadata: Metadata = {};
    const timing: Timing = {};
    readMetadata(message.metadata, metadata, timing);
    if (!Object.keys(metadata).length && !Object.keys(timing).length) continue;
    const phase = message.status === "finished_successfully" ? "final" : "partial";
    results.push({
      message_id: id,
      conversation_id: conversation,
      phase,
      metadata,
      timing,
      tools: [],
    });
  }
  return results;
}
