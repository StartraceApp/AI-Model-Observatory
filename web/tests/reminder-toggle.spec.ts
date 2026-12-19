import { test, expect } from "@playwright/test";
import { startLocalService } from "./local-service";

test("the bell mutes reminders without hiding history, persists and recovers from a failed save", async ({
  page,
  request,
}) => {
  const { url, run, stop } = await startLocalService(request);
  try {
    const writes: unknown[] = [];
    await page.route("**/api/codex-monitor", (route) =>
      route.fulfill({
        json: {
          enabled: true,
          state: "running",
          alerts: [{ id: "old", kind: "fixture", title: "历史异常样例" }],
        },
      }),
    );
    await page.route("**/api/settings", async (route) => {
      writes.push(route.request().postDataJSON());
      if (writes.length === 2) {
        await route.fulfill({ status: 503, json: { detail: "Unavailable" } });
      } else {
        await route.continue();
      }
    });
    await page.goto(url);
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();
    const bell = page.getByRole("switch", { name: "模型变化提醒" });
    await expect(bell).toBeChecked();
    await bell.locator("svg").click();
    await expect(bell).toHaveAttribute("aria-checked", "false");
    await expect(bell).toContainText("已静音");
    await page.reload();
    await expect(bell).toHaveAttribute("aria-checked", "false");
    await expect(page.locator(".mh-alerts")).toContainText("历史异常样例");
    await bell.press("Space");
    await expect(page.locator(".mh-watch [role=alert]")).toBeVisible();
    await expect(bell).not.toBeChecked();
    await bell.click();
    await expect(bell).toBeChecked();
    await expect(page.locator(".mh-watch [role=alert]")).toHaveCount(0);
    await page.reload();
    await expect(bell).toBeChecked();
    expect(writes).toEqual([
      { reminders_enabled: false },
      { reminders_enabled: true },
      { reminders_enabled: true },
    ]);
  } finally {
    await stop();
  }
});
