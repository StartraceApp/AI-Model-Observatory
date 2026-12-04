import { bridge, label, stopSignal } from "./protocol.ts";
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

  function post(turn: Turn, end?: "eof" | "cancelled" | "error") {
    if (!active) return;
    for (const value of turn.snapshot(performance.now(), end)) {
      window.postMessage({ type: bridge, value }, AMO_SITE);
    }
  }
  async function inspect(response: Response, turn: Turn, history?: string) {
    const mime = response.headers.get("content-type")?.toLowerCase();
    if (
      !active ||
      readers.size >= 4 ||
      !response.body ||
      !mime?.startsWith(history ? "application/json" : "text/event-stream")
    )
      return;
    const reader = response.clone().body!.getReader();
    readers.add(reader);
    let limited = false;
    const timeout = window.setTimeout(() => {
      limited = true;
      void reader.cancel().catch(() => {});
    }, 30 * 60_000);
    const decoder = new TextDecoder();
    const parser = new SSE((data) => turn.consume(data, performance.now()));
    let bytes = 0;
    let json = "";
    let lastPost = -Infinity;
    try {
      while (active) {
        const { value, done } = await reader.read();
        if (done) {
          if (history) {
            if (active && !limited) {
              for (const value of historySignals(JSON.parse(json + decoder.decode()), history)) {
                window.postMessage({ type: bridge, value, history: true }, AMO_SITE);
              }
            }
            break;
          }
          if (!limited) parser.feed(decoder.decode(), true);
          // A local capture limit says nothing about whether generation finished.
          post(turn, limited ? undefined : "eof");
          break;
        }
        bytes += value.byteLength;
        if (bytes > (history ? 2 : 8) * 1024 * 1024) {
          post(turn);
          break;
        }
        const chunk = decoder.decode(value, { stream: true });
        if (history) {
          json += chunk;
          continue;
        }
        parser.feed(chunk);
        if (performance.now() - lastPost >= 250) {
          post(turn);
          lastPost = performance.now();
        }
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") post(turn, "cancelled");
      else if (error instanceof TypeError) post(turn, "error");
      else post(turn);
    } finally {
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
      void pending.then((response) => inspect(response, turn, history)).catch(() => {});
    } catch {
      /* DOM collection remains available. */
    }
    return pending;
  }
  function stop(event: MessageEvent) {
    if (event.source !== window || event.origin !== AMO_SITE || event.data?.type !== stopSignal)
      return;
    active = false;
    if (window.fetch === watch) window.fetch = original;
    for (const reader of readers) void reader.cancel().catch(() => {});
    delete page[marker];
    window.removeEventListener("message", stop);
  }
  window.addEventListener("message", stop);
  window.fetch = watch;
}
install();
