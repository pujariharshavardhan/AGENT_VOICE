/** Rich result cards with real backend data (Wikipedia, weather, news, FX, Commons, Pollinations). */
import { test, expect, ask, send, replies, waitReply, spoken } from "./support/fixtures";

test.describe("rich cards", () => {
  test("entity card: 'Who is Narendra Modi? Show his photo' shows a Knowledge card with a loaded photo", async ({ app }) => {
    const reply = await ask(app, "Who is Narendra Modi? Show his photo", 60_000);
    const card = reply.getByRole("region", { name: "Knowledge" });
    await expect(card).toBeVisible();
    await expect(card).toContainText(/Narendra Modi/i);
    const img = card.locator("img").first();
    await expect(img).toBeVisible();
    // the photo really loaded (not a broken image)
    await expect.poll(() => img.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth > 0), { timeout: 20_000 }).toBe(true);
    await expect(card.getByRole("link").first()).toBeAttached(); // source link
  });

  test("weather card for Bengaluru", async ({ app }) => {
    const reply = await ask(app, "What's the weather in Bengaluru?", 60_000);
    const card = reply.getByRole("region", { name: "Weather" });
    await expect(card).toBeVisible();
    await expect(card).toContainText(/Bengaluru|Bangalore/i);
    await expect(card).toContainText(/°/);
    await expect(card.getByRole("list", { name: "Forecast" })).toBeVisible();
  });

  test("news card for ISRO", async ({ app }) => {
    const reply = await ask(app, "Latest news on ISRO", 60_000);
    const card = reply.getByRole("region", { name: "News" });
    await expect(card).toBeVisible();
    expect(await card.getByRole("link").count()).toBeGreaterThan(0);
  });

  test("currency conversion card", async ({ app }) => {
    const reply = await ask(app, "Convert 100 dollars to rupees", 60_000);
    const card = reply.getByRole("region", { name: "Conversion" });
    await expect(card).toBeVisible();
    await expect(card).toContainText(/100/);
    await expect(card).toContainText(/₹|INR/);
  });

  test("definition card", async ({ app }) => {
    const reply = await ask(app, "Define serendipity", 60_000);
    await expect(reply.getByRole("region", { name: "Definition" })).toBeVisible();
  });

  test("images gallery: Taj Mahal photos open in a lightbox", async ({ app }) => {
    const reply = await ask(app, "Show me photos of the Taj Mahal", 60_000);
    const card = reply.getByRole("region", { name: "Images" });
    await expect(card).toBeVisible();
    const thumbs = card.getByRole("button", { name: /^Open image:/ });
    expect(await thumbs.count()).toBeGreaterThan(1);
    await thumbs.first().click();
    const lightbox = app.getByRole("dialog", { name: /^Image 1 of/ });
    await expect(lightbox).toBeVisible();
    await lightbox.getByRole("button", { name: "Next image" }).click();
    await expect(app.getByRole("dialog", { name: /^Image 2 of/ })).toBeVisible();
    await app.keyboard.press("Escape");
    await expect(app.getByRole("dialog", { name: /^Image \d+ of/ })).toHaveCount(0);
  });

  test("image generation: image card OR a clear rate-limit message", async ({ app }) => {
    test.setTimeout(120_000);
    const before = await replies(app).count();
    await send(app, "Generate an image of a red bicycle leaning on a blue wall");
    const reply = await waitReply(app, before);
    const card = reply.getByRole("region", { name: "Generated image" });
    const limited = reply.getByText(/rate.?limit|too many|wait|try again|seconds/i);
    await expect(card.or(limited).first()).toBeVisible({ timeout: 100_000 });
    if (await card.isVisible()) {
      const img = card.locator("img").first();
      await expect.poll(() => img.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth > 0), { timeout: 60_000 }).toBe(true);
    } else {
      test.info().annotations.push({ type: "note", description: "image service rate-limited: " + (await limited.first().innerText()) });
    }
  });

  test("morning brief shows a brief card with sections", async ({ app }) => {
    const before = await replies(app).count();
    await send(app, "Start the morning brief");
    const brief = app.getByRole("region", { name: "Morning brief" }).or(app.getByLabel("Morning brief"));
    await expect(brief.first()).toBeVisible({ timeout: 45_000 });
    await expect(brief.first()).not.toBeEmpty();
    // typed request → silent by policy; record what happened for the report
    await app.waitForTimeout(2000);
    test.info().annotations.push({ type: "spoken", description: String((await spoken(app)).length) });
    expect(await replies(app).count()).toBeGreaterThanOrEqual(before);
  });
});
