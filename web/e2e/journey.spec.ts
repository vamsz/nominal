import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, expectNoHorizontalScroll, login } from "./helpers";

const REAL_LOG = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/sample.ulg"); // genuine PX4 log (AUAV-X2.1)

// A test engineer's full day, through the real UI: real Keycloak, real API, real worker, real flight log.
test("engineer journey: program → real upload → plot → limits → finding → API key → search → AI", async ({ page }) => {
  await login(page);
  await expectNoHorizontalScroll(page);

  // 1. create a program
  const name = `E2E bench ${Date.now().toString(36)}`;
  await page.goto("/#/programs");
  await page.getByPlaceholder(/Program name/).fill(name);
  await page.getByRole("button", { name: "Create program" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  const programId = page.url().split("/programs/")[1].split("/")[0];

  // 2. upload a real flight log through the UI and wait for the worker
  await page.locator('input[type="file"][accept*=".ulg"]').setInputFiles(REAL_LOG);
  const row = page.locator("tr", { hasText: "sample.ulg" });
  await expect(row.locator(".status-ready")).toBeVisible({ timeout: 60_000 });
  await expectNoHorizontalScroll(page);

  // 3. open the run: chart renders, vehicle info + logged events from the real file
  await row.click();
  await expect(page.locator(".uplot canvas").first()).toBeVisible();
  await expect(page.locator(".logs", { hasText: "no barometer found" })).toBeVisible();  // Logs panel (overview)
  await page.getByRole("tab", { name: "Details" }).click();
  await expect(page.locator(".chip", { hasText: "AUAV_X21" }).first()).toBeVisible();
  await expectNoHorizontalScroll(page);
  const runId = page.url().split("/runs/")[1].split("?")[0];

  // 4. test plan with a real-world limit → automatic verdict on the existing run
  await page.goto(`/#/programs/${programId}/plans`);
  await page.getByPlaceholder(/Plan name/).fill("IMU bench");
  await page.getByRole("button", { name: "Create plan" }).click();
  await expect(page.getByRole("heading", { name: "IMU bench" })).toBeVisible();
  await page.getByPlaceholder("TP-01").fill("TP-STILL");
  await page.getByPlaceholder(/Title, e.g. Hover/).fill("Stationary accel Z within ±0.5 m/s² of 1 g");
  await page.getByPlaceholder("Channel (from latest run)").fill("sensor_combined.accelerometer_m_s2[2]");
  await page.locator(".limits-edit select").first().selectOption("range");
  await page.getByPlaceholder("low").fill("-10.31");
  await page.getByPlaceholder("high").fill("-9.31");
  await page.getByRole("button", { name: "Add test point" }).click();
  // a linked test point judges only runs that execute it: not linked yet → no verdict, then Link → judged
  const link = page.locator("td.verdict.v-not_linked").getByRole("button", { name: "Link" }).first();
  await expect(link).toBeVisible({ timeout: 30_000 });
  await link.click();
  await expect(page.locator("td.verdict.v-fail").first()).toBeVisible({ timeout: 60_000 }); // handled vehicle → FAIL
  await expectNoHorizontalScroll(page);

  // 5. raise a finding from the failed check on the run page
  await page.goto(`/#/runs/${runId}`);
  await page.getByRole("tab", { name: "Checks & events" }).click();
  const failed = page.locator("tr", { hasText: "TP-STILL" });
  await expect(failed.locator(".verdict-pill.v-fail")).toBeVisible({ timeout: 30_000 });
  const created = page.waitForResponse((r) => r.url().includes("/findings") && r.request().method() === "POST");
  await failed.getByRole("button", { name: "Raise finding" }).click();
  expect((await created).status()).toBe(201);
  await page.goto(`/#/programs/${programId}/findings`);
  await expect(page.locator("td", { hasText: "TP-STILL" }).first()).toBeVisible();

  // 6. connections: API key from the UI, then an external client uses it
  await page.goto(`/#/programs/${programId}/connections`);
  await page.getByPlaceholder(/thrust-stand-B/).fill("e2e-rig");
  await page.getByRole("button", { name: "Create key" }).click();
  const token = (await page.locator("code.secret").first().textContent())!.trim();
  expect(token).toMatch(/^rlk_[0-9a-f]{8}_/);
  const ext = await page.request.get("/api/programs", { headers: { authorization: `Bearer ${token}` } });
  expect(ext.status()).toBe(200);
  expect((await ext.json()).map((p: { id: string }) => p.id)).toEqual([programId]); // scoped to this program
  await expectNoHorizontalScroll(page);

  // 7. global search finds a channel; AI analyst panel opens with model status
  await page.keyboard.press("Control+k");
  await page.getByPlaceholder(/Search runs, channels/).fill("accelerometer_m_s2");
  await expect(page.locator(".palette-item", { hasText: "accelerometer_m_s2" }).first()).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /Ask AI/ }).click();
  await expect(page.locator(".analyst")).toBeVisible();

  // API sanity for what the UI showed
  const checks = await api<{ passed: boolean | null }[]>(page, `/runs/${runId}/checks`);
  expect(checks.some((c) => c.passed === false)).toBeTruthy();
});
