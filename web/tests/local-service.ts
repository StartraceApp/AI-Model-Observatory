import { expect, type APIRequestContext } from "@playwright/test";
import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { createServer } from "node:net";
import { once } from "node:events";

// Windows can assign ephemeral ports a browser refuses to navigate to.
async function browserAddress() {
  for (let attempt = 0; attempt < 20; attempt++) {
    // Windows may hand out an entire run of low ports in sequence. After
    // trying the OS choice, check a high loopback port for availability.
    const port = attempt === 0 ? 0 : 49152 + Math.floor(Math.random() * 16384);
    const socket = createServer().listen(port, "127.0.0.1");
    try {
      await once(socket, "listening");
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "EADDRINUSE" || code === "EACCES") continue;
      throw error;
    }
    const address = socket.address();
    const closed = once(socket, "close");
    socket.close();
    await closed;
    if (!address || typeof address === "string") continue;
    const p = address.port;
    if (p >= 6665 && p <= 6669) continue;
    if (
      p > 2049 &&
      ![3659, 4045, 4190, 5060, 5061, 6000, 6566, 6679, 6697, 10080].includes(p)
    )
      return address;
  }
  throw Error("No browser-compatible loopback port available");
}

export async function startLocalService(request: APIRequestContext) {
  const address = await browserAddress();
  const home = mkdtempSync(join(tmpdir(), "amo-view-"));
  const codex = join(home, "test-codex");
  mkdirSync(join(codex, "sessions"), { recursive: true });
  mkdirSync(join(codex, "archived_sessions"));
  const url = "http://127.0.0.1:" + address.port;
  const env = {
    ...process.env,
    AMO_HOME: home,
    CODEX_HOME: codex,
    AMO_PORT: String(address.port),
    PYTHONUTF8: "1",
  };
  const python =
    process.env.AMO_PYTHON || resolve("../.venv/Scripts/python.exe");
  const run = (...args: string[]) =>
    execFileSync(python, ["-m", "amo", ...args], {
      env,
      encoding: "utf8",
    }).trim();
  const child = spawn(python, ["-m", "amo", "serve"], {
    env,
    stdio: "ignore",
    windowsHide: true,
  });
  async function stop() {
    if (child.exitCode === null) {
      const exit = once(child, "exit");
      try {
        run("stop");
      } catch {
        child.kill();
      }
      const timeout = setTimeout(() => child.kill(), 4000);
      try {
        await exit;
      } finally {
        clearTimeout(timeout);
      }
    }
    rmSync(home, { recursive: true, force: true, maxRetries: 5 });
  }
  try {
    await expect
      .poll(
        () =>
          request
            .get(url + "/api/health")
            .then((r) => r.status())
            .catch(() => 0),
        { timeout: 12000 },
      )
      .toBe(200);
  } catch (error) {
    await stop();
    throw error;
  }
  return { url, env, python, run, stop };
}
