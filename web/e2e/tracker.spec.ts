import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Program Tracker on the real Kenworth T660 drive: progress computed from real check results, a milestone gated on
// the test plan, an overdue milestone, a risk on the 5 × 5 matrix.
test("program tracker: real progress, milestones, risks", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 1100 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E tracker ${Date.now().toString(36)}` } });
  const plan = await api<{ id: string }>(page, `/programs/${prog.id}/test-plans`, { method: "POST", data: { name: "Yard trials" } });
  const tp = await api<{ id: string }>(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program",
    code: "TP-RPM", title: "Engine speed", limits: [{ channel: "EEC1.EngineSpeed", kind: "max", hi: 2100 }] } });
  await api(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program",
    code: "TP-SPD", title: "Yard speed", limits: [{ channel: "CCVS1.WheelBasedVehicleSpeed", kind: "max", hi: 50 }] } });
  await api(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program", code: "TP-COLD", title: "Cold start" } });
  const token = await page.evaluate(() => JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find((k) => k.startsWith("oidc.user:"))!)!).access_token);
  const up = await page.request.post(`/api/programs/${prog.id}/runs`, { headers: { authorization: `Bearer ${token}` }, multipart: {
    file: { name: "kenworth_t660_drive.log", mimeType: "text/plain", buffer: fs.readFileSync(path.join(REAL, "kenworth_t660_drive.log")) },
    dbc: { name: "j1939_demo.dbc", mimeType: "text/plain", buffer: fs.readFileSync(path.join(REAL, "j1939_demo.dbc")) } } });
  const run = await up.json();
  await expect.poll(async () => (await api<{ status: string }>(page, `/runs/${run.id}`)).status, { timeout: 90_000 }).toBe("ready");
  await expect.poll(async () => (await api<{ progress: { points: { flown: number } } }>(page, `/programs/${prog.id}/tracker`)).progress.points.flown,
    { timeout: 60_000 }).toBe(2);
  await api(page, `/test-points/${tp.id}/close`, { method: "POST", data: { run_id: run.id, note: "peak within limit" } });

  await page.goto(`/#/programs/${prog.id}/tracker`);
  await expect(page.locator(".tile", { hasText: "Test points" })).toContainText("1 / 3");
  await expect(page.locator(".tile", { hasText: "Test points" })).toContainText("2 flown");
  const day = (d: number) => new Date(Date.now() + d * 86_400_000).toISOString().slice(0, 10);
  await page.getByLabel("Milestone name").fill("Yard trials complete");
  await page.getByLabel("Due date").fill(day(21));
  await page.getByLabel("Gate on test plan").selectOption({ label: "done when “Yard trials” closes" });
  await page.getByRole("button", { name: "Add milestone" }).click();
  await page.getByLabel("Milestone name").fill("Critical design review");
  await page.getByLabel("Due date").fill(day(-5));
  await page.getByRole("button", { name: "Add milestone" }).click();
  await expect(page.locator("tr", { hasText: "Critical design review" })).toContainText("Overdue");
  await expect(page.locator("tr", { hasText: "Yard trials complete" })).toContainText("1/3 closed");

  await page.getByLabel("Risk title").fill("Overspeed in the yard (TP-SPD fails on the real drive)");
  await page.getByLabel("Likelihood").selectOption("4");
  await page.getByLabel("Impact").selectOption("4");
  await page.getByLabel("Mitigation").fill("Governor setting review");
  await page.getByRole("button", { name: "Add risk" }).click();
  await expect(page.locator("tr", { hasText: "Overspeed in the yard" })).toContainText("4 × 4 = 16");
  await expect(page.locator(".tr-cell.hi").filter({ hasText: "1" })).toHaveCount(1);
  await expect(page.locator(".tile", { hasText: "Open risks" })).toContainText("1 high");
  await shot(page, "tracker");
});
