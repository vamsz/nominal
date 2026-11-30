import { expect, test } from "@playwright/test";

import { login, shot } from "./helpers";

// Settings → Appearance: dark / light / system, remembered across reloads, every screen follows.
test("settings menu: appearance switches theme and is remembered", async ({ page }) => {
  await login(page);
  const html = page.locator("html");
  await expect(html).toHaveAttribute("data-theme", "light");
  await page.getByRole("button", { name: "Settings and profile" }).click();
  await expect(page.getByRole("menu")).toContainText("Appearance");
  await page.getByRole("radio", { name: "Dark" }).click();
  await expect(html).toHaveAttribute("data-theme", "dark");
  const bg = await page.evaluate(() => getComputedStyle(document.querySelector(".appbar")!).backgroundColor);
  expect(bg).not.toBe("rgb(255, 255, 255)"); // panels really went dark
  await page.reload();
  await expect(page.locator("nav").getByRole("link", { name: "Programs" })).toBeVisible();
  await expect(html).toHaveAttribute("data-theme", "dark"); // remembered
  await shot(page, "theme-dark");
  await page.getByRole("button", { name: "Settings and profile" }).click();
  await page.getByRole("radio", { name: "Light" }).click();
  await expect(html).toHaveAttribute("data-theme", "light");
});
