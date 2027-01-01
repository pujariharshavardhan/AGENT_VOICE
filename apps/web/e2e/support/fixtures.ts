import { test as base, expect, type BrowserContext, type Locator, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const STUBS = path.join(here, "stubs.js");
export const API = process.env.ARIA_API_URL ?? "http://localhost:8000";

export interface Spoken {
  engine: "server" | "browser";
  text: string;
  t: number;
}

/** Console noise we do not count as app errors (third-party images/favicons failing to load etc.). */
const IGNORED_CONSOLE = [
  /favicon/i,
  /Failed to load resource.*(googleusercontent|wikimedia|wikipedia|pollinations|gstatic|duckduckgo|ytimg|google\.com\/s2)/i,
  /net::ERR_(BLOCKED_BY_ORB|NAME_NOT_RESOLVED|CONNECTION|ABORTED)/i,
  /Download the React DevTools/i,
];

type TestFx = { app: Page; consoleErrors: string[]; firstRun: boolean; readAloud: boolean; freshContext: boolean };
type WorkerFx = { warmContext: BrowserContext };

/**
 * Pages normally share ONE browser context per worker so Vite's ~300 dev modules come from the HTTP cache
 * (a cold load costs ~10 s). Isolation: each test gets a new tab (→ a new ARIA session) and localStorage is
 * wiped on the tab's first navigation. Tests that need their own context (phone emulation) set freshContext.
 */
export const test = base.extend<TestFx, WorkerFx>({
  /** true → "Read answers aloud" for typed turns is pre-enabled (so typed questions produce speech) */
  readAloud: [false, { option: true }],
  /** true → behave like a brand-new user (first-run help sheet shows) */
  firstRun: [false, { option: true }],
  /** true → use the default per-test context (needed for isMobile / hasTouch / custom viewport) */
  freshContext: [false, { option: true }],
  warmContext: [
    async ({ browser }, use, workerInfo) => {
      const ctx = await browser.newContext({
        baseURL: workerInfo.project.use.baseURL,
        viewport: { width: 1280, height: 800 },
        permissions: ["microphone", "clipboard-read", "clipboard-write"],
      });
      await ctx.tracing.start({ screenshots: true, snapshots: true });
      await use(ctx);
      await ctx.tracing.stop().catch(() => undefined);
      await ctx.close();
    },
    { scope: "worker" },
  ],
  consoleErrors: async ({}, use) => {
    await use([]);
  },
  app: async ({ warmContext, browser, freshContext, consoleErrors, firstRun, readAloud, viewport, isMobile, hasTouch, baseURL }, use, testInfo) => {
    const ctx = freshContext
      ? await browser.newContext({ baseURL, viewport, isMobile, hasTouch, permissions: ["microphone", "clipboard-read", "clipboard-write"] })
      : warmContext;
    if (freshContext) await ctx.tracing.start({ screenshots: true, snapshots: true }).catch(() => undefined);
    else await ctx.tracing.startChunk({ title: testInfo.title }).catch(() => undefined);
    const page = await ctx.newPage();
    await page.addInitScript({ path: STUBS });
    // Other engineers edit the app while the suite runs: cut Vite's HMR socket so a hot update or
    // full-reload never lands mid-test (the page keeps the code it loaded with).
    await page.routeWebSocket(/:\d+\/\?token=|vite-hmr/, () => {});
    await page.addInitScript(
      ([firstRun, readAloud]) => {
        try {
          if (sessionStorage.getItem("qa.init")) return; // only on this tab's first load; reloads keep state
          sessionStorage.setItem("qa.init", "1");
          localStorage.clear();
          if (!firstRun) localStorage.setItem("aria.help.seen.v1", "1");
          if (readAloud) localStorage.setItem("aria.voice.readAloudTyped.v1", "1");
        } catch {
          /* storage blocked */
        }
      },
      [firstRun, readAloud] as const,
    );
    page.on("console", (m) => {
      if (m.type() !== "error") return;
      const text = `${m.text()} @ ${m.location()?.url ?? ""}`;
      if (IGNORED_CONSOLE.some((r) => r.test(text))) return;
      consoleErrors.push(text);
    });
    page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${e.message}`));
    page.on("dialog", (d) => void d.dismiss());
    await gotoApp(page);
    await use(page);
    const failed = testInfo.status !== testInfo.expectedStatus;
    if (failed) {
      const shot = testInfo.outputPath("failed.png");
      await page.screenshot({ path: shot }).catch(() => undefined);
      await testInfo.attach("screenshot", { path: shot, contentType: "image/png" }).catch(() => undefined);
      const aria = await page.locator("body").ariaSnapshot().catch(() => "");
      await testInfo.attach("aria-snapshot", { body: aria, contentType: "text/plain" });
      fs.writeFileSync(testInfo.outputPath("aria-snapshot.yml"), aria);
      if (consoleErrors.length) await testInfo.attach("console-errors", { body: consoleErrors.join(String.fromCharCode(10)), contentType: "text/plain" });
    }
    const tracePath = testInfo.outputPath("trace.zip");
    if (freshContext) {
      await ctx.tracing.stop(failed ? { path: tracePath } : undefined).catch(() => undefined);
    } else {
      await ctx.tracing.stopChunk(failed ? { path: tracePath } : undefined).catch(() => undefined);
    }
    if (failed) testInfo.attachments.push({ name: "trace", path: tracePath, contentType: "application/zip" });
    await page.close().catch(() => undefined);
    if (freshContext) await ctx.close();
  },
});
export { expect };

export async function gotoApp(page: Page) {
  await page.goto("/");
  await waitConnected(page);
}

export async function waitConnected(page: Page, timeout = 45_000) {
  await expect(page.getByText("Connected", { exact: true }).first()).toBeAttached({ timeout });
}

export const composer = (page: Page) => page.locator("#aria-input");
export const replies = (page: Page) => page.getByRole("log", { name: "Conversation" }).getByRole("article", { name: /^(ARIA|AYRA)$/ });

/** Type into the composer and press Enter. */
export async function send(page: Page, text: string) {
  const box = composer(page);
  await box.click();
  await box.fill(text);
  await box.press("Enter");
}

/** Send and wait for a NEW reply that has finished streaming (its action bar with "Details" appears). */
export async function ask(page: Page, text: string, timeout = 45_000): Promise<Locator> {
  const before = await replies(page).count();
  await send(page, text);
  await expect(replies(page)).toHaveCount(before + 1, { timeout });
  const reply = replies(page).nth(before);
  await expect(reply.getByRole("button", { name: "Details" })).toBeAttached({ timeout });
  return reply;
}

export async function waitReply(page: Page, before: number, timeout = 45_000): Promise<Locator> {
  await expect(replies(page)).toHaveCount(before + 1, { timeout });
  return replies(page).nth(before);
}

/* ---------------- audio / mic probes ---------------- */
export const spoken = (page: Page): Promise<Spoken[]> => page.evaluate(() => (window as any).__qa.spoken);
export const spokenSince = (page: Page, t: number): Promise<Spoken[]> => page.evaluate((t) => (window as any).__qa.spokenSince(t), t);
export const ttsRequests = (page: Page): Promise<{ text: string; t: number }[]> => page.evaluate(() => (window as any).__qa.ttsRequests);
export const playing = (page: Page): Promise<number> => page.evaluate(() => (window as any).__qa.playing());
export const micLive = (page: Page): Promise<boolean> => page.evaluate(() => (window as any).__qa.micLive());
export const asrRunning = (page: Page): Promise<boolean> => page.evaluate(() => (window as any).__qa.asrRunning());
export const mark = (page: Page): Promise<number> => page.evaluate(() => performance.now());
export const say = (page: Page, text: string, final = true): Promise<boolean> => page.evaluate(([t, f]) => (window as any).__qa.say(t, { final: f }), [text, final] as const);
export const alerts = (page: Page): Promise<string[]> => page.evaluate(() => (window as any).__qa.alerts);

export async function waitSpeaking(page: Page, timeout = 30_000) {
  await expect.poll(() => playing(page), { timeout, message: "ARIA never started speaking" }).toBeGreaterThan(0);
}

/* ---------------- navigation helpers ---------------- */
export async function openSettings(page: Page, section?: string) {
  await page.keyboard.press("Control+,");
  const dlg = page.getByRole("dialog", { name: "Settings" });
  await expect(dlg).toBeVisible();
  if (section) await dlg.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: new RegExp(`^${section}`, "i") }).click();
  return dlg;
}

export function uid(prefix = "qa") {
  return `${prefix}${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

/** REST helpers (backend direct) for setup/teardown and server-side verification. */
export async function apiGet<T = unknown>(p: string): Promise<T> {
  const r = await fetch(API + p);
  if (!r.ok) throw new Error(`${p} → ${r.status}`);
  return (await r.json()) as T;
}
export async function apiSend<T = unknown>(method: string, p: string, body?: unknown): Promise<T> {
  const r = await fetch(API + p, { method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!r.ok) throw new Error(`${method} ${p} → ${r.status} ${await r.text()}`);
  return (await r.json()) as T;
}
