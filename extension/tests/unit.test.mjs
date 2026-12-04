import { test } from "node:test";
import assert from "node:assert/strict";
import { SSE, Turn, historySignals } from "../src/stream.ts";
import { cleanSignal, conversationFrom, redact } from "../src/protocol.ts";

const message = {
  id: "a",
  author: { role: "assistant" },
  channel: "final",
  content: { content_type: "text", parts: [""] },
};
test("browser timing preserves observed zero durations, omits unavailable RTT and rejects invalid types", () => {
  const clean = (timing) => cleanSignal({ message_id: "a", phase: "partial", timing }).timing;
  assert.deepEqual(
    clean({ network_ms: 0, headers_ms: 0, page_hidden: false, long_task_ms: 0 }),
    { headers_ms: 0, page_hidden: false, long_task_ms: 0 },
  );
  assert.deepEqual(
    clean({ network_ms: 75, headers_ms: 13.7, page_hidden: true, long_task_ms: 51.8 }),
    { network_ms: 75, headers_ms: 14, page_hidden: true, long_task_ms: 52 },
  );
  assert.deepEqual(
    clean({ network_ms: -2, headers_ms: Infinity, page_hidden: "false", long_task_ms: NaN }),
    {},
  );
});
test("SSE handles every UTF-8 boundary, CRLF, bare CR, multiline and trailing data", () => {
  const bytes = new TextEncoder().encode(
    ": ignore\r\nevent: delta\r\ndata: 中文\r\ndata: two\r\n\r\ndata: x\r\rdata: [DONE]",
  );
  for (let i = 0; i <= bytes.length; i++) {
    const output = [];
    const parser = new SSE((value) => output.push(value));
    const decoder = new TextDecoder();
    parser.feed(decoder.decode(bytes.slice(0, i), { stream: true }));
    parser.feed(decoder.decode(bytes.slice(i)), true);
    assert.deepEqual(output, ["中文\ntwo", "x", "[DONE]"]);
  }
  assert.throws(() => new SSE(() => {}).feed("x".repeat(262145)), /frame_limit/);
});
test("metadata, first nonblank content, event intervals and clocks stay distinct", () => {
  const t = new Turn(20, "Auto", "2026-12-01T00:00:00.000Z");
  t.consume("malformed", 25);
  t.consume(JSON.stringify({ conversation_id: "chat", v: { message } }), 30);
  t.consume(
    JSON.stringify({
      type: "server_ste_metadata",
      metadata: { requested_model_slug: "router", model_slug: "reported" },
    }),
    35,
  );
  t.consume(JSON.stringify({ p: "/message/content/parts/0", o: "append", v: " " }), 45);
  assert.equal(t.snapshot(46)[0].timing.ttft_ms, undefined);
  t.consume(JSON.stringify({ v: "hello" }), 65);
  t.consume(JSON.stringify({ v: "another" }), 74);
  t.consume(
    JSON.stringify({
      o: "patch",
      v: [
        {
          p: "/message/metadata",
          o: "add",
          v: { resolved_model_slug: "resolved", reasoning_ms: 17 },
        },
      ],
    }),
    80,
  );
  t.consume("[DONE]", 90);
  const out = t.snapshot(100, "eof")[0];
  assert.deepEqual(out.metadata, {
    selected_model: "Auto",
    requested_model_slug: "router",
    model_slug: "reported",
    resolved_model_slug: "resolved",
  });
  assert.deepEqual(out.timing, {
    started_at: "2026-12-01T00:00:00.000Z",
    ttft_ms: 45,
    total_ms: 80,
    intervals_ms: [9],
    reasoning_ms: 17,
  });
  assert.equal(out.phase, "final");
  assert.equal(JSON.stringify(out).includes("hello"), false);
});
test("hidden messages, tool output and unrelated metadata cannot become assistant text", () => {
  const t = new Turn(1);
  for (const entry of [
    { ...message, channel: "analysis" },
    { ...message, metadata: { is_visually_hidden_from_conversation: true } },
    { ...message, author: { role: "tool", name: "lookup" }, status: "failed" },
  ])
    t.consume(JSON.stringify({ message: entry }), 2);
  assert.equal(t.snapshot(2).length, 0);
  t.consume(JSON.stringify({ message }), 3);
  t.consume(
    JSON.stringify({
      type: "error",
      error: { code: "rate_limit_exceeded", message: "private" },
    }),
    4,
  );
  const out = t.snapshot(6, "eof")[0];
  assert.deepEqual(out.tools, [{ name: "lookup", status: "failed" }]);
  assert.equal(out.phase, "error");
  assert.equal(out.metadata.error_code, "rate_limit_exceeded");
  assert.equal(out.metadata.selected_model, undefined);
});
test("truncated, interrupted and failed streams keep incomplete states", () => {
  const t = new Turn(0);
  t.consume(JSON.stringify({ message }), 5);
  assert.equal(t.snapshot(8)[0].phase, "partial");
  assert.equal(t.snapshot(8, "eof")[0].phase, "cancelled");
  assert.equal(t.snapshot(8, "cancelled")[0].phase, "cancelled");
  assert.equal(t.snapshot(8, "error")[0].phase, "error");
  assert.equal(t.snapshot(8, "error")[0].timing.total_ms, undefined);
});
test("explicit tool parent IDs join requests and results without reading arguments", () => {
  const t = new Turn(1);
  t.consume(
    JSON.stringify({
      message: {
        ...message,
        id: "call",
        recipient: "calculator",
        content: { parts: ["private"] },
      },
    }),
    2,
  );
  t.consume(
    JSON.stringify({
      message: {
        id: "result",
        parent_id: "call",
        author: { role: "tool" },
        status: "failed",
        metadata: { duration_ms: 8 },
      },
    }),
    3,
  );
  t.consume(JSON.stringify({ message }), 4);
  assert.deepEqual(t.snapshot(5)[0].tools, [
    { name: "calculator", status: "failed", duration_ms: 8 },
  ]);
});
test("history keeps field evidence and omits historical selection and invented timings", () => {
  const meta = { model_slug: "a", resolved_model_slug: "b", extra: "private" };
  const output = historySignals(
    {
      mapping: {
        one: { message: { ...message, metadata: meta, status: "finished_successfully" } },
        two: {
          message: {
            ...message,
            metadata: { ...meta, is_visually_hidden_from_conversation: true },
          },
        },
      },
    },
    "c",
  );
  assert.deepEqual(output, [
    {
      conversation_id: "c",
      message_id: "a",
      phase: "final",
      metadata: { model_slug: "a", resolved_model_slug: "b" },
      timing: {},
      tools: [],
    },
  ]);
});
test("page bridge accepts only bounded fields and strips unknown content", () => {
  const result = cleanSignal({
    message_id: "a",
    phase: "partial",
    text: "private",
    raw: "private",
    metadata: { model_slug: "sk-private", authorization: "private" },
    timing: { ttft_ms: -1, intervals_ms: Array(1000).fill(4) },
    tools: [{ name: "search", status: "ok", arguments: "private" }],
  });
  assert.equal(result.timing.intervals_ms.length, 512);
  assert.equal(JSON.stringify(result).includes("private"), false);
  assert.equal(cleanSignal({ message_id: "a", phase: "execute" }), undefined);
  assert.equal(conversationFrom("/g/example/c/test_123"), "test_123");
  assert.equal(conversationFrom("/"), undefined);
  const text = redact(
    "Authorization: Bearer PRIVATE\nsk-PRIVATE x@private.org https://private.org\napi_key=PRIVATE\n-----BEGIN PRIVATE KEY-----\nPRIVATE",
  );
  assert.doesNotMatch(text, /private\.org|sk-PRIVATE|\bPRIVATE\b/);
});
