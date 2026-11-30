import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, expectNoHorizontalScroll, login, shot } from "./helpers";

const REAL_LOG = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/sample.ulg");

// Real PX4 log → Flight Review-style report → replayed as a live feed (live agent + WebSocket) → live push feed.
test("flight report + live ops: replay a real flight live, push feed, stop & save", async ({ page }) => {
  test.setTimeout(180_000);
  await login(page);
  const name = `E2E live ${Date.now().toString(36)}`;
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator('input[type="file"][accept*=".ulg"]').setInputFiles(REAL_LOG);
  const row = page.locator("tr", { hasText: "sample.ulg" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 60_000 });

  // Summary first: headline numbers + what to look at (the real log's "no barometer found" error)
  await row.click();
  await expect(page.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator(".tile", { hasText: "Duration" })).toBeVisible();
  await expect(page.locator(".tile", { hasText: "Vehicle messages" })).toContainText("error");
  await expect(page.locator(".look")).toContainText("no barometer found");
  await shot(page, "run-summary");

  // workbook tabs per group. Attitude: estimate vs setpoint, like PX4 Flight Review
  await page.getByRole("tab", { name: "Attitude & control" }).click();
  const roll = page.locator(".ts-chart", { hasText: "Roll angle" });
  await expect(roll.locator("canvas")).toBeVisible();
  await expect(roll.locator(".ts-legend")).toContainText("Roll estimated");
  await expect(roll.locator(".ts-legend")).toContainText("Roll setpoint");
  await expect(roll.locator(".u-axis").first()).toBeVisible(); // wall-clock axis, Nominal style
  await page.getByRole("tab", { name: "Sensors" }).click();
  await expect(page.locator(".ts-chart", { hasText: "Raw acceleration" })).toBeVisible();
  // Nominal-style overview chart: several rows on one time axis, hover tooltip
  await page.getByRole("tab", { name: "Overview" }).click();
  const ts = page.locator(".ts-chart", { hasText: "Time series chart" });
  await expect(ts.locator(".ts-rowplot")).not.toHaveCount(1);
  await expect(ts.locator(".ts-legend")).toContainText("Row 2");
  await ts.locator(".u-over").first().hover({ position: { x: 200, y: 40 } });
  await expect(ts.locator(".ts-tip").first()).toBeVisible();
  // "+ Add channel" adds a row to the Channels chart
  await page.getByRole("tab", { name: "Channels", exact: true }).click();
  const before = await page.locator(".ts-rowplot").count();
  await page.getByLabel("Add channel").fill("vehicle_attitude.roll_deg");
  await expect(page.locator(".ts-rowplot")).toHaveCount(before + 1);
  await expectNoHorizontalScroll(page);
  await shot(page, "flight-report");
  await page.getByRole("tab", { name: "Channels" }).click();
  await expect(page.locator(".chan-list")).toBeVisible();

  // Replay it as a live feed from the Live page
  await page.goto("/#/live");
  await page.getByLabel("Program", { exact: true }).selectOption({ label: name });
  await page.getByLabel("Source").selectOption("replay");
  const [src] = await api<{ id: string }[]>(page, `/programs/${prog.id}/runs`);
  await page.getByLabel("Run to replay").selectOption(src.id);
  await page.getByLabel("Speed").selectOption("2");
  await page.getByPlaceholder(/Name \(optional\)/).fill("Bench replay");
  await page.getByRole("button", { name: "Start feed" }).click();
  await expect(page).toHaveURL(/#\/live\/[0-9a-f-]+$/);
  await expect(page.getByText("streaming")).toBeVisible({ timeout: 20_000 });
  await page.locator(".plot-group-head", { hasText: /Motion plots|All plots/ }).click(); // expand beyond Motion
  const livePanel = page.locator(".ts-chart", { hasText: "Roll angle" });
  await expect(livePanel.locator("canvas")).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(".live-val").filter({ hasText: /\d/ }).first()).toBeVisible({ timeout: 30_000 }); // values ticking
  await expectNoHorizontalScroll(page);
  await shot(page, "live-view");
  const liveId = page.url().split("/live/")[1];

  // The operations dashboard shows the feed with a headline value
  await page.goto("/#/live");
  const card = page.locator(".feed", { hasText: "Bench replay" });
  await expect(card).toBeVisible();
  await expect(card.locator(".big")).toBeVisible({ timeout: 20_000 });
  await expectNoHorizontalScroll(page);

  // HTTP push feed: instructions for curl / Telegraf / SDK appear
  await page.getByLabel("Source").selectOption("push");
  await page.getByPlaceholder(/Name \(optional\)/).fill("Thrust stand push");
  await page.getByRole("button", { name: "Start feed" }).click();
  await expect(page.locator(".push-help")).toContainText("outputs.http");
  await shot(page, "live-dashboard");

  // Stop & save: the live session becomes an ordinary run
  await page.goto(`/#/live/${liveId}`);
  await page.getByRole("button", { name: /Stop & save run/ }).click();
  await expect(page).toHaveURL(new RegExp(`#/runs/${liveId}`));
  await expect(page.locator(".ts-chart").first()).toBeVisible({ timeout: 30_000 });
  const feeds = await api<{ feeds: { id: string; status: string; name: string }[] }>(page, "/live");
  expect(feeds.feeds.find((f) => f.id === liveId)?.status).toBe("ready");
  for (const f of feeds.feeds.filter((x) => x.status === "live" && x.name === "Thrust stand push")) {
    await api(page, `/live/${f.id}/stop`, { method: "POST" });
  }
});
