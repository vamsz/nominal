import { expect, test } from "@playwright/test";

import { login, shot } from "./helpers";

// Regression: asking the AI analyst must never blank the app (newer Chrome's scrollIntoView returns a Promise,
// which an effect returned to React as its "cleanup"). Works whether the local model is online or not.
test("ask AI: question gets an answer or a clear message, app stays rendered", async ({ page }) => {
  test.setTimeout(180_000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await login(page);
  await page.goto("/#/programs");
  await page.getByRole("button", { name: /Ask AI/ }).click();
  await page.getByRole("tab", { name: "Chat" }).click();
  await page.locator(".suggest").first().click();
  await expect(page.locator(".turn.user")).toBeVisible();
  const answer = page.locator(".turn.assistant:not(.muted)").first(); // the reply, not the "Analyzing…" placeholder
  await expect(answer).toBeVisible({ timeout: 150_000 }); // answer or ⚠ message
  const [body, input] = [await page.locator(".analyst-body").boundingBox(), await page.locator(".analyst-input").boundingBox()];
  expect(body!.height).toBeGreaterThan(input!.height * 3); // the conversation gets the room, not the input box
  await expect(page.locator("nav").getByRole("link", { name: "Programs" })).toBeVisible(); // shell still there
  expect(errors).toEqual([]);
});

// Ask AI > Problems: what the AI found in recent runs, with no question and no model needed.
test("ask AI problems: findings listed without a prompt", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await login(page);
  await page.goto("/#/programs");
  await page.getByRole("button", { name: /Ask AI/ }).click();
  await expect(page.getByRole("tab", { name: "Problems" })).toHaveAttribute("aria-selected", "true");
  await page.getByLabel("Time window").selectOption("744");
  await expect(page.getByText(/runs checked/)).toBeVisible();
  // every unjudged finding can be judged (clicking would teach the engine; the API test covers that)
  await expect(page.getByRole("button", { name: "✓ Real fault" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "✗ Normal" }).first()).toBeVisible();
  await shot(page, "ask-ai-problems");
  expect(errors).toEqual([]);
});
