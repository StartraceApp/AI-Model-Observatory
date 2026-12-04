import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { join, resolve } from "node:path";
import { once } from "node:events";
import { chromium } from "playwright";
import { bundle } from "../build.mjs";

const directory = await mkdtemp(resolve(".test-browser-"));
const extension = join(directory, "extension");
const events = [];
let requests = 0;
let pairRequests = 0;
let backendError;
const backend = process.env.AMO_TEST_SERVICE;
if (backend && !/^http:\/\/127\.0\.0\.1:\d+$/.test(backend))
  throw Error("Only loopback is supported");
const code = backend ? process.env.AMO_TEST_PAIR : "fixture-code";
if (!code) throw Error("Supply AMO_TEST_PAIR for the isolated test service");
const site =
  '<!doctype html><html data-build="fixture-build"><body><button data-testid="model-switcher-dropdown-button">fixture-choice</button><main></main></body></html>';
const server = createServer(async (req, res) => {
  try {
    if (req.url === "/api/pair" || req.url === "/api/events") {
      let body = "";
      for await (const part of req) body += part;
      const value = JSON.parse(body);
      if (req.url === "/api/pair") {
        pairRequests++;
        assert.equal(value.code, code);
      } else {
        assert.match(req.headers.authorization ?? "", /^Bearer .+/);
        if (!backend) assert.equal(req.headers.authorization, "Bearer test-local-only");
        assert.equal(value.source, "replay");
        assert.equal(value.client, "chatgpt");
        assert.doesNotMatch(
          body,
          /do-not-forward|example\.com|private-analysis|test-local-only|secret-value/,
        );
        events.push(value);
      }
      res.setHeader("content-type", "application/json");
      if (backend) {
        const headers = { "Content-Type": "application/json", Origin: req.headers.origin };
        if (req.headers.authorization) headers.Authorization = req.headers.authorization;
        const answer = await fetch(backend + req.url, {
          method: "POST",
          headers,
          body,
          redirect: "error",
        });
        assert.equal(
          answer.status,
          200,
          "local API rejected " + req.url + " (" + answer.status + ")",
        );
        res.end(await answer.text());
      } else {
        res.end(
          JSON.stringify(
            req.url === "/api/pair"
              ? { token: "test-local-only" }
              : {
                  record: {
                    reported_model: value.metadata.resolved_model_slug,
                    status: "insufficient",
                    inference: { status: "untrained" },
                  },
                },
          ),
        );
      }
      return;
    }
    if (req.url === "/backend-api/conversation/fixture-chat") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          mapping: {
            a: {
              message: {
                id: "dom-only",
                author: { role: "assistant" },
                status: "finished_successfully",
                metadata: { model_slug: "fixture-history" },
                content: { parts: ["do-not-forward"] },
              },
            },
          },
        }),
      );
      return;
    }
    if (req.url === "/backend-api/f/conversation" && req.method === "POST") {
      requests++;
      let request = "";
      for await (const part of req) request += part;
      assert.equal(request, '{"unchanged":true}');
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      const send = (value) => res.write("data: " + JSON.stringify(value) + "\r\n\r\n");
      send({
        conversation_id: "fixture-chat",
        v: {
          message: {
            id: "fixture-answer",
            author: { role: "assistant" },
            content: { content_type: "text", parts: [""] },
            metadata: {
              model_slug: "fixture-start",
              default_model_slug: "fixture-default",
              requested_model_slug: "fixture-request",
              unrelated: "do-not-forward",
            },
          },
        },
      });
      send({ p: "/message/content/parts/0", o: "append", v: "公开内容" });
      await new Promise((resolve) => setTimeout(resolve, 1100));
      send({ p: "/message/content/parts/0", o: "append", v: "更多" });
      send({ p: "/message/metadata/resolved_model_slug", o: "add", v: "fixture-final" });
      send({ p: "/message/metadata/reasoning_effort", o: "add", v: "medium" });
      send({
        message: {
          id: "tool-row",
          author: { role: "tool", name: "fixture-tool" },
          status: "success",
        },
      });
      res.end("data: [DONE]\r\n\r\n");
      return;
    }
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(site);
  } catch (error) {
    backendError = error;
    res.writeHead(500);
    res.end();
  }
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const origin = "http://127.0.0.1:" + server.address().port;
let context;
try {
  await bundle(extension, origin);
  const edge = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
  const executablePath = process.env.AMO_BROWSER || (existsSync(edge) ? edge : undefined);
  context = await chromium.launchPersistentContext(join(directory, "profile"), {
    executablePath,
    channel: executablePath ? undefined : "chromium",
    headless: true,
    ignoreDefaultArgs: ["--disable-extensions"],
    args: [
      "--disable-extensions-except=" + extension,
      "--load-extension=" + extension,
      "--disable-background-networking",
      "--no-first-run",
      "--disable-sync",
    ],
  });
  await context.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return url.origin === origin || url.protocol === "chrome-extension:"
      ? route.continue()
      : route.abort();
  });
  const worker =
    context.serviceWorkers()[0] ??
    (await context.waitForEvent("serviceworker", { timeout: 10000 }));
  const popup = await context.newPage();
  await popup.goto(new URL("popup.html", worker.url()).href);
  await popup.locator("#code").fill(code);
  await popup.locator("#pair button").click();
  await popup.locator("#authorized").waitFor({ timeout: 5000 });
  assert.equal(await popup.locator("#enable").isEnabled(), false);
  const page = await context.newPage();
  await page.goto(origin + "/c/fixture-chat");
  await page.evaluate(() => {
    document.querySelector("main").innerHTML =
      '<article><div data-message-author-role="assistant" data-message-id="dom-only" data-message-model-slug="fixture-dom" data-is-streaming="false"><p>历史可见</p></div></article>';
  });
  await page.waitForTimeout(550);
  assert.equal(events.length, 0);
  await popup.check("#authorized");
  await popup.click("#enable");
  await page.waitForFunction(() => window[Symbol.for("amo.active.v1")], null, { timeout: 5000 });
  await page.waitForSelector("amo-reply", { timeout: 5000 });
  await page.evaluate(async () => {
    await (await fetch("/backend-api/conversation/fixture-chat")).json();
    document
      .querySelector("main")
      .insertAdjacentHTML(
        "beforeend",
        '<article><div data-message-author-role="assistant" data-message-id="fixture-answer" data-message-model-slug="fixture-dom"><div class="markdown"><h2>标题</h2><p>公开内容 a@example.com</p><p hidden>private-analysis</p><p>api_key=secret-value</p></div></div></article>',
      );
    const response = await fetch("/backend-api/f/conversation", {
      method: "POST",
      body: '{"unchanged":true}',
    });
    const original = await response.text();
    if (!original.includes("[DONE]") || !original.includes("公开内容"))
      throw Error("Page stream changed");
    document.querySelector(".markdown").insertAdjacentHTML("beforeend", "<p>更多</p>");
  });
  const deadline = Date.now() + 15000;
  while (
    !backendError &&
    !events.some(
      (e) => e.phase === "final" && e.metadata.resolved_model_slug === "fixture-final",
    ) &&
    Date.now() < deadline
  ) {
    await page.waitForTimeout(100);
  }
  await page.waitForTimeout(500);
  if (backendError) throw backendError;
  assert.equal(requests, 1);
  assert.equal(pairRequests, 1);
  assert.equal(await page.locator("amo-reply").count(), 2);
  assert(
    events.some(
      (e) => e.message_id === "dom-only" && e.phase === "final" && !e.metadata.model_slug,
    ),
  );
  assert(
    events.some(
      (e) =>
        e.message_id === "dom-only" &&
        e.metadata.model_slug === "fixture-history" &&
        !e.metadata.selected_model &&
        !e.timing.ttft_ms,
    ),
  );
  assert(events.some((e) => e.message_id === "fixture-answer" && e.phase === "partial"));
  const last = events.filter((e) => e.message_id === "fixture-answer").at(-1);
  assert.equal(last.phase, "final");
  assert.equal(last.metadata.selected_model, "fixture-choice");
  assert.equal(last.metadata.model_slug, "fixture-start");
  assert.equal(last.metadata.dom_model_slug, "fixture-dom");
  assert.equal(last.metadata.resolved_model_slug, "fixture-final");
  assert.equal(last.metadata.reasoning_effort, "medium");
  assert.equal(last.tools[0].name, "fixture-tool");
  assert(last.timing.ttft_ms >= 0 && last.timing.total_ms > last.timing.ttft_ms);
  assert.match(last.text, /## 标题/);
  assert.match(last.text, /更多/);
  assert(events.every((e, i) => i === 0 || e.sequence > events[i - 1].sequence));
  assert.equal(new Set(events.map((e) => e.event_id)).size, events.length);
  await popup.click("#disable");
  await page.waitForFunction(() => !window[Symbol.for("amo.active.v1")], null, { timeout: 5000 });
  const count = events.length;
  await page.evaluate(() => (document.querySelector(".markdown").textContent = "disabled"));
  await page.waitForTimeout(600);
  assert.equal(events.length, count);
  assert.equal(await page.locator("amo-reply").count(), 0);
  await popup.click("#unpair");
  await popup.locator("#code").waitFor({ timeout: 5000 });
  console.log(
    JSON.stringify({
      browser: context.browser()?.version(),
      backend: backend ? "real-local" : "fixture",
      events: count,
      modelRequests: 0,
      fixtureRequests: requests,
    }),
  );
} finally {
  await context?.close();
  server.close();
  server.closeAllConnections();
  await rm(directory, { recursive: true, force: true, maxRetries: 4, retryDelay: 300 });
}
