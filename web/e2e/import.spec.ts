import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, expectNoHorizontalScroll, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");
const file = (name: string, as = name) => ({ name: as, mimeType: "application/octet-stream", buffer: fs.readFileSync(`${REAL}/${name}`) });

// One drop of mixed real files: format from first bytes (no / odd extensions), DBC paired with the CAN log,
// asset detected from the Pixhawk's hardware ID, checks run, outcome shown per file.
test("import: mixed real files in one drop → formats, DBC pairing, asset auto-detect, checks", async ({ page }) => {
  test.setTimeout(180_000);
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E import ${Date.now().toString(36)}` } });
  const plan = await api<{ id: string }>(page, `/programs/${prog.id}/test-plans`, { method: "POST", data: { name: "Yard" } });
  await api(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program", code: "TP-SPD", title: "Yard speed",
    limits: [{ channel: "CCVS1.WheelBasedVehicleSpeed", kind: "max", hi: 50 }] } });
  await api(page, "/assets", { method: "POST", data: { name: `HX-6 ${Date.now().toString(36)}`, kind: "vehicle", serial: "00060000000038383431353351040022003e" } });

  await page.goto("/#/import");
  await page.getByLabel("Import into program").selectOption(prog.id);
  await page.locator('input[type="file"][multiple]:not([webkitdirectory])').setInputFiles([
    file("px4_v6x_hexa_flight.ulg", "flight_412"),            // no extension: ULog magic
    file("kenworth_t660_drive.log"), file("j1939_demo.dbc"),   // CAN log + its DBC in the same drop
    file("nmea_humminbird_m37.nmea", "fishfinder.log"),        // NMEA saved as .log: sniffed, no DBC needed
    file("sample_imu.csv"),
  ]);
  const row = (n: string) => page.locator(".queue tr", { hasText: n }).first();
  await expect(row("kenworth_t660_drive.log")).toContainText("+ j1939_demo.dbc");
  await expect(row("kenworth_t660_drive.log")).toContainText("1 of 1 checks failed", { timeout: 90_000 }); // real overspeed
  await expect(row("flight_412")).toContainText("ready", { timeout: 90_000 });
  await expect(row("fishfinder.log")).toContainText("ready", { timeout: 90_000 });
  await expect(row("sample_imu.csv")).toContainText("ready", { timeout: 90_000 });

  const recent = page.locator("table.queue").last();
  await expect(recent.locator("tr", { hasText: "flight_412" }).first()).toContainText("auto"); // asset from sys_uuid
  await expect(recent.locator("tr", { hasText: "fishfinder" }).first()).toContainText("nmea");
  await expectNoHorizontalScroll(page);
  await shot(page, "import");
});
