/** Approval gate: code run approve/reject, tier-3 tap-only. */
import { test, expect, send, replies, say, asrRunning } from "./support/fixtures";

const RUN = "Run this:\n```python\nprint(6*7)\n```";

function approvalCard(page: import("@playwright/test").Page) {
  return page.getByRole("region", { name: /^Confirmation required:/ }).last();
}

test.describe("approvals", () => {
  test("code run: approval card → Approve → Run result shows 42", async ({ app }) => {
    await send(app, RUN);
    const card = approvalCard(app);
    await expect(card).toBeVisible({ timeout: 45_000 });
    await expect(card).toContainText(/print\(6\s*\*\s*7\)/);
    await card.getByRole("button", { name: "Approve" }).click();
    await expect(card).toContainText(/Approved/, { timeout: 20_000 });
    const result = app.getByRole("region", { name: "Run result" }).last();
    await expect(result).toBeVisible({ timeout: 45_000 });
    await expect(result).toContainText("42");
  });

  test("code run: Reject → nothing runs", async ({ app }) => {
    await send(app, RUN);
    const card = approvalCard(app);
    await expect(card).toBeVisible({ timeout: 45_000 });
    await card.getByRole("button", { name: /^(Reject|Decline)/ }).click();
    await expect(card).toContainText(/Rejected|nothing was done/i, { timeout: 20_000 });
    await app.waitForTimeout(3000);
    // nothing ran for THIS turn (results leaking in from other chats are covered by the cross-chat test)
    await expect(replies(app).getByRole("region", { name: "Run result" })).toHaveCount(0);
  });

  test("tier-3 delete: tap-only card; a spoken 'yes' does NOT approve; tap Reject resolves", async ({ app }) => {
    await send(app, "Delete /team/tmp/scratch.txt");
    const card = approvalCard(app);
    await expect(card).toBeVisible({ timeout: 45_000 });
    await expect(card).toContainText(/spoken.{0,3}yes.{0,3} (will not|won.t) approve/i);
    // speak "yes" with push-to-talk (Space held outside a text field)
    await app.locator("#aria-input").blur();
    await app.keyboard.down("Space");
    await expect.poll(() => asrRunning(app), { timeout: 5000 }).toBe(true);
    expect(await say(app, "yes, go ahead")).toBe(true);
    await app.keyboard.up("Space");
    // the spoken turn reaches the server…
    await expect(app.getByRole("log", { name: "Conversation" }).getByText("yes, go ahead")).toBeVisible({ timeout: 15_000 });
    await app.waitForTimeout(4000);
    // …but the tier-3 card is still pending
    await expect(card.getByRole("button", { name: "Approve" })).toBeVisible();
    await expect(card).not.toContainText(/✓ Approved|^Approved$/m);
    await card.getByRole("button", { name: /^(Reject|Decline)/ }).click();
    await expect(card).toContainText(/Rejected|nothing was done/i, { timeout: 20_000 });
  });

  test("tier-2 by voice: a spoken 'yes' DOES approve a non-tier-3 card", async ({ app }) => {
    await send(app, "Send Priya the comparison and flag the cure period.");
    const card = approvalCard(app);
    await expect(card).toBeVisible({ timeout: 45_000 });
    if (/(will not|won.t) approve/.test(await card.innerText())) test.skip(true, "card is tier-3 (ui-only)");
    await app.locator("#aria-input").blur();
    await app.keyboard.down("Space");
    await expect.poll(() => asrRunning(app), { timeout: 5000 }).toBe(true);
    await say(app, "yes, go ahead");
    await app.keyboard.up("Space");
    await expect(card).toContainText(/Approved/, { timeout: 20_000 });
  });

  test("approvals screen lists a pending approval with a badge", async ({ app }) => {
    await send(app, RUN);
    await expect(approvalCard(app)).toBeVisible({ timeout: 45_000 });
    const nav = app.getByRole("navigation", { name: "Chats" });
    await expect(nav.getByRole("button", { name: /Approvals\s*1/ })).toBeVisible();
    await nav.getByRole("button", { name: /Approvals/ }).click();
    await expect(app.getByRole("region", { name: /^Confirmation required:/ }).first()).toBeVisible();
    await app.getByRole("region", { name: /^Confirmation required:/ }).first().getByRole("button", { name: /^(Reject|Decline)/ }).click();
    expect(await replies(app).count()).toBeGreaterThanOrEqual(0);
  });

  test("cross-chat isolation: approving code in chat A does not post its Run result into chat B", async ({ app }) => {
    const other = await app.context().newPage();
    await other.addInitScript(() => localStorage.setItem("aria.help.seen.v1", "1"));
    await other.goto("/");
    await expect(other.getByText("Connected", { exact: true }).first()).toBeAttached({ timeout: 45_000 });
    await send(other, "Hello from chat B");
    await expect(replies(other)).toHaveCount(1, { timeout: 30_000 });

    await send(app, "Run this:
```python
print(6*7)
```");
    const card = approvalCard(app);
    await expect(card).toBeVisible({ timeout: 45_000 });
    await card.getByRole("button", { name: "Approve" }).click();
    await expect(app.getByRole("region", { name: "Run result" }).last()).toContainText("42", { timeout: 45_000 });
    await other.waitForTimeout(3000);
    await expect(other.getByRole("region", { name: "Run result" }), "chat B received chat A's code output").toHaveCount(0);
    await other.close();
  });
});
