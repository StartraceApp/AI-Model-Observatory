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
let resume;
const streamed = new Promise((resolve) => {
  resume = resolve;
});
let requests = 0;
let pairRequests = 0;
let rejection = 0;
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
        if (rejection) {
          res.writeHead(rejection);
          res.end();
          return;
        }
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
                    reported_model:
                      value.metadata.resolved_model_slug ?? value.metadata.model_slug,
                    status: "known",
                    inference: {
                      status: "known",
                      label: value.phase === "partial" ? "fixture-prefix" : "fixture-profile",
                      probabilities: { "fixture-profile": 0.8, "fixture-other": 0.2 },
                      calibration_scope:
                        value.phase === "partial" ? "matching_prefix" : "full_response",
                    },
                  },
                },
          ),
        );
      }
      return;
    }
    if (req.url === "/backend-api/conversation") {
      res.writeHead(429);
      res.end();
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
      send({ p: "/message/content/parts/0", o: "append", v: "公开内容".repeat(16) });
      await streamed;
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
      '<article><div data-message-author-role="user" data-message-id="default-user">do-not-forward</div></article>' +
      '<article><div data-message-author-role="assistant" data-message-id="dom-only" data-message-model-slug="fixture-dom" data-is-streaming="false"><p>历史可见</p></div></article>';
  });
  await page.waitForTimeout(550);
  assert.equal(events.length, 0);
  assert.equal(await popup.isChecked("#questions"), false);
  await popup.check("#authorized");
  await popup.click("#enable");
  await page.waitForFunction(() => window[Symbol.for("amo.active.v1")], null, {
    timeout: 5000,
  });
  await page.waitForSelector("amo-reply", { timeout: 5000 });
  await popup
    .locator("#fields")
    .filter({ hasText: "historical_dom" })
    .waitFor({ timeout: 5000 });
  assert(events.length && events.every((event) => !Object.hasOwn(event, "prompt")));
  await popup.click("#disable");
  await page.waitForFunction(() => !window[Symbol.for("amo.active.v1")]);
  await page.evaluate(() => {
    // A non-message sibling breaks adjacency. The earlier question must never be reused.
    document
      .querySelector("main article")
      .insertAdjacentHTML("afterend", "<article></article>");
    Object.defineProperty(navigator, "connection", { configurable: true, value: { rtt: 75 } });
  });
  await popup.check("#questions");
  await popup.check("#authorized");
  await popup.click("#enable");
  await popup.locator("#state").filter({ hasText: "相邻提问" }).waitFor({ timeout: 5000 });
  await page.waitForFunction(() => window[Symbol.for("amo.active.v1")]);
  await page.waitForSelector("amo-reply", { timeout: 5000 });
  await page.evaluate(async () => {
    await (await fetch("/backend-api/conversation/fixture-chat")).json();
    document
      .querySelector("main")
      .insertAdjacentHTML(
        "beforeend",
        '<article data-testid="conversation-turn-3"><div data-message-author-role="user" data-message-id="fixture-question">' +
          "<p>请写 Python 代码 a@example.com</p><p>api_key=secret-value</p>" +
          '<span hidden>do-not-forward</span><span style="display:none">do-not-forward</span>' +
          '<span aria-hidden="true">do-not-forward</span><span style="opacity:0">do-not-forward</span>' +
          '<span style="color:transparent">do-not-forward</span><span style="clip-path:inset(100%)">do-not-forward</span>' +
          '<input value="do-not-forward"><textarea>do-not-forward</textarea>' +
          '<div contenteditable="true">do-not-forward</div><button>do-not-forward</button>' +
          "<details><summary>选项</summary>do-not-forward</details></div></article>" +
          '<article data-testid="conversation-turn-4"><div data-message-author-role="assistant" data-message-id="fixture-answer" data-message-model-slug="fixture-dom"><div class="markdown"><p>' +
          "公开内容".repeat(16) +
          "</p></div></div></article>",
      );
    const response = await fetch("/backend-api/f/conversation", {
      method: "POST",
      body: '{"unchanged":true}',
    });
    window.fixtureComplete = response.text();
    // Deliberate long task in this isolated page, while the response is still in flight.
    const end = performance.now() + 80;
    while (performance.now() < end) {}
  });
  const accessibility = await context.newCDPSession(page);
  const readBadge = async () => {
    const { nodes } = await accessibility.send("Accessibility.getFullAXTree");
    return nodes.map((node) => node.name?.value ?? "").join("\n");
  };
  const prefixDeadline = Date.now() + 15000;
  while (
    !(await readBadge()).includes("生成中 · 报告 fixture-start") &&
    Date.now() < prefixDeadline
  ) {
    if (backendError) throw backendError;
    await page.waitForTimeout(100);
  }
  await page
    .locator("amo-reply")
    .last()
    .click({ position: { x: 12, y: 10 } });
  const provisional = await readBadge();
  assert.match(provisional, /生成中 · 报告 fixture-start/);
  if (backend) assert.match(provisional, /行为 证据不足/);
  else {
    assert.match(provisional, /行为 fixture-prefix/);
    assert.match(provisional, /按相同前缀长度校准/);
  }
  // Simulate a brief visibility transition in the isolated fixture and verify it survives the final snapshot.
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    document.dispatchEvent(new Event("visibilitychange"));
    delete document.hidden;
    document.dispatchEvent(new Event("visibilitychange"));
  });
  resume();
  await page.evaluate(async () => {
    const original = await window.fixtureComplete;
    if (!original.includes("[DONE]") || !original.includes("公开内容"))
      throw Error("Page stream changed");
    document
      .querySelector(".markdown")
      .insertAdjacentHTML(
        "beforeend",
        "<h2>标题</h2><p>更多".concat(
          "内容".repeat(40),
          " a@example.com</p><p hidden>private-analysis</p><p>api_key=secret-value</p>",
        ),
      );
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
      (e) =>
        e.message_id === "dom-only" &&
        e.phase === "final" &&
        e.metadata.historical_dom &&
        e.metadata.web_capture === "dom" &&
        !e.metadata.model_slug,
    ),
  );
  assert(
    events.some(
      (e) =>
        e.message_id === "dom-only" &&
        e.metadata.model_slug === "fixture-history" &&
        e.metadata.web_capture === "history_json" &&
        !e.metadata.selected_model &&
        !e.timing.ttft_ms,
    ),
  );
  assert(
    events.some(
      (e) =>
        e.message_id === "fixture-answer" &&
        e.phase === "partial" &&
        e.text === "公开内容".repeat(16),
    ),
  );
  const last = events.filter((e) => e.message_id === "fixture-answer").at(-1);
  assert.equal(last.phase, "final");
  assert.equal(last.metadata.historical_dom, false);
  assert.equal(last.metadata.web_capture, "sse");
  assert.equal(last.metadata.sse_reported, true);
  assert.equal(last.metadata.selected_model, "fixture-choice");
  assert.equal(last.metadata.model_slug, "fixture-start");
  assert.equal(last.metadata.dom_model_slug, "fixture-dom");
  assert.equal(last.metadata.resolved_model_slug, "fixture-final");
  assert.equal(last.metadata.reasoning_effort, "medium");
  assert.equal(last.tools[0].name, "fixture-tool");
  assert(last.timing.ttft_ms >= 0 && last.timing.total_ms > last.timing.ttft_ms);
  assert.equal(last.prompt, "请写 Python 代码 [email]\n[credential]");
  assert(
    events
      .filter((e) => e.message_id === "dom-only")
      .every((e) => !e.prompt && e.timing.headers_ms === undefined),
  );
  assert.equal(last.timing.network_ms, 75);
  assert(last.timing.headers_ms >= 0 && last.timing.headers_ms <= last.timing.ttft_ms);
  assert.equal(last.timing.page_hidden, true);
  assert(last.timing.long_task_ms >= 50);
  assert.match(last.text, /## 标题/);
  assert.match(last.text, /更多/);
  assert(events.every((e, i) => i === 0 || e.sequence > events[i - 1].sequence));
  assert.equal(new Set(events.map((e) => e.event_id)).size, events.length);
  await popup
    .locator("#fields")
    .filter({ hasText: "resolved_model_slug" })
    .waitFor({ timeout: 15000 });
  const readable = await readBadge();
  assert.match(readable, /AMO · 报告 fixture-final/);
  if (backend) assert.match(readable, /行为 证据不足/);
  else {
    assert.match(readable, /行为 fixture-profile/);
    assert.match(readable, /已登记类别内的条件概率/);
    assert.match(readable, /fixture-profile  +80\.0%/);
    assert.match(readable, /按完整回复校准/);
  }
  assert.match(readable, /页面与流中的报告值不一致/);
  assert.match(readable, /响应头可用/);
  assert.match(readable, /75 ms（近期网络粗估）/);
  assert.match(readable, /主线程长任务累计/);
  await accessibility.detach();
  if (backend) {
    await page.reload();
    await page.waitForFunction(() => window[Symbol.for("amo.active.v1")], null, {
      timeout: 5000,
    });
    await page.evaluate(() => {
      document.querySelector("main").innerHTML =
        '<article><div data-message-author-role="assistant" data-message-id="fixture-answer" data-message-model-slug="fixture-dom" data-is-streaming="false"><p>重新显示</p></div></article>';
    });
    await page.locator("amo-reply").click({ position: { x: 12, y: 10 } });
    const restored = await context.newCDPSession(page);
    let evidence = "";
    const until = Date.now() + 5000;
    while (!evidence.includes("已关联先前的实时观察") && Date.now() < until) {
      const { nodes } = await restored.send("Accessibility.getFullAXTree");
      evidence = nodes.map((n) => n.name?.value ?? "").join("\n");
      if (!evidence.includes("已关联先前的实时观察")) await page.waitForTimeout(100);
    }
    await restored.detach();
    assert.match(evidence, /已关联先前的实时观察/);
    assert.match(evidence, /首个有效内容/);
    assert.match(evidence, /fixture-tool/);
    assert.equal(events.at(-1).metadata.historical_dom, true);
  }
  await page.evaluate(() =>
    fetch("/backend-api/conversation").then((response) => response.status),
  );
  await popup.locator("#notice").filter({ hasText: "HTTP 429" }).waitFor({ timeout: 5000 });
  if (!backend) {
    // A virtualized gap, multiple authors, or a hidden question container makes the pair ambiguous.
    for (const reason of ["gap", "ambiguous", "hidden"]) {
      await page.evaluate((reason) => {
        const answer = document.querySelector('[data-message-id="fixture-answer"]');
        const turn = answer.closest("article").previousElementSibling;
        turn.dataset.testid = reason === "gap" ? "conversation-turn-1" : "conversation-turn-3";
        if (reason === "ambiguous")
          turn.insertAdjacentHTML(
            "beforeend",
            '<div data-message-author-role="user" id="extra">do-not-forward</div>',
          );
        if (reason === "hidden") {
          turn.querySelector("#extra").remove();
          turn.style.display = "none";
        }
        answer.dataset.messageModelSlug = "case-" + reason;
      }, reason);
      const until = Date.now() + 5000;
      const find = () => events.find((e) => e.metadata.dom_model_slug === "case-" + reason);
      while (!find() && Date.now() < until) await page.waitForTimeout(100);
      assert(find() && !find().prompt, "ambiguous or hidden prompt forwarded: " + reason);
    }
    await page.evaluate(() => {
      document.querySelector(".markdown").textContent = "文".repeat(128001);
    });
    const until = Date.now() + 5000;
    while (
      !events.some(
        (e) => e.message_id === "fixture-answer" && e.phase === "final" && e.text === "",
      ) &&
      Date.now() < until
    )
      await page.waitForTimeout(100);
    assert(
      events.some(
        (e) => e.message_id === "fixture-answer" && e.phase === "final" && e.text === "",
      ),
    );
  }
  await popup.click("#disable");
  await popup.locator("#questions").waitFor({ timeout: 5000 });
  assert.equal(await popup.isChecked("#questions"), false);
  await page.waitForFunction(() => !window[Symbol.for("amo.active.v1")], null, {
    timeout: 5000,
  });
  const count = events.length;
  await page.evaluate(() => (document.querySelector("main p").textContent = "disabled"));
  await page.waitForTimeout(600);
  assert.equal(events.length, count);
  assert.equal(await page.locator("amo-reply").count(), 0);
  if (!backend) {
    for (const status of [409, 401]) {
      rejection = status;
      await popup.check("#authorized");
      await popup.click("#enable");
      await popup
        .locator("#last")
        .filter({ hasText: status === 409 ? "暂停接收" : "配对已失效" })
        .waitFor({ timeout: 5000 });
      await page.waitForFunction(() => !window[Symbol.for("amo.active.v1")], null, {
        timeout: 5000,
      });
      assert.equal(await page.locator("amo-reply").count(), 0);
    }
  } else await popup.click("#unpair");
  await popup.locator("#code").waitFor({ timeout: 5000 });
  console.log(
    JSON.stringify({
      browser: context.browser()?.version(),
      backend: backend ? "real-local" : "fixture",
      events: count,
      modelRequests: 0,
      fixtureRequests: requests,
      optionalPrompt: true,
      fixtureRttMs: last.timing.network_ms,
      headersMs: last.timing.headers_ms,
      longTaskMs: last.timing.long_task_ms,
      pageHidden: last.timing.page_hidden,
    }),
  );
} finally {
  resume();
  await context?.close();
  server.close();
  server.closeAllConnections();
  await rm(directory, { recursive: true, force: true, maxRetries: 4, retryDelay: 300 });
}
