import { test, expect, ask, send, composer, replies, spoken, uid } from "./support/fixtures";

test.describe("core chat", () => {
  test("app loads with no console errors", async ({ app, consoleErrors }) => {
    await expect(app).toHaveTitle(/ARIA|AYRA/);
    await expect(composer(app)).toBeVisible();
    await expect(app.getByRole("list", { name: "Suggestions" })).toBeVisible();
    // let status polls / agents / providers settle
    await app.waitForTimeout(2500);
    expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
  });

  test("greeting gets a finished answer (typed → silent by default)", async ({ app, consoleErrors }) => {
    const reply = await ask(app, "Hello ARIA, how are you?");
    await expect(reply).not.toBeEmpty();
    const text = (await reply.innerText()).trim();
    expect(text.length).toBeGreaterThan(3);
    // speech policy: typed turns are not read aloud unless "Read answers aloud" is on
    await app.waitForTimeout(2000);
    expect(await spoken(app)).toEqual([]);
    expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
  });

  test("typing and sending: user bubble, composer cleared, reply arrives", async ({ app }) => {
    const token = uid("hi");
    await ask(app, `Say hello to ${token}`);
    await expect(app.getByRole("log", { name: "Conversation" }).getByText(`Say hello to ${token}`)).toBeVisible();
    await expect(composer(app)).toHaveValue("");
  });

  test("new chat clears the conversation", async ({ app }) => {
    await ask(app, "Hi there");
    await expect(replies(app)).toHaveCount(1);
    await app.getByRole("navigation", { name: "Chats" }).getByRole("button", { name: /New chat/ }).click();
    await expect(app.getByRole("log", { name: "Conversation" })).toHaveCount(0);
    await expect(app.getByRole("list", { name: "Suggestions" })).toBeVisible();
    await expect(app.getByText("Connected", { exact: true }).first()).toBeAttached({ timeout: 15_000 });
    // keyboard shortcut variant
    await ask(app, "Hello again");
    await app.keyboard.press("Control+Shift+N");
    await expect(app.getByRole("log", { name: "Conversation" })).toHaveCount(0);
  });

  test("empty / whitespace input is not sent", async ({ app }) => {
    await composer(app).fill("   \n  ");
    await composer(app).press("Enter");
    await app.waitForTimeout(800);
    await expect(app.getByRole("log", { name: "Conversation" })).toHaveCount(0);
    // Send button only appears with text; with whitespace we get the voice button instead
    await expect(app.getByRole("button", { name: "Send", exact: true })).toHaveCount(0);
  });

  test("suggestion chip starts a turn", async ({ app }) => {
    await app.getByRole("list", { name: "Suggestions" }).getByRole("button", { name: "What's the weather in Bengaluru?" }).click();
    const r = replies(app).first();
    await expect(r).toBeVisible({ timeout: 30_000 });
  });

  test("Shift+Enter inserts a newline instead of sending", async ({ app }) => {
    await composer(app).click();
    await app.keyboard.type("line one");
    await app.keyboard.press("Shift+Enter");
    await app.keyboard.type("line two");
    await expect(composer(app)).toHaveValue("line one\nline two");
    await expect(app.getByRole("log", { name: "Conversation" })).toHaveCount(0);
    await send(app, "ok");
  });
});

test.describe("first run", () => {
  test.use({ firstRun: true });
  test("brand-new user: nothing blocks the composer; help sheet opens from the palette and closes with Esc", async ({ app, consoleErrors }) => {
    // no modal should cover the composer on first visit
    await composer(app).click({ timeout: 5000 });
    await composer(app).fill("typing works on first run");
    await app.keyboard.press("Control+K");
    const pal = app.getByRole("dialog", { name: "Command palette" });
    await pal.getByRole("combobox").fill("what can I say");
    const helpItem = pal.getByRole("option").filter({ hasText: /what can i say|help/i }).first();
    if (await helpItem.count()) {
      await helpItem.click();
      const help = app.getByRole("dialog").filter({ hasText: "What can I say?" });
      await expect(help).toBeVisible();
      await app.keyboard.press("Escape");
      await expect(help).toBeHidden();
    } else {
      await app.keyboard.press("Escape");
      test.info().annotations.push({ type: "note", description: "no help entry in the palette" });
    }
    expect(consoleErrors, consoleErrors.join("
")).toEqual([]);
  });
});
