/** History sidebar, search, agents gallery, @mention, command palette, theme, timers, attachments. */
import path from "node:path";
import fs from "node:fs";
import os from "node:os";
import type { Page } from "@playwright/test";
import { test, expect, ask, send, replies, uid, apiGet, spoken } from "./support/fixtures";

const sidebar = (p: Page) => p.getByRole("navigation", { name: "Chats" });

/** wait until the sidebar lists a chat whose title contains `text` (the list refreshes after a turn) */
async function chatRow(p: Page, text: string) {
  const row = sidebar(p).getByRole("button", { name: new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) }).first();
  await expect(row).toBeVisible({ timeout: 35_000 });
  return row;
}

test.describe("history sidebar", () => {
  test("lists the current chat, renames it, persists rename server-side, then deletes it", async ({ app }) => {
    const token = uid("hist");
    await ask(app, `Hello, my test token is ${token}`);
    const row = await chatRow(app, token);
    await row.hover();
    const title = (await row.getAttribute("title")) ?? token;
    await sidebar(app).getByRole("button", { name: `Options for ${title}` }).click();
    await app.getByRole("menuitem", { name: "Rename" }).click();
    const input = app.getByRole("textbox", { name: "Chat title" });
    const newTitle = `Renamed ${token}`;
    await input.fill(newTitle);
    await input.press("Enter");
    await expect(sidebar(app).getByRole("button", { name: newTitle, exact: true })).toBeVisible();
    // server persisted it
    await expect
      .poll(async () => (await apiGet<{ title?: string; preview?: string }[]>("/v1/sessions")).some((s) => s.title === newTitle), { timeout: 10_000 })
      .toBe(true);
    // survives reload (new session, but the old chat remains in history with its new name)
    await app.reload();
    await expect(sidebar(app).getByRole("button", { name: newTitle, exact: true })).toBeVisible({ timeout: 20_000 });
    // delete
    await sidebar(app).getByRole("button", { name: newTitle, exact: true }).hover();
    await sidebar(app).getByRole("button", { name: `Options for ${newTitle}` }).click();
    await app.getByRole("menuitem", { name: "Delete" }).click();
    await expect(app.getByText("Delete this chat?")).toBeVisible();
    await app.getByRole("menu").getByRole("button", { name: "Delete", exact: true }).click();
    await expect(sidebar(app).getByRole("button", { name: newTitle, exact: true })).toHaveCount(0);
    await expect
      .poll(async () => (await apiGet<{ title?: string }[]>("/v1/sessions")).some((s) => s.title === newTitle), { timeout: 10_000 })
      .toBe(false);
  });

  test("opening an old chat from the sidebar shows its transcript", async ({ app }) => {
    const token = uid("old");
    await ask(app, `Remember this phrase for the test: ${token}`);
    await app.keyboard.press("Control+Shift+N");
    await expect(app.getByRole("log", { name: "Conversation" })).toHaveCount(0);
    const row = await chatRow(app, token);
    await row.click();
    await expect(app.getByText(token).first()).toBeVisible({ timeout: 15_000 });
  });

  test("search chats filters the list", async ({ app }) => {
    const token = uid("srch");
    await ask(app, `Search marker ${token}`);
    await chatRow(app, token);
    const search = sidebar(app).getByRole("searchbox", { name: "Search chats" });
    await search.fill(token);
    const rows = sidebar(app).getByRole("button", { name: /^Options for / });
    await expect(rows).toHaveCount(1);
    await search.fill(`zz-no-such-chat-${token}`);
    await expect(sidebar(app).getByText("No chats match.")).toBeVisible();
  });

  test("XSS in a chat title renders as text", async ({ app }) => {
    const token = uid("x");
    await ask(app, `Title test ${token}`);
    const row = await chatRow(app, token);
    const title = (await row.getAttribute("title"))!;
    await row.hover();
    await sidebar(app).getByRole("button", { name: `Options for ${title}` }).click();
    await app.getByRole("menuitem", { name: "Rename" }).click();
    const evil = `<img src=x onerror=window.__xss(1)>${token}`;
    await app.getByRole("textbox", { name: "Chat title" }).fill(evil);
    await app.getByRole("textbox", { name: "Chat title" }).press("Enter");
    await expect(sidebar(app).getByRole("button", { name: evil, exact: true })).toBeVisible();
    await app.reload();
    await expect(sidebar(app).getByRole("button", { name: evil, exact: true })).toBeVisible({ timeout: 20_000 });
    expect(await app.evaluate(() => (window as any).__qa.alerts)).toEqual([]);
    expect(await sidebar(app).locator("img[src='x']").count()).toBe(0);
  });
});

