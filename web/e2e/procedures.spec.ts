import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, expectNoHorizontalScroll, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");

// Define a procedure in the UI, then conduct it on the real Kenworth T660 drive, marking steps at the plot cursor.
test("procedures: define, conduct on a real run at the plot cursor, steps on the timeline", async ({ page }) => {
  test.setTimeout(180_000);
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E proc ${Date.now().toString(36)}` } });
  const token = await page.evaluate(() => JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find((k) => k.startsWith("oidc.user:"))!)!).access_token);
  const up = await page.request.post(`/api/programs/${prog.id}/runs`, { headers: { authorization: `Bearer ${token}` }, multipart: {
    file: { name: "kenworth_t660_drive.log", mimeType: "text/plain", buffer: fs.readFileSync(`${REAL}/kenworth_t660_drive.log`) },
    dbc: { name: "j1939_demo.dbc", mimeType: "text/plain", buffer: fs.readFileSync(`${REAL}/j1939_demo.dbc`) } } });
  expect(up.status()).toBe(201);
  const run = await up.json();

  // define
  await page.goto(`/#/programs/${prog.id}/procedures`);
  await page.getByPlaceholder(/Name, e.g. Yard braking trial/).fill("Yard braking trial");
  await page.getByPlaceholder(/One step per line/).fill("Pull out of yard | ≤ 15 km/h\nAccelerate to 50 km/h | reach 50\nHard brake (ABS) | stable stop");
  await page.getByRole("button", { name: "Save procedure" }).click();
  await expect(page.locator(".proc summary", { hasText: "Yard braking trial" })).toBeVisible();

  // conduct on the recorded run
  await expect.poll(async () => (await api<{ status: string }>(page, `/runs/${run.id}`)).status, { timeout: 60_000 }).toBe("ready");
  await page.goto(`/#/runs/${run.id}`);
  await page.getByRole("tab", { name: "Checks & events" }).click();
  const panel = page.locator(".proc-panel");
  await panel.getByLabel("Procedure").selectOption({ label: "Yard braking trial" });
  await panel.getByRole("button", { name: "Start", exact: true }).click();
  const scrub = page.locator(".wb-scrub");  // the workbook timeline drives the procedure marks
  await expect(scrub).toBeVisible();
  const box = (await scrub.boundingBox())!;
  const markAt = async (frac: number) => scrub.click({ position: { x: box.width * frac, y: box.height / 2 } });
  const marks: [number, number, "pass" | "fail"][] = [[0.02, 0.1, "pass"], [0.1, 0.21, "fail"], [0.21, 0.24, "pass"]];
  for (const [a, b, res] of marks) {
    await markAt(a);
    await panel.getByRole("button", { name: "Start step" }).click();
    await expect(panel.locator(".step.now .step-actions")).toBeVisible();
    await markAt(b);
    await panel.locator(".step.now").getByRole("button", { name: res }).click();
    await page.waitForTimeout(300);
  }
  await panel.getByRole("button", { name: "Complete" }).click();
  await expect(panel).toContainText("Completed · 2 pass · 1 fail · 0 skip");
  await expect(page.locator(".event", { hasText: "step 2 FAIL: Accelerate to 50 km/h" })).toBeVisible();
  await expectNoHorizontalScroll(page);
  await shot(page, "procedure-run");

  const ex = await api<{ steps: { t0: number; t1: number; result: string }[] }[]>(page, `/runs/${run.id}/executions`);
  expect(ex[0].steps.map((s) => s.result)).toEqual(["pass", "fail", "pass"]);
  expect(ex[0].steps.every((s, i) => s.t1 >= s.t0 && (i === 0 || s.t0 >= ex[0].steps[i - 1].t0))).toBeTruthy();
});
