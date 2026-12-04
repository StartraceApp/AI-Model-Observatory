import { bridge, label, numberMs, stopSignal, type Notice, type Timing } from "./protocol.ts";
import { historySignals, SSE, Turn } from "./stream.ts";

function install() {
  if (location.origin !== AMO_SITE) return;
  const marker = Symbol.for("amo.active.v1");
  const page = window as unknown as Record<symbol, boolean>;
  if (page[marker]) return;
  page[marker] = true;
  const original = window.fetch;
  let active = true;
  const readers = new Set<ReadableStreamDefaultReader<Uint8Array>>();
  const windows = new Map<Turn, { start: number; timing: Timing; expiry: number }>();
  function hidden() {
    if (document.hidden) for (const { timing } of windows.values()) timing.page_hidden = true;
  }
  document.addEventListener("visibilitychange", hidden);
  function accumulate(entries: PerformanceEntry[]) {
    for (const entry of entries) {
      for (const { start, timing } of windows.values()) {
        if (timing.long_task_ms === undefined) continue;
        const overlap = entry.startTime + entry.duration - Math.max(entry.startTime, start);
        timing.long_task_ms += Math.max(0, overlap);
      }
    }
  }
  let tasks: PerformanceObserver | undefined;
  try {
    if (PerformanceObserver.supportedEntryTypes.includes("longtask")) {
      tasks = new PerformanceObserver((list) => accumulate(list.getEntries()));
      tasks.observe({ type: "longtask" });
    }
  } catch {
    tasks = undefined;
  }
  function forget(turn: Turn) {
    clearTimeout(windows.get(turn)?.expiry);
    windows.delete(turn);
  }
  function begin(turn: Turn, start: number) {
    if (windows.size >= 4) return;
    const timing: Timing = { page_hidden: document.hidden };
    if (tasks) timing.long_task_ms = 0;
    try {
      const connection = (navigator as Navigator & { connection?: { rtt?: number } })
        .connection;
      const rtt = numberMs(connection?.rtt);
      if (rtt) timing.network_ms = rtt;
    } catch {
      /* The estimate is optional. */
    }
    windows.set(turn, {
      start,
      timing,
      expiry: window.setTimeout(() => forget(turn), 30 * 60_000),
    });
  }

  function notice(issue: Notice) {
    if (active) window.postMessage({ type: bridge, issue }, AMO_SITE);
  }
  function post(turn: Turn, end?: "eof" | "cancelled" | "error", fallback = false) {
    if (!active) return;
    if (tasks) accumulate(tasks.takeRecords());
    hidden();
    for (const value of turn.snapshot(performance.now(), end)) {
      Object.assign(value.timing, windows.get(turn)?.timing);
      window.postMessage({ type: bridge, value, fallback }, AMO_SITE);
    }
  }
  async function inspect(response: Response, turn: Turn, history?: string) {
    const mime = response.headers.get("content-type")?.toLowerCase();
    if (!active) return;
    if (!response.ok) {
      notice(
        response.status === 429
          ? "tooMany"
          : response.status === 503
            ? "unavailable"
            : "failed",
      );
      return;
    }
    if (readers.size >= 4) return notice("limit");
    if (!response.body || !mime?.startsWith(history ? "application/json" : "text/event-stream"))
      return notice("transport");
    const reader = response.clone().body!.getReader();
    readers.add(reader);
    let limited = false;
    const timeout = window.setTimeout(() => {
      limited = true;
      notice("limit");
      void reader.cancel().catch(() => {});
    }, 30 * 60_000);
    const decoder = new TextDecoder();
    const parser = new SSE((data) => turn.consume(data, performance.now()));
    let bytes = 0;
    let json = "";
    let flush = 0;
    try {
      while (active) {
        const { value, done } = await reader.read();
        if (done) {
          if (history) {
            if (active && !limited) {
              for (const value of historySignals(
                JSON.parse(json + decoder.decode()),
                history,
              )) {
                window.postMessage({ type: bridge, value, history: true }, AMO_SITE);
              }
            }
            break;
          }
          if (!limited) parser.feed(decoder.decode(), true);
          // A local capture limit says nothing about whether generation finished.
          post(turn, limited ? undefined : "eof", limited);
          break;
        }
        bytes += value.byteLength;
        if (bytes > (history ? 2 : 8) * 1024 * 1024) {
          notice("limit");
          post(turn, undefined, true);
          break;
        }
        const chunk = decoder.decode(value, { stream: true });
        if (history) {
          json += chunk;
          continue;
        }
        parser.feed(chunk);
        if (!flush)
          flush = window.setTimeout(() => {
            flush = 0;
            post(turn);
          }, 200);
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") post(turn, "cancelled");
      else if (error instanceof TypeError) {
        notice("failed");
        post(turn, "error");
      } else {
        notice("parse");
        post(turn, undefined, true);
      }
    } finally {
      clearTimeout(flush);
      clearTimeout(timeout);
      readers.delete(reader);
      void reader.cancel().catch(() => {});
    }
  }
  function watch(this: Window, ...args: Parameters<typeof fetch>): ReturnType<typeof fetch> {
    const start = performance.now();
    // Forward exactly once, returning the original promise even if observation fails.
    const pending = Reflect.apply(original, this, args);
    if (!active) return pending;
    try {
      const input = args[0];
      const url = new URL(input instanceof Request ? input.url : String(input), location.href);
      if (url.origin !== AMO_SITE) return pending;
      const history = url.pathname.match(
        /^\/backend-api\/(?:f\/)?conversations?\/([a-zA-Z0-9_-]{1,128})\/?$/,
      )?.[1];
      if (!history && !/^\/backend-api\/(?:f\/)?conversation\/?$/.test(url.pathname))
        return pending;
      const picker = document.querySelector<HTMLElement>(
        '[data-testid="model-switcher-dropdown-button"],[data-testid="model-selector"]',
      );
      const selected = picker?.getClientRects().length ? label(picker.innerText) : undefined;
      const turn = new Turn(
        start,
        selected,
        new Date(performance.timeOrigin + start).toISOString(),
      );
      if (!history) begin(turn, start);
      void pending
        .then((response) => {
          const current = windows.get(turn);
          if (current) current.timing.headers_ms = numberMs(performance.now() - start);
          return inspect(response, turn, history);
        })
        .catch((error) => {
          if (error?.name !== "AbortError") notice("failed");
        })
        .finally(() => forget(turn));
    } catch {
      /* DOM collection remains available. */
    }
    return pending;
  }
  function stop(event: MessageEvent) {
    if (event.source !== window || event.origin !== AMO_SITE || event.data?.type !== stopSignal)
      return;
    active = false;
    tasks?.disconnect();
    document.removeEventListener("visibilitychange", hidden);
    for (const turn of windows.keys()) forget(turn);
    if (window.fetch === watch) window.fetch = original;
    for (const reader of readers) void reader.cancel().catch(() => {});
    delete page[marker];
    window.removeEventListener("message", stop);
  }
  window.addEventListener("message", stop);
  window.fetch = watch;
}
install();
