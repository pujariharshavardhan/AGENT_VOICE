/** Phone viewport 390×844. */
import type { Page } from "@playwright/test";
import { test, expect, ask } from "./support/fixtures";

test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, freshContext: true });

async function noHorizontalScroll(page: Page) {
  const r = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, bw: document.body.scrollWidth }));
  expect(r.sw, `page scrolls horizontally: ${JSON.stringify(r)}`).toBeLessThanOrEqual(r.cw + 1);
  expect(r.bw).toBeLessThanOrEqual(r.cw + 1);
}

test.describe("mobile 390×844", () => {
  test("sidebar is a closed drawer that opens and closes", async ({ app }) => {
    await expect(app.getByRole("navigation", { name: "Chats" })).toHaveCount(0);
    await app.getByRole("button", { name: "Open sidebar" }).click();
    const nav = app.getByRole("navigation", { name: "Chats" });
    await expect(nav).toBeVisible();
    await nav.getByRole("button", { name: "Close sidebar" }).click();
    await expect(nav).toHaveCount(0);
    await noHorizontalScroll(app);
  });

  test("composer usable, answer + card render without horizontal scroll", async ({ app }) => {
    await noHorizontalScroll(app);
    const box = app.locator("#aria-input");
    await expect(box).toBeInViewport();
    const reply = await ask(app, "What's the weather in Bengaluru?", 60_000);
    await expect(reply.getByRole("region", { name: "Weather" })).toBeVisible();
    await noHorizontalScroll(app);
    await expect(box).toBeInViewport();
    const bb = await box.boundingBox();
    expect(bb!.x).toBeGreaterThanOrEqual(0);
    expect(bb!.x + bb!.width).toBeLessThanOrEqual(390);
  });

  test("long unbroken text and code do not cause horizontal scroll", async ({ app }) => {
    await ask(app, "Run this:\n```python\nprint('" + "x".repeat(200) + "')\n```");
    await ask(app, "a".repeat(300));
    await noHorizontalScroll(app);
  });

  test("settings opens as a full-screen sheet and closes", async ({ app }) => {
    await app.getByRole("button", { name: "Open sidebar" }).click();
    await app.getByRole("navigation", { name: "Chats" }).getByRole("button", { name: /Settings/ }).click();
    const dlg = app.getByRole("dialog", { name: "Settings" });
    await expect(dlg).toBeVisible();
    const bb = await dlg.boundingBox();
    expect(bb!.width).toBeGreaterThan(380);
    await dlg.getByRole("button", { name: "Close settings" }).first().click();
    await expect(dlg).toBeHidden();
  });

  test("voice mode fits the screen and End closes it", async ({ app }) => {
    await app.getByRole("button", { name: "Start voice mode" }).click();
    const dlg = app.getByRole("dialog", { name: "Voice mode" });
    await expect(dlg).toBeVisible();
    await expect(dlg.getByRole("button", { name: "End voice mode" })).toBeInViewport();
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    await expect(dlg).toBeHidden();
  });
});
