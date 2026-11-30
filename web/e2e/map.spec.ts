import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, expectNoHorizontalScroll, login, shot } from "./helpers";

const HEXA = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/px4_v6x_hexa_flight.ulg");

// Real Pixhawk 6X hexa flight → 3D track on the run page, synced to plots → same flight replayed live on the ops map.
// Air-gapped: the page must not contact any host but our own (no CDN, no Cesium ion, no tile servers).
test("map: real flight track, plot-synced, live ops map, fully offline", async ({ page }) => {
  test.setTimeout(180_000);
  const external: string[] = [];
  page.on("request", (r) => {
    const host = new URL(r.url()).hostname;
    if (!["localhost", "127.0.0.1"].includes(host) && !r.url().startsWith("data:") && !r.url().startsWith("blob:")) external.push(r.url());
  });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E map ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator('input[type="file"][accept*=".ulg"]').setInputFiles(HEXA);
  const row = page.locator("tr", { hasText: "px4_v6x_hexa_flight.ulg" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 90_000 });
  await row.click();

  const map = page.locator(".map-card .map");
  await expect(map).toHaveAttribute("data-tracks", "1", { timeout: 30_000 });
  await expect(map.locator("canvas")).toBeVisible();
  await expect(page.locator(".map-card")).toContainText("vehicle");
  const alt = page.locator(".ts-chart", { hasText: "Altitude estimate" }).locator(".u-over").first();
  await alt.hover({ position: { x: 300, y: 40 } }); // plot cursor → map marker
  await page.waitForTimeout(1500); // let the globe imagery settle before the screenshot
  await expectNoHorizontalScroll(page);
  await shot(page, "map-run");
  const runId = page.url().split("/runs/")[1].split("?")[0];

  // same real flight, replayed live at 2x: the operations map shows it moving
  const feed = await api<{ id: string }>(page, `/programs/${prog.id}/live`, { method: "POST", data: { kind: "replay", source_run_id: runId, speed: 2, name: "Hexa replay" } });
  await page.goto("/#/live");
  await expect(page.locator(".map-card .map")).toHaveAttribute("data-tracks", /[1-9]/, { timeout: 60_000 });
  await page.waitForTimeout(1500);
  await shot(page, "map-live-ops");

  // AI watch: the live agent reports what changed (climb/transit of the real flight) on the feed's live view
  await page.goto(`/#/live/${feed.id}`);
  await expect(page.locator(".watch-box")).toContainText(/rose|fell|stopped reporting/, { timeout: 60_000 });
  await expect(page.getByRole("button", { name: /Ask AI what changed/ })).toBeVisible();
  await shot(page, "live-watch");
  await api(page, `/live/${feed.id}/stop`, { method: "POST" });

  expect(external, "air-gapped: no external requests").toEqual([]);
});
