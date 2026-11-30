import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Mission replay on real recordings: the Pixhawk 6X hexa flight (map rides with the vehicle as the timeline plays)
// and a GoPro clip (video beside the map, same clock).
test("mission replay: map follows playback, video + signals on one timeline", async ({ page }) => {
  test.setTimeout(240_000);
  await page.setViewportSize({ width: 1600, height: 1100 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E replay ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  const input = page.locator('input[type="file"][accept*=".ulg"]');
  await input.setInputFiles(path.join(REAL, "px4_v6x_hexa_flight.ulg"));
  await expect(page.locator("tr", { hasText: "px4_v6x_hexa_flight" }).locator(".status-ready")).toBeVisible({ timeout: 90_000 });
  await input.setInputFiles(path.join(REAL, "gopro_hero6_gps.mp4"));
  await expect(page.locator("tr", { hasText: "gopro_hero6_gps" }).locator(".status-ready")).toBeVisible({ timeout: 90_000 });

  await page.locator("tr", { hasText: "px4_v6x_hexa_flight" }).click();
  await page.getByRole("tab", { name: "Replay" }).click();
  await expect(page.locator(".replay-grid .map")).toHaveAttribute("data-tracks", "1", { timeout: 30_000 });
  await expect(page.locator(".replay-grid")).toContainText("Value table");
  await expect(page.locator(".ts-chart", { hasText: "Key signals" })).toBeVisible();
  const clock = page.locator(".wb-clock");
  const before = await clock.textContent();
  await page.getByRole("button", { name: "Play" }).click();
  await page.waitForTimeout(2000);
  await page.getByRole("button", { name: "Pause" }).click();
  expect(await clock.textContent()).not.toBe(before); // the whole replay moved on the one clock
  await page.waitForTimeout(1200);
  await shot(page, "replay-hexa");

  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator("tr", { hasText: "gopro_hero6_gps" }).click();
  await page.getByRole("tab", { name: "Replay" }).click();
  await expect(page.locator(".replay-side .video-panel video")).toBeVisible();
  const video = page.locator(".replay-side video");
  await page.getByRole("button", { name: "Play" }).click();
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime), { timeout: 15_000 }).toBeGreaterThan(0.5);
  await page.getByRole("button", { name: "Pause" }).click();
  await shot(page, "replay-gopro");
});
