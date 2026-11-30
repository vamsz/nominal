import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Every screen the three feature branches added opens without crashing, on real recordings: maritime (CTD, side-scan
// sonar, NMEA 2000), defense ops tabs, autonomy studio, analyst sessions. Errors in the browser console fail it.
test("new apps: every page and tab renders on real data", async ({ page }) => {
  test.setTimeout(300_000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource|cesium/i.test(m.text())) errors.push(m.text()); });
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E new apps ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  const input = page.locator('input[type="file"]').first();
  for (const f of ["seabird_sta0860.cnv", "sonar_rtsys_001.xtf", "n2k_susteranna2020.n2k", "px4_v6x_hexa_flight.ulg"]) {
    await input.setInputFiles(path.join(REAL, f));
    await expect(page.locator("tr", { hasText: f.split(".")[0] }).locator(".status-ready")).toBeVisible({ timeout: 120_000 });
  }
  const noCrash = async (where: string) => {
    await page.waitForTimeout(1200);
    await expect(page.locator(".guard"), where).toHaveCount(0);
  };
  for (const tab of ["test-cards", "fracas", "calibration", "hil", "autonomy"]) {
    await page.goto(`/#/programs/${prog.id}/${tab}`);
    await noCrash(`program tab ${tab}`);
  }
  for (const p of ["maritime", "autonomy"]) {
    await page.goto(`/#/${p}`);
    await noCrash(`page ${p}`);
  }
  const runs = await api<{ id: string; name: string }[]>(page, `/programs/${prog.id}/runs`);
  for (const r of runs) {
    await page.goto(`/#/runs/${r.id}`);
    const maritime = page.getByRole("tab", { name: "Maritime" });
    if (r.name.startsWith("px4")) { await expect(maritime).toHaveCount(0); continue; } // a drone flight is not a sea trial
    await maritime.click();
    await noCrash(`maritime tab on ${r.name}`);
    if (r.name.startsWith("sonar")) await expect(page.locator(".sonar-canvas")).toBeVisible();
  }
  await page.getByRole("button", { name: /Ask AI/i }).click();
  await noCrash("analyst");
  expect(errors, errors.join("\n")).toEqual([]);
});
