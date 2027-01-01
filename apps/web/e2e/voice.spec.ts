/** Voice: voice mode lifecycle, End/Esc stop speech, mic release, PTT, barge-in, reconnect without re-speaking. */
import type { Page } from "@playwright/test";
import {
  test,
  expect,
  ask,
  send,
  replies,
  spoken,
  spokenSince,
  playing,
  micLive,
  asrRunning,
  mark,
  say,
  waitSpeaking,
  waitConnected,
  openSettings,
  ttsRequests,
} from "./support/fixtures";

const LONG_Q = "Explain quantum computing simply";

async function openVoiceMode(page: Page) {
  await page.getByRole("button", { name: "Start voice mode" }).click();
  const dlg = page.getByRole("dialog", { name: "Voice mode" });
  await expect(dlg).toBeVisible();
  return dlg;
}

async function expectSilentFor(page: Page, since: number, ms: number) {
  await page.waitForTimeout(ms);
  const after = await spokenSince(page, since);
  expect(after, `ARIA kept speaking after stop: ${JSON.stringify(after.map((s) => s.text))}`).toEqual([]);
  expect(await playing(page)).toBe(0);
}

test.describe("voice mode & mic", () => {
  test("voice mode opens (mic + recognition on) and closes (mic released)", async ({ app }) => {
    const dlg = await openVoiceMode(app);
    await expect.poll(() => micLive(app), { timeout: 8000 }).toBe(true);
    await expect.poll(() => asrRunning(app), { timeout: 8000 }).toBe(true);
    await dlg.getByRole("button", { name: "Close voice mode" }).click();
    await expect(dlg).toBeHidden();
    await expect.poll(() => micLive(app), { timeout: 5000, message: "mic track still live after closing voice mode" }).toBe(false);
    await expect.poll(() => asrRunning(app), { timeout: 5000 }).toBe(false);
  });

  test("voice mode: a spoken question gets a captioned, spoken answer", async ({ app }) => {
    const dlg = await openVoiceMode(app);
    await expect.poll(() => asrRunning(app), { timeout: 8000 }).toBe(true);
    const t0 = await mark(app);
    expect(await say(app, "what is the capital of France")).toBe(true);
    await expect(dlg).toContainText(/capital of France/i);
    await expect.poll(async () => (await spokenSince(app, t0)).length, { timeout: 45_000 }).toBeGreaterThan(0);
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    await expect(dlg).toBeHidden();
  });

  test("CRITICAL (default settings): typed turn → open voice mode → End while ARIA answers → silence, mic released", async ({ app }) => {
    await send(app, LONG_Q);
    const dlg = await openVoiceMode(app);
    await expect.poll(() => micLive(app), { timeout: 8000 }).toBe(true);
    // voice mode makes the answer audible; wait until it actually speaks (or the answer finishes)
    await expect.poll(() => playing(app), { timeout: 45_000 }).toBeGreaterThan(0).catch(() => undefined);
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    const tEnd = await mark(app);
    await expect(dlg).toBeHidden();
    await expect.poll(() => playing(app), { timeout: 1000 }).toBe(0);
    await expectSilentFor(app, tEnd + 100, 8000);
    expect(await micLive(app), "mic still live after End").toBe(false);
    expect(await asrRunning(app), "recognition still running after End").toBe(false);
  });

  test("CRITICAL (voice turn): ask by voice in voice mode, End while ARIA speaks → silence, mic released", async ({ app }) => {
    const dlg = await openVoiceMode(app);
    await expect.poll(() => asrRunning(app), { timeout: 8000 }).toBe(true);
    await say(app, "explain quantum computing simply");
    await waitSpeaking(app, 45_000);
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    const tEnd = await mark(app);
    await expect(dlg).toBeHidden();
    await expect.poll(() => playing(app), { timeout: 1000 }).toBe(0);
    await expectSilentFor(app, tEnd + 100, 8000);
    expect(await micLive(app)).toBe(false);
    expect(await asrRunning(app)).toBe(false);
  });

  test("speech policy: typed turn silent by default; 'Read answers aloud' speaks it; 'Speak replies' off silences all", async ({ app }) => {
    await ask(app, "Hello ARIA");
    await app.waitForTimeout(2500);
    expect(await spoken(app), "typed turn was spoken although Read answers aloud is off").toEqual([]);
    const ra = app.getByRole("switch", { name: "Read answers aloud" });
    await expect(ra).toHaveAttribute("aria-checked", "false");
    await ra.click();
    await expect(ra).toHaveAttribute("aria-checked", "true");
    let t = await mark(app);
    await ask(app, "What is the capital of France?");
    await expect.poll(async () => (await spokenSince(app, t)).length, { timeout: 30_000 }).toBeGreaterThan(0);
    await app.keyboard.press("Escape");
    const dlg = await openSettings(app, "General");
    const sw = dlg.getByRole("switch", { name: "Speak replies" });
    await expect(sw).toHaveAttribute("aria-checked", "true");
    await sw.click();
    await expect(sw).toHaveAttribute("aria-checked", "false");
    await app.keyboard.press("Escape");
    await expect(dlg).toBeHidden();
    t = await mark(app);
    await ask(app, "Tell me a fun fact about the moon");
    await expectSilentFor(app, t, 3000);
    const reqs = (await ttsRequests(app)).filter((r) => r.t > t);
    expect(reqs, "TTS synthesis was requested although Speak replies is off").toEqual([]);
  });

  test("push-to-talk: hold Space, speak, release → voice turn submitted and answered", async ({ app }) => {
    await app.locator("#aria-input").blur();
    await app.keyboard.down("Space");
    await expect.poll(() => asrRunning(app), { timeout: 5000 }).toBe(true);
    expect(await micLive(app)).toBe(true);
    await say(app, "What's the weather in Bengaluru?");
    await app.keyboard.up("Space");
    await expect(app.getByRole("log", { name: "Conversation" }).getByText("What's the weather in Bengaluru?")).toBeVisible({ timeout: 10_000 });
    await expect(replies(app).first().getByRole("region", { name: "Weather" })).toBeVisible({ timeout: 45_000 });
    await expect.poll(() => asrRunning(app), { timeout: 5000 }).toBe(false);
    // mic should not stay hot after a push-to-talk turn (hands-free is off)
    await expect.poll(() => micLive(app), { timeout: 5000, message: "mic left live after push-to-talk" }).toBe(false);
  });

  test("voice mode mute releases the microphone", async ({ app }) => {
    const dlg = await openVoiceMode(app);
    await expect.poll(() => micLive(app), { timeout: 8000 }).toBe(true);
    await dlg.getByRole("button", { name: "Mute" }).click();
    await expect.poll(() => micLive(app), { timeout: 3000 }).toBe(false);
    expect(await asrRunning(app)).toBe(false);
    await dlg.getByRole("button", { name: "Unmute" }).click();
    await expect.poll(() => asrRunning(app), { timeout: 5000 }).toBe(true);
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    await expect.poll(() => micLive(app), { timeout: 3000 }).toBe(false);
  });

});

