import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const TS = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/stanag4609_day_flight.ts");

// STANAG 4609: a real UAS transport stream → MISB 0601 metadata plots + platform on the map with the sensor's line
// of sight to the frame centre + the H.264 video (remuxed, not re-encoded) playing on the run clock.
test("stanag 4609: KLV metadata, sensor footprint on the map, playable video", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E stanag ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator('input[type="file"][accept*=".ts"]').setInputFiles({ name: "Day Flight.mpg", mimeType: "video/mp2t", buffer: fs.readFileSync(TS) });
  const row = page.locator("tr", { hasText: "Day Flight" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 120_000 });
  await row.click();
  const video = page.locator(".video-panel video");
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
  await expect(page.locator(".map")).toHaveAttribute("data-footprints", "1");
  await expect(page.locator(".map-card")).toContainText("sensor footprint");
  await page.waitForTimeout(2500);
  await shot(page, "stanag");
});
