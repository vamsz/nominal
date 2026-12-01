import { expect, test } from "@playwright/test";

import { login, shot } from "./helpers";

// First sign-in asks "What are you testing?"; the choice hides other sectors' apps and is switchable in the top bar.
test("sector: first sign-in picker, each sector shows only its apps, switch from the top bar", async ({ page }) => {
  await login(page, undefined, undefined, null);
  const picker = page.getByRole("dialog", { name: "Choose your sector" });
  await expect(picker).toContainText("What are you testing?");
  await shot(page, "sector-picker");
  const rail = page.locator("nav").first();
  const sea = rail.getByRole("link", { name: "Sea & Maritime" });
  const autonomy = rail.getByRole("link", { name: "Autonomy" });

  await picker.getByRole("button", { name: /^Maritime/ }).click();
  await expect(picker).toBeHidden();
  await expect(sea).toBeVisible();
  await expect(autonomy).toBeVisible();
  await page.goto("/#/connect");
  await expect(page.locator("[data-app=opencpn]")).toBeVisible();
  await expect(page.locator("[data-app=qgc]")).toBeVisible(); // ArduSub / Rover ground stations
  await expect(page.locator("[data-app=adsb]")).toHaveCount(0);

  const sw = page.getByRole("combobox", { name: "Sector" });
  await sw.selectOption("space");
  await expect(sea).toHaveCount(0);
  await expect(autonomy).toHaveCount(0);
  await expect(page.locator("[data-app=opencpn]")).toHaveCount(0);
  await expect(page.locator("[data-app=adsb]")).toBeVisible();
  await page.goto("/#/import");
  await expect(page.locator(".dropzone")).toContainText("RASP .eng");

  await sw.selectOption("defense");
  await expect(sea).toHaveCount(0);
  await expect(autonomy).toBeVisible();
  await expect(page.locator(".dropzone")).toContainText("STANAG 4609");
  await page.reload();
  await expect(sw).toHaveValue("defense"); // remembered, no picker again
  await expect(picker).toHaveCount(0);

  await sw.selectOption("all");
  await expect(sea).toBeVisible();
  await expect(autonomy).toBeVisible();
});
