import { defineConfig, devices } from "@playwright/test";
import path from "node:path";

const outputDirectory = process.env.AOCE_PLAYWRIGHT_OUTPUT_DIR
  || path.join(process.env.TEMP || process.cwd(), "aoce-playwright");
const authFile = path.join(outputDirectory, "auth", "admin.json");
const baseURL = process.env.AOCE_FRONTEND_URL || "http://127.0.0.1:5174";

export default defineConfig({
  testDir: "./playwright",
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: [
    ["list"],
    ["html", { outputFolder: path.join(outputDirectory, "html-report"), open: "never" }],
  ],
  outputDir: path.join(outputDirectory, "test-results"),
  use: {
    ...devices["Desktop Chrome"],
    baseURL,
    browserName: "chromium",
    headless: true,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    video: "retain-on-failure",
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
  projects: [
    {
      name: "setup",
      testMatch: /auth\.setup\.js/,
      use: { ...devices["Desktop Chrome"], baseURL, browserName: "chromium", headless: true },
    },
    {
      name: "chromium",
      testIgnore: /auth\.setup\.js/,
      dependencies: ["setup"],
      use: { ...devices["Desktop Chrome"], baseURL, browserName: "chromium", headless: true },
    },
  ],
});

export { authFile, baseURL, outputDirectory };
