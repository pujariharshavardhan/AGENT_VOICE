/**
 * ARIA end-to-end suite — runs against the REAL dev stack (Vite :5173 → FastAPI :8000).
 * Nothing is mocked on the network; only the browser's audio OUTPUT and speech RECOGNITION
 * are instrumented (see stubs.js) so tests can assert on what ARIA "said" and whether the mic is held.
 *
 *   npm run e2e                      # both projects (main in parallel, then global-state tests serially)
 *   npx playwright test -c e2e --project=main -g "weather"
 *
 * Uses the installed Google Chrome (channel "chrome") — never `playwright install`.
 */
import { defineConfig, devices } from "@playwright/test";

const BASE = process.env.ARIA_WEB_URL ?? "http://localhost:5173";

export default defineConfig({
  testDir: ".",
  timeout: 90_000,
  expect: { timeout: 20_000 },
  fullyParallel: true,
  workers: Number(process.env.E2E_WORKERS ?? 3),
  retries: 0,
  reporter: [
    ["list"],
    ["json", { outputFile: `results/results-${process.env.E2E_PROJECT ?? "all"}.json` }],
    ["html", { outputFolder: "results/html", open: "never" }],
  ],
  outputDir: "results/artifacts",
  use: {
    baseURL: BASE,
    channel: "chrome",
    headless: process.env.HEADED ? false : true,
    viewport: { width: 1280, height: 800 },
    permissions: ["microphone", "clipboard-read", "clipboard-write"],
    trace: "off",
    screenshot: "off",
    actionTimeout: 15_000,
    launchOptions: {
      args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--mute-audio"],
    },
  },
  projects: [
    // Independent tests: each gets a fresh browser context → a fresh ARIA session.
    { name: "main", testIgnore: [/serial\.spec\.ts/], use: { ...devices["Desktop Chrome"], channel: "chrome", viewport: { width: 1280, height: 800 } } },
    // Tests that flip GLOBAL server state (privacy, personalization, memory) — run alone, one at a time.
    { name: "serial", testMatch: [/serial\.spec\.ts/], fullyParallel: false, use: { ...devices["Desktop Chrome"], channel: "chrome", viewport: { width: 1280, height: 800 } } },
  ],
});
