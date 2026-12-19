import { expect, test } from "@playwright/test";
import { startLocalService } from "./local-service";

test.use({ timezoneId: "Asia/Shanghai" });

test("theme follows the system or local schedule and preserves manual choices", async ({
  page,
  request,
}) => {
  const { url, run, stop } = await startLocalService(request);
  try {
    await page.clock.install({ time: new Date("2026-06-12T08:10:00+08:00") });
    await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
    await page.goto(url + "/#codex-monitor");
    const root = page.locator("html");
    await expect(root).toHaveAttribute("data-theme", "light");
    await page.locator("input[name=code]").fill(run("pair"));
    await page.getByRole("button", { name: "连接观测台" }).click();

    const bar = page.locator(".mh-topbar");
    const choices = {
      light: bar.getByRole("radio", { name: "浅色模式" }),
      auto: bar.getByRole("radio", { name: "自动模式" }),
      dark: bar.getByRole("radio", { name: "深色模式" }),
    };
    const check = async (
      mode: keyof typeof choices,
      resolved: "light" | "dark",
    ) => {
      await expect(choices[mode]).toBeChecked();
      await expect(bar.getByRole("radio", { checked: true })).toHaveCount(1);
      await expect(root).toHaveAttribute("data-theme-mode", mode);
      await expect(root).toHaveAttribute("data-theme", resolved);
    };
    await check("auto", "light");
    await page.emulateMedia({ colorScheme: "dark" });
    await check("auto", "dark");

    // The previous two-state switch already stored these values.
    for (const mode of ["light", "dark"] as const) {
      await page.evaluate(
        (value) => localStorage.setItem("theme", value),
        mode,
      );
      await page.reload();
      await check(mode, mode);
      await page.emulateMedia({
        colorScheme: mode === "dark" ? "light" : "dark",
      });
      await check(mode, mode);
    }

    await choices.dark.focus();
    await page.keyboard.press("ArrowLeft");
    await check("auto", "light");
    await expect(choices.auto).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await check("light", "light");
    await expect(choices.light).toBeFocused();
    await page.emulateMedia({ colorScheme: "dark" });
    await check("light", "light");
    await choices.auto.click();
    await check("auto", "dark");
    await page.reload();
    await check("auto", "dark");

    await bar.getByRole("link", { name: "数据与设置" }).click();
    const system = page.getByRole("radio", { name: "跟随系统" });
    const timed = page.getByRole("radio", { name: "定时切换" });
    const sunrise = page.getByLabel("浅色开始时间");
    const sunset = page.getByLabel("深色开始时间");
    await expect(system).toBeChecked();
    await choices.dark.click();
    await timed.click();
    await check("auto", "light");
    await expect(sunrise).toHaveValue("07:00");
    await expect(sunset).toHaveValue("19:00");
    await sunrise.fill("09:00");
    await sunrise.blur();
    await check("auto", "dark");
    await sunset.fill("17:00");
    await sunset.blur();
    await page.reload();
    await expect(timed).toBeChecked();
    await expect(sunrise).toHaveValue("09:00");
    await expect(sunset).toHaveValue("17:00");
    await page.emulateMedia({ colorScheme: "light" });
    await check("auto", "dark");

    // Both boundaries must fire while the window remains open.
    const hour = 60 * 60 * 1000;
    await page.clock.fastForward(hour);
    await check("auto", "light");
    await page.clock.fastForward(8 * hour);
    await check("auto", "dark");
    await choices.dark.click();
    await page.clock.fastForward(16 * hour);
    await check("dark", "dark");
    await choices.auto.click();
    await check("auto", "light");

    await sunset.fill("09:00");
    await sunset.blur();
    await expect(
      page.getByRole("alert").filter({
        hasText: "浅色和深色的开始时间不能相同。",
      }),
    ).toBeVisible();
    await check("auto", "light");
    await page.reload();
    await expect(sunrise).toHaveValue("09:00");
    await expect(sunset).toHaveValue("17:00");
    // The light interval can also run overnight (20:00 to 08:00).
    await sunrise.fill("20:00");
    await sunset.fill("08:00");
    await check("auto", "dark");
    await page.clock.fastForward(15 * hour);
    await check("auto", "light");
    await page.clock.fastForward(8 * hour);
    await check("auto", "dark");
    await page.emulateMedia({ colorScheme: "dark" });
    await system.click();
    await check("auto", "dark");
    await page.emulateMedia({ colorScheme: "light" });
    await check("auto", "light");

    await page.setViewportSize({ width: 320, height: 780 });
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
    for (const choice of Object.values(choices)) {
      await expect(choice).toBeInViewport();
    }
    await choices.dark.click();
    await check("dark", "dark");
    await expect
      .poll(() =>
        page.evaluate(
          () =>
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
        ),
      )
      .toBeLessThanOrEqual(0);
  } finally {
    await stop();
  }
});