test.describe("agents", () => {
  test("Agents gallery opens and 'Chat with Coder' starts a chat labelled with the agent", async ({ app }) => {
    await sidebar(app).getByRole("button", { name: "Agents" }).click();
    await expect(app.getByPlaceholder("Search agents")).toBeVisible();
    await app.getByPlaceholder("Search agents").fill("coder");
    await app.getByRole("button", { name: "Chat with Coder" }).click();
    await expect(app.locator("#aria-input")).toBeVisible();
    const reply = await ask(app, "Write a Python function that adds two numbers");
    await expect(reply).toContainText("Coder");
  });

  test("agent example prompt starts a chat that is answered", async ({ app }) => {
    await sidebar(app).getByRole("button", { name: "Agents" }).click();
    const ex = app.getByRole("button", { name: /merge two sorted lists/i }).first();
    await ex.click();
    await expect(replies(app).first()).toBeVisible({ timeout: 30_000 });
    await expect(replies(app).first()).toContainText(/Coder/);
  });

  test("@mention: picker appears, choosing an agent routes the turn and shows its label", async ({ app }) => {
    const box = app.locator("#aria-input");
    await box.click();
    await box.pressSequentially("@cod");
    const picker = app.getByRole("listbox", { name: "Mention an agent" });
    await expect(picker).toBeVisible();
    await box.press("Enter");
    await expect(picker).toBeHidden();
    await box.pressSequentially("write a function that reverses a string in python");
    await box.press("Enter");
    const r = replies(app).first();
    await expect(r).toBeVisible({ timeout: 30_000 });
    await expect(r).toContainText(/Coder/, { timeout: 30_000 });
  });

  test("@mention typed inline ('@coder …') routes to the agent", async ({ app }) => {
    const reply = await ask(app, "@coder write hello world in rust");
    await expect(reply).toContainText(/Coder/);
    // the "@coder" prefix should not be sent as part of the question
    await expect(app.getByRole("log", { name: "Conversation" }).getByText("@coder write hello world in rust", { exact: true })).toHaveCount(0);
  });
});

test.describe("command palette & theme", () => {
  test("Ctrl+K opens the palette; navigating to Memory works; Esc closes", async ({ app }) => {
    await app.keyboard.press("Control+K");
    const pal = app.getByRole("dialog", { name: "Command palette" });
    await expect(pal).toBeVisible();
    await pal.getByRole("combobox").fill("memory");
    await pal.getByRole("combobox").press("Enter");
    await expect(pal).toBeHidden();
    await expect(app.getByRole("heading", { name: "Memory & Knowledge" })).toBeVisible();
    await app.keyboard.press("Control+K");
    await expect(pal).toBeVisible();
    await app.keyboard.press("Escape");
    await expect(pal).toBeHidden();
  });

  test("palette: free text asks ARIA", async ({ app }) => {
    await app.keyboard.press("Control+K");
    const pal = app.getByRole("dialog", { name: "Command palette" });
    await pal.getByRole("combobox").fill("What is the capital of Italy?");
    await pal.getByRole("combobox").press("Enter");
    await expect(replies(app).first()).toBeVisible({ timeout: 30_000 });
  });

  test("theme switch dark/light persists across reload", async ({ app }) => {
    await app.getByRole("button", { name: "Menu" }).click();
    await app.getByRole("radiogroup", { name: "Theme" }).getByRole("radio", { name: "Dark" }).click();
    await expect(app.locator("html")).toHaveAttribute("data-theme", "dark");
    const bgDark = await app.evaluate(() => getComputedStyle(document.body).backgroundColor);
    await app.reload();
    await expect(app.locator("html")).toHaveAttribute("data-theme", "dark");
    await app.getByRole("button", { name: "Menu" }).click();
    await app.getByRole("radiogroup", { name: "Theme" }).getByRole("radio", { name: "Light" }).click();
    await expect(app.locator("html")).toHaveAttribute("data-theme", "light");
    const bgLight = await app.evaluate(() => getComputedStyle(document.body).backgroundColor);
    expect(bgLight).not.toBe(bgDark);
    await app.reload();
    await expect(app.locator("html")).toHaveAttribute("data-theme", "light");
  });
});

test.describe("timers", () => {
  test("'set a timer for 10 seconds' fires a Timer done notice", async ({ app }) => {
    test.setTimeout(60_000);
    await ask(app, "set a timer for 10 seconds");
    const notice = app.getByText("Timer done");
    await expect(notice).toBeVisible({ timeout: 25_000 });
    await app.getByRole("button", { name: "Dismiss notification" }).first().click();
    await expect(notice).toBeHidden();
  });
});

test.describe("attachments", () => {
  test("upload a PNG and a Markdown doc; the doc's private content is used to answer", async ({ app }) => {
    test.setTimeout(90_000);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "aria-e2e-"));
    const code = uid("ZEPHYR").toUpperCase();
    const md = path.join(dir, "qa-notes.md");
    fs.writeFileSync(md, `# QA project notes\n\nThe secret project codeword is ${code}. The launch date is 14 March.\n`);
    // 2x2 red PNG
    const png = path.join(dir, "red.png");
    fs.writeFileSync(
      png,
      Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==", "base64"),
    );
    await app.locator('input[type="file"]').setInputFiles([png, md]);
    const att = app.getByRole("list", { name: "Attachments" });
    await expect(att.getByRole("img", { name: "red.png" })).toBeVisible();
    await expect(att).toContainText("qa-notes.md");
    await expect(app.getByRole("button", { name: "Send", exact: true })).toBeEnabled({ timeout: 20_000 });
    const reply = await ask(app, "What is the secret project codeword in the attached notes?", 60_000);
    await expect(reply).toContainText(code, { timeout: 5000 });
    // bubble shows both attachments
    const log = app.getByRole("log", { name: "Conversation" });
    await expect(log.getByRole("img", { name: "red.png" })).toBeVisible();
    await expect(log.getByText("qa-notes.md")).toBeVisible();
  });
});
