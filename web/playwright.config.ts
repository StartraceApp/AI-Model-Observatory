import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
  workers: 1,
  timeout: 40000,
  use: {
    headless: true,
    launchOptions: {
      executablePath:
        process.env.AMO_BROWSER ||
        "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    },
  },
  reporter: "list",
});
