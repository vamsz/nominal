import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const HEXA = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/px4_v6x_hexa_flight.ulg");

// Share Portal: vendor program lead shares two channels of a real flight with a government lab (another org);
// the officer sees only that, exports are watermarked, the vendor sees every access, revoke cuts it off.
test("share portal: vendor → govt lab, watermark, access log, revoke", async ({ browser }) => {
  test.setTimeout(240_000);
  const vendor = await browser.newPage({ viewport: { width: 1500, height: 1000 } });
  await login(vendor);
  const tag = `TP-1 climb evidence ${Date.now().toString(36)}`; // this run's share, among any older ones
  const prog = await api<{ id: string }>(vendor, "/programs", { method: "POST", data: { name: `E2E share ${Date.now().toString(36)}` } });
  await vendor.goto(`/#/programs/${prog.id}/runs`);
  await vendor.locator('input[type="file"][accept*=".ulg"]').setInputFiles(HEXA);
  const row = vendor.locator("tr", { hasText: "px4_v6x_hexa_flight" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 90_000 });
  await row.click();

  await vendor.getByRole("button", { name: "Share", exact: true }).click();
  const dlg = vendor.getByRole("dialog", { name: "Share run" });
  await dlg.getByLabel("Share with").fill("govt-lab");
  await dlg.getByLabel("Note").fill(tag);
  for (const ch of ["vehicle_local_position.z", "vehicle_attitude.roll_deg"]) {
    await dlg.getByLabel("Search channels").fill(ch);
    await dlg.getByLabel(`Share ${ch}`, { exact: true }).check();
  }
  await dlg.getByRole("button", { name: "Share", exact: true }).click();
  await expect(dlg).toBeHidden();

  // the government officer: another org, external viewer
  const ctx = await browser.newContext({ viewport: { width: 1500, height: 1000 } });
  const govt = await ctx.newPage();
  await login(govt, "govt", "demo-govt");
  await govt.goto("/#/shared");
  await govt.locator("tr", { hasText: tag }).click();
  await expect(govt.locator(".ts-legend")).toContainText("vehicle_attitude.roll_deg");
  await expect(govt.locator(".ts-rowplot")).toHaveCount(2); // exactly what was ticked, nothing else
  await expect(govt.locator(".watermarked")).toHaveAttribute("data-watermark", /Shared to officer@govt-lab\.in \(govt-lab\)/);
  await shot(govt, "share-govt-view");
  const dl = govt.waitForEvent("download");
  await govt.getByRole("button", { name: "Export CSV (watermarked)" }).click();
  const file = await (await dl).path();
  expect(fs.readFileSync(file!, "utf-8").split("\n")[0]).toMatch(/^# CONTROLLED DATA · Shared to officer@govt-lab\.in/);
  await govt.goto(`/#/programs/${prog.id}/runs`); // no way into the vendor's program itself
  await expect(govt.getByText("Program not found")).toBeVisible();

  // vendor: access log + revoke
  await vendor.goto(`/#/programs/${prog.id}/shares`);
  const share = vendor.locator("tr", { hasText: tag });
  await share.click();
  await expect(vendor.locator("table")).toContainText("officer@govt-lab.in · share.export");
  vendor.once("dialog", (d) => d.accept());
  await share.getByRole("button", { name: "Revoke" }).click();
  await expect(share).toContainText("revoked");
  await govt.goto("/#/shared");
  await expect(govt.locator(".wb-panel", { hasText: "Active shares" })).toBeVisible();
  await expect(govt.locator("tr", { hasText: tag })).toHaveCount(0);
  await ctx.close();
});
