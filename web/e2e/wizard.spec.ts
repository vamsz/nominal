import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");
// SNU HANARO's own load-cell calibration for this firing (config.xlsx): N per amplifier volt
const N_PER_V = ((1000 / (1 + 49400 / 200.4)) / 3 / 11.94) * (500 * 9.80665);

// Real static-fire DAQ exports nobody's reader understands: the Mapping Wizard maps them once, saves a lab template.
test("mapping wizard: transposed load-cell log + ';' pressure logger → calibrated channels + lab template", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 950 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E wizard ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  const input = page.locator('input[type="file"][accept*=".csv"]');

  await input.setInputFiles(path.join(REAL, "hanaro_knsb_250220_thrust_raw.csv"));
  const wiz = page.getByRole("dialog", { name: "Mapping wizard" });
  await expect(wiz).toContainText("one signal per line (transposed)");
  await wiz.getByLabel("Name for row 2").fill("Thrust");
  await wiz.getByLabel("Unit for row 2").fill("N");
  await wiz.getByLabel("Scale for row 2").fill(String(N_PER_V));
  await wiz.getByLabel("Template name").fill("HANARO load cell");
  await shot(page, "wizard-thrust");
  await wiz.getByRole("button", { name: "Import 1 channel" }).click();
  const thrust = page.locator("tr", { hasText: "hanaro_knsb_250220_thrust_raw" });
  await expect(thrust.locator(".status-ready")).toBeVisible({ timeout: 90_000 });

  await input.setInputFiles(path.join(REAL, "hanaro_knsb_250220_pressure_raw.csv"));
  await expect(wiz).toContainText("semicolon-separated");
  await wiz.getByLabel("Logger clock zone").selectOption("540"); // Korean local time
  await wiz.getByLabel("Import Battery Level (%)").uncheck();
  await wiz.getByLabel("Name for 5600 Pressure (Bar)").fill("Chamber pressure");
  await wiz.getByLabel("Template name").fill("HANARO pressure logger");
  await wiz.getByRole("button", { name: "Import 2 channels" }).click();
  const press = page.locator("tr", { hasText: "hanaro_knsb_250220_pressure_raw" });
  await expect(press.locator(".status-ready")).toBeVisible({ timeout: 90_000 });

  const tpls = await api<{ name: string }[]>(page, `/programs/${prog.id}/csv-templates`);
  expect(tpls.map((t) => t.name).sort()).toEqual(["HANARO load cell", "HANARO pressure logger"]);
  await thrust.click();
  await expect(page.locator(".wb-chans")).toContainText("Thrust");
});
