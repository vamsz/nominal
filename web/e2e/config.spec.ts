import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, expectNoHorizontalScroll, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Config Tracker: two real PX4 boards → identity + parameter diff ("what changed?") on the run page.
test("config tracker: hardware, firmware and parameter diff between two real logs", async ({ page }) => {
  test.setTimeout(120_000);
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E config ${Date.now().toString(36)}` } });
  const token = await page.evaluate(() => JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find((k) => k.startsWith("oidc.user:"))!)!).access_token);
  const ids: string[] = [];
  for (const f of ["sample.ulg", "sample_appended_multiple.ulg"]) {
    const r = await page.request.post(`/api/programs/${prog.id}/runs`, { headers: { authorization: `Bearer ${token}` },
      multipart: { file: { name: f, mimeType: "application/octet-stream", buffer: fs.readFileSync(`${REAL}/${f}`) } } });
    ids.push((await r.json()).id);
  }
  for (const id of ids) await expect.poll(async () => (await api<{ status: string }>(page, `/runs/${id}`)).status, { timeout: 60_000 }).toBe("ready");

  await page.goto(`/#/runs/${ids[0]}`);
  await page.getByRole("tab", { name: "Config" }).click();
  const panel = page.locator(".config");
  await expect(panel).toContainText("AUAV_X21");
  await expect(panel).toContainText("Changed during this run");  // 6 real in-flight parameter changes
  await panel.getByLabel("Compare configuration with").selectOption(ids[1]);
  await expect(panel).toContainText("parameters differ");
  await expect(panel).toContainText("65 only here · 322 only there");
  await expect(panel.locator("tr", { hasText: "PX4FMU_V4PRO" })).toBeVisible();  // identity: hardware differs
  await panel.getByPlaceholder(/Filter .* changed parameters/).fill("BAT");
  await expect(panel.locator(".cfg-scroll tbody tr").first()).toContainText("BAT");
  await panel.scrollIntoViewIfNeeded();
  await expectNoHorizontalScroll(page);
  await shot(page, "config");
});