test.describe("stopping speech (typed turns with Read answers aloud on)", () => {
  test.use({ readAloud: true });

  test("CRITICAL: End voice mode while ARIA is still THINKING → no speech afterwards, mic released", async ({ app }) => {
    await send(app, LONG_Q);
    await expect(app.getByRole("log", { name: "Conversation" })).toBeVisible();
    const dlg = await openVoiceMode(app);
    await expect.poll(() => micLive(app), { timeout: 8000 }).toBe(true);
    // End before (or right as) the first clause plays
    const tEnd = await mark(app);
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    await expect(dlg).toBeHidden();
    await expectSilentFor(app, tEnd + 250, 10_000);
    expect(await micLive(app)).toBe(false);
    expect(await asrRunning(app)).toBe(false);
  });

  test("CRITICAL: End voice mode while ARIA is SPEAKING → speech stops at once and never resumes, mic released", async ({ app }) => {
    await send(app, LONG_Q);
    await waitSpeaking(app, 45_000);
    const dlg = await openVoiceMode(app);
    await expect.poll(() => micLive(app), { timeout: 8000 }).toBe(true);
    await dlg.getByRole("button", { name: "End voice mode" }).click();
    const tEnd = await mark(app);
    await expect(dlg).toBeHidden();
    await expect.poll(() => playing(app), { timeout: 1000, message: "audio still playing 1s after End" }).toBe(0);
    await expectSilentFor(app, tEnd + 100, 8000);
    expect(await micLive(app)).toBe(false);
    expect(await asrRunning(app)).toBe(false);
  });

  test("Esc stops speech and it does not resume", async ({ app }) => {
    await send(app, LONG_Q);
    await waitSpeaking(app, 45_000);
    await app.keyboard.press("Escape");
    const t = await mark(app);
    await expect.poll(() => playing(app), { timeout: 1000 }).toBe(0);
    await expectSilentFor(app, t + 100, 6000);
  });

  test("Stop speaking button in the composer stops speech", async ({ app }) => {
    await send(app, LONG_Q);
    await waitSpeaking(app, 45_000);
    await app.getByRole("button", { name: "Stop speaking" }).click();
    const t = await mark(app);
    await expect.poll(() => playing(app), { timeout: 1000 }).toBe(0);
    await expectSilentFor(app, t + 100, 5000);
  });

  test("new typed turn while ARIA is speaking interrupts the old answer", async ({ app }) => {
    await send(app, LONG_Q);
    await waitSpeaking(app, 45_000);
    const t = await mark(app);
    await send(app, "What is 2 plus 2?");
    await expect(replies(app)).toHaveCount(2, { timeout: 30_000 });
    await expect(replies(app).nth(1).getByRole("button", { name: "Details" })).toBeAttached({ timeout: 45_000 });
    await app.waitForTimeout(5000);
    const oldText = await replies(app).nth(0).innerText();
    const newText = await replies(app).nth(1).innerText();
    const key = (x: string) => x.trim().slice(0, 28);
    const later = await spokenSince(app, t + 50);
    // a clause spoken after the new question that belongs to the OLD answer (and not the new one)
    const fromOld = later.filter((s) => oldText.includes(key(s.text)) && !newText.includes(key(s.text)));
    expect(fromOld, "old answer kept speaking over the new one").toEqual([]);
  });

  test("barge-in: pressing Space (push-to-talk) while ARIA speaks stops the speech", async ({ app }) => {
    await send(app, LONG_Q);
    await waitSpeaking(app, 45_000);
    await app.locator("#aria-input").blur();
    await app.keyboard.down("Space");
    const t = await mark(app);
    await expect.poll(() => playing(app), { timeout: 1000 }).toBe(0);
    await app.keyboard.up("Space");
    await expectSilentFor(app, t + 100, 4000);
  });

  test("WebSocket drop: reconnects, keeps the transcript, does not re-speak history", async ({ app }) => {
    const reply = await ask(app, "What is the capital of Australia?");
    const answer = (await reply.innerText()).slice(0, 40);
    await app.waitForTimeout(4000); // let the answer finish speaking
    await app.keyboard.press("Escape");
    const t = await mark(app);
    await app.evaluate(() => (window as any).__qa.sockets.forEach((s: WebSocket) => s.close()));
    await expect(app.getByText(/reconnecting|Connection lost/i).first()).toBeVisible({ timeout: 10_000 }).catch(() => undefined);
    await waitConnected(app, 30_000);
    await expect(replies(app)).toHaveCount(1);
    await expect(replies(app).first()).toContainText(answer.split("\n")[0]!.slice(0, 20));
    await app.waitForTimeout(3000);
    expect(await spokenSince(app, t)).toEqual([]);
    // still usable after reconnect
    await ask(app, "Thanks");
  });

  test("reload: keeps the transcript of the current chat and does not re-speak it", async ({ app }) => {
    const reply = await ask(app, "What is the capital of Japan?");
    await expect(reply).toContainText(/Tokyo/i);
    await app.reload();
    await waitConnected(app);
    await app.waitForTimeout(3000);
    expect(await spoken(app), "history re-spoken after reload").toEqual([]);
    await expect(app.getByRole("log", { name: "Conversation" }).getByText("What is the capital of Japan?")).toBeVisible({ timeout: 5000 });
  });
});
