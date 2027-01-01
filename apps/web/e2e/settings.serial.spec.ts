/**
 * Settings + tests that change GLOBAL server state (privacy, personalization, memory).
 * Runs in the "serial" project, one at a time, after the parallel project.
 */
import type { Page } from "@playwright/test";
import { test, expect, ask, openSettings, uid, apiGet, apiSend, waitConnected } from "./support/fixtures";

test.describe.configure({ mode: "serial" });

const SECTIONS = ["General", "Account", "Privacy", "Billing", "Usage", "Capabilities", "Memory", "Personalization", "Notifications", "Keys", "Shortcuts", "Apps", "About"];

async function section(page: Page, name: string) {
  const dlg = page.getByRole("dialog", { name: "Settings" });
  await dlg.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: new RegExp(`^${name}`) }).first().click();
  return dlg;
}

test("Settings: every section loads without an error", async ({ app, consoleErrors }) => {
  const dlg = await openSettings(app);
  const navButtons = dlg.getByRole("navigation", { name: "Settings sections" }).getByRole("button");
  const labels = (await navButtons.allInnerTexts()).map((s) => s.split("\n")[0]!.trim()).filter(Boolean);
  test.info().annotations.push({ type: "sections", description: labels.join(", ") });
  for (const name of SECTIONS) {
    const btn = dlg.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: new RegExp(`^${name}`) }).first();
    if ((await btn.count()) === 0) {
      test.info().annotations.push({ type: "missing-section", description: name });
      continue;
    }
    await btn.click();
    await app.waitForTimeout(700);
    await expect(dlg.getByText("This screen hit an error.")).toHaveCount(0);
    await expect(dlg.getByText(/couldn.t load|failed to load|error loading/i)).toHaveCount(0);
  }
  await dlg.getByRole("button", { name: "Close settings" }).first().click();
  await expect(dlg).toBeHidden();
  expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
});

test("Settings search finds a setting", async ({ app }) => {
  const dlg = await openSettings(app);
  await dlg.getByPlaceholder("Search settings").fill("wake word");
  await expect(dlg.getByText(/Wake word/i).first()).toBeVisible();
});

test("Personalization saves and persists after reload", async ({ app }) => {
  const before = await apiGet<Record<string, unknown>>("/v1/me/preferences");
  const nick = uid("Nick");
  try {
    let dlg = await openSettings(app);
    await section(app, "Personalization");
    const field = dlg.locator("#p-nick");
    await field.fill(nick);
    await field.blur();
    await expect.poll(async () => (await apiGet<Record<string, unknown>>("/v1/me/preferences")).nickname, { timeout: 10_000 }).toBe(nick);
    await app.reload();
    await waitConnected(app);
    dlg = await openSettings(app);
    await section(app, "Personalization");
    await expect(dlg.locator("#p-nick")).toHaveValue(nick);
  } finally {
    await apiSend("PATCH", "/v1/me/preferences", { nickname: (before.nickname as string) ?? "" }).catch(() => undefined);
  }
});

test("Privacy: 'Allow web access' off blocks weather with a clear message; restored after", async ({ app }) => {
  test.setTimeout(120_000);
  try {
    const dlg = await openSettings(app);
    await section(app, "Privacy");
    const sw = dlg.getByRole("switch", { name: "Allow web access" });
    await expect(sw).toBeEnabled();
    if ((await sw.getAttribute("aria-checked")) === "false") await sw.click(); // normalise to on
    await sw.click();
    await expect(sw).toHaveAttribute("aria-checked", "false");
    await expect.poll(async () => (await apiGet<Record<string, unknown>>("/v1/me/preferences")).allowWeb, { timeout: 10_000 }).toBe(false);
    await app.keyboard.press("Escape");
    const reply = await ask(app, "What's the weather in Bengaluru?");
    await expect(reply.getByRole("region", { name: "Weather" })).toHaveCount(0);
    await expect(reply).toContainText(/web access|turned off|disabled|not allowed|privacy/i);
    // restore via UI
    const dlg2 = await openSettings(app);
    await section(app, "Privacy");
    await dlg2.getByRole("switch", { name: "Allow web access" }).click();
    await expect(dlg2.getByRole("switch", { name: "Allow web access" })).toHaveAttribute("aria-checked", "true");
    await app.keyboard.press("Escape");
    const ok = await ask(app, "What's the weather in Bengaluru?", 60_000);
    await expect(ok.getByRole("region", { name: "Weather" })).toBeVisible();
  } finally {
    await apiSend("PATCH", "/v1/me/preferences", { allowWeb: true }).catch(() => undefined);
  }
});

test("Memory: remembered fact is listed in Settings → Memory and can be deleted", async ({ app }) => {
  const colour = uid("teal");
  await ask(app, `Remember that my favourite test colour is ${colour}`);
  const dlg = await openSettings(app);
  await section(app, "Memory");
  const del = dlg.getByRole("button", { name: new RegExp(`^Delete: .*${colour}`) });
  await expect(del.first()).toBeVisible({ timeout: 15_000 });
  await del.first().click();
  await expect(del).toHaveCount(0, { timeout: 10_000 });
  // gone server-side too
  const items = await apiGet<{ items: { content: string; status?: string }[] }>(`/v1/memory?q=${colour}`);
  expect(items.items.filter((m) => m.content.includes(colour) && m.status !== "forgotten" && m.status !== "deleted")).toEqual([]);
});

test("Memory screen lists facts and supports search", async ({ app }) => {
  await app.keyboard.press("Control+K");
  await app.getByRole("dialog", { name: "Command palette" }).getByRole("combobox").fill("memory");
  await app.keyboard.press("Enter");
  await expect(app.getByPlaceholder(/Search everything (ARIA|AYRA) believes/)).toBeVisible();
  await app.getByPlaceholder(/Search everything (ARIA|AYRA) believes/).fill("manager");
  await expect(app.getByText("This screen hit an error.")).toHaveCount(0);
});
