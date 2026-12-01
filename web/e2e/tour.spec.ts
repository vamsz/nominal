import { test } from "@playwright/test";

import { expectNoHorizontalScroll, login, shot } from "./helpers";

// Visual tour: screenshots of every main screen at 1440×900 (and a narrow laptop width) for design review.
test("visual tour of every screen", async ({ page }) => {
  await login(page);
  const pages: [string, string][] = [["home", "/#/"], ["programs", "/#/programs"], ["assets", "/#/assets"]];
  for (const [name, url] of pages) {
    await page.goto(url);
    await shot(page, name);
    await expectNoHorizontalScroll(page);
  }
  await page.goto("/#/programs");
  const first = page.locator("a.tile").first();
  if (await first.count()) {
    await first.click();
    const base = page.url().replace(/\/(runs)?$/, "");
    for (const tab of ["runs", "plans", "findings", "analysis", "connections", "members"]) {
      await page.goto(`${base}/${tab}`);
      await page.locator(`.subtabs a.on[href$="/${tab}"]`).waitFor();
      await shot(page, `program-${tab}`);
      await expectNoHorizontalScroll(page);
    }
    await page.locator(".tabs a[href$='/runs']").click();
    const run = page.locator("tr.clickable").first();
    if (await run.count()) {
      await run.click();
      await page.locator(".uplot").first().waitFor();
      await shot(page, "run");
      await expectNoHorizontalScroll(page);
    }
  }
  await page.setViewportSize({ width: 1180, height: 800 });
  await page.goto("/#/");
  await shot(page, "home-narrow");
  await expectNoHorizontalScroll(page);
});
