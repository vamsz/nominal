import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Video Sync on real GoPro recordings: the camera MP4 is a run (GPMF telemetry → plots + map) and its own video,
// frames follow the workbook cursor; a second real camera video is attached with an offset.
test("video sync: GoPro video + telemetry, frames follow the cursor, attach a camera with offset", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1600, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E video ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator('input[type="file"][accept*=".mp4"]').setInputFiles(path.join(REAL, "gopro_hero6_gps.mp4"));
  const row = page.locator("tr", { hasText: "gopro_hero6_gps" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 90_000 });
  await row.click();

  const panel = page.locator(".video-panel");
  await expect(panel).toContainText("gopro_hero6_gps.mp4");
  const video = panel.locator("video");
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
  expect(await video.evaluate((v: HTMLVideoElement) => v.duration)).toBeCloseTo(23.6, 0);

  // scrub the workbook timeline to ~60 %: the frame follows (offset 0: same clock as the telemetry)
  const scrub = page.getByRole("slider", { name: "Time cursor" });
  const box = (await scrub.boundingBox())!;
  await page.mouse.click(box.x + box.width * 0.6, box.y + box.height / 2);
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(10);
  await expect(page.locator(".map-card")).toContainText("vehicle"); // GPS track from the camera
  await shot(page, "video-sync");

  // attach a second real camera video, first frame 2 s into the run
  await page.getByRole("tab", { name: "Details" }).click();
  await page.locator("input[type=number]").first().fill("2");
  await page.getByLabel("Attach video").setInputFiles(path.join(REAL, "karma_drone.mp4"));
  await expect(page.getByText("karma_drone.mp4")).toBeVisible({ timeout: 30_000 });
  await page.getByRole("tab", { name: "Overview" }).click();
  await expect(page.locator(".video-panel")).toHaveCount(2);
});
