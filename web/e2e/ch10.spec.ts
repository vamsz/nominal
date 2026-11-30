import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Real IRIG 106 Chapter 10 recording (KC-135 ops check, Heim D200): ARINC 429 air data decoded with the standard
// label set, TMATS shown, a program ICD imported → re-parse → named 1553 parameter.
test("chapter 10: KC-135 air data, TMATS, ICD import + re-parse", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E ch10 ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator('input[type="file"][accept*=".ch10"]').setInputFiles(path.join(REAL, "ch10_kc135_d200_opscheck.c10"));
  const row = page.locator("tr", { hasText: "ch10_kc135_d200_opscheck" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 90_000 });
  await row.click();

  await expect(page.locator(".ts-chart").first()).toContainText("Altitude (ARINC 429)");
  await expect(page.locator(".ts-legend").first()).toContainText("Pressure altitude");
  await expect(page.getByRole("tab", { name: "Static fire" })).toHaveCount(0); // "kn" is knots, not kilonewtons
  await shot(page, "ch10-overview");
  await page.getByRole("tab", { name: "Details" }).click();
  await expect(page.locator(".tmats")).toContainText("PN:D200-KC135OPSCK;");
  const runId = page.url().split("/runs/")[1];

  await page.goto(`/#/programs/${prog.id}/icds`);
  await expect(page.locator(".wb-panel", { hasText: "ARINC 429 standard labels" })).toContainText("pressure_altitude");
  await page.getByLabel("ICD name").fill("KC-135 bus A (ops check)");
  await page.getByLabel("ICD CSV").setInputFiles({ name: "icd.csv", mimeType: "text/csv",
    buffer: Buffer.from("type,name,unit,rt,tr,sa,word,encoding,scale\n1553,first_data_word,count,2,R,1,1,unsigned,1\n") });
  await page.getByRole("button", { name: "Import" }).click();
  await expect(page.locator(".wb-panel", { hasText: "Program ICDs" })).toContainText("KC-135 bus A (ops check)");

  await api(page, `/runs/${runId}/reparse`, { method: "POST" });
  await expect.poll(async () => (await api<{ status: string; channels: { name: string }[] }>(page, `/runs/${runId}`))
    .channels.some((c) => c.name === "1553.RT02R.SA01.first_data_word"), { timeout: 60_000 }).toBe(true);
});
