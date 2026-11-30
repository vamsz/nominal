import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, Page, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");
const N_PER_V = ((1000 / (1 + 49400 / 200.4)) / 3 / 11.94) * (500 * 9.80665); // HANARO's load-cell calibration

async function upload(page: Page, pid: string, file: string, mapping?: object) {
  const token = await page.evaluate(() => {
    const k = Object.keys(sessionStorage).find((x) => x.startsWith("oidc.user:"));
    return JSON.parse(sessionStorage.getItem(k!)!).access_token;
  });
  const res = await page.request.post(`/api/programs/${pid}/runs`, { headers: { authorization: `Bearer ${token}` }, multipart: {
    file: { name: file, mimeType: "text/plain", buffer: fs.readFileSync(path.join(REAL, file)) },
    ...(mapping ? { mapping: JSON.stringify(mapping) } : {}) } });
  expect(res.ok(), await res.text()).toBeTruthy();
  return (await res.json()).id as string;
}

// Static fire on real firings: HANARO's KNSB motor (load cell + separate pressure logger aligned at ignition) and two
// TMT stand tests of an AeroTech I284W for motor-to-motor compare.
test("static fire: metrics, aligned pressure, spectrum, report, motor-to-motor", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E static fire ${Date.now().toString(36)}` } });
  const thrust = await upload(page, prog.id, "hanaro_knsb_250220_thrust_raw.csv", { delimiter: ",", header: false, orientation: "rows",
    time_index: 0, time_format: "s", columns: [{ index: 1, name: "Thrust", unit: "N", scale: N_PER_V }] });
  await upload(page, prog.id, "hanaro_knsb_250220_pressure_raw.csv", { delimiter: ";", header: true, orientation: "columns",
    time_index: 0, time_format: "datetime", utc_offset_min: 540, columns: [{ index: 2, name: "Chamber pressure", unit: "bar" }] });
  for (const y of [1997, 1999]) await upload(page, prog.id, `tmt_aerotech_i284w_${y}.eng`);
  await expect.poll(async () => (await api<{ status: string }[]>(page, `/programs/${prog.id}/runs`)).every((r) => r.status === "ready"), { timeout: 90_000 }).toBe(true);

  await page.goto(`/#/runs/${thrust}`);
  await page.getByRole("tab", { name: "Static fire" }).click();
  await expect(page.locator(".tile", { hasText: "Motor class" })).toContainText("M");
  await expect(page.locator(".tile", { hasText: "Total impulse" })).toContainText(/64\d\d\.\d N·s/); // ≈ 6415 N·s
  await page.getByLabel("Pressure source").selectOption({ label: "hanaro_knsb_250220_pressure_raw" });
  await expect(page.locator(".tile", { hasText: "Peak chamber pressure" })).toContainText(/4\d\.\d\d bar/);
  await expect(page.locator(".ts-chart", { hasText: "Static fire" }).locator(".ts-legend")).toContainText("Row 2");
  await expect(page.locator(".ts-chart", { hasText: "Thrust spectrum" })).toBeVisible();
  await shot(page, "static-fire");
  const popup = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Static fire report" }).click();
  await expect((await popup).locator("h1")).toHaveText("Static fire report");

  const tmt = (await api<{ id: string; name: string }[]>(page, `/programs/${prog.id}/runs`)).find((r) => r.name === "tmt_aerotech_i284w_1997")!;
  await page.goto(`/#/runs/${tmt.id}`);
  await page.getByRole("tab", { name: "Static fire" }).click();
  await page.getByLabel("tmt_aerotech_i284w_1999").check();
  const cmp = page.locator(".wb-panel", { hasText: "Motor-to-motor compare" });
  await expect(cmp.locator("tbody tr")).toHaveCount(2);
  await expect(cmp.locator("tbody")).toContainText("I3"); // both firings are I-class ("83% I375", "85% I317")
  await shot(page, "static-fire-compare");
});
