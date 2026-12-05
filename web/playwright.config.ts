import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  timeout: 40_000,
  use: {
    baseURL: "http://127.0.0.1:19791",
    trace: "retain-on-failure",
    launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH },
  },
  projects: [
    { name: "desktop", use: { viewport: { width: 1360, height: 900 } } },
    { name: "phone", use: { ...devices["Pixel 7"], defaultBrowserType: "chromium" } },
  ],
  webServer: [
    {
      command: "cd .. && .venv/bin/python -m tests.integration.browser_fixture",
      url: "http://127.0.0.1:19792/api/settings",
      timeout: 60_000,
    },
    { command: "npm run dev -- --host 127.0.0.1 --port 19791 --strictPort", port: 19791 },
  ],
});
