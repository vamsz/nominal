import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const HEXA = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/px4_v6x_hexa_flight.ulg");
type Chan = { name: string; v_min: number; v_max: number };

// GSQR-style trial tracker on a real Pixhawk 6X hexa flight: requirement → test point (limits) → verdict on the real
// log → sign-off → evidence hash; matrix, CSV export and printable report.
test("requirements: GSQR matrix from a real flight, sign-off, export", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E GSQR ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/runs`);
  await page.locator('input[type="file"][accept*=".ulg"]').setInputFiles(HEXA);
  await expect(page.locator("tr", { hasText: "px4_v6x_hexa_flight" }).locator(".status-ready")).toBeVisible({ timeout: 90_000 });
  const [run] = await api<{ id: string; sha256: string }[]>(page, `/programs/${prog.id}/runs`);

  await page.getByRole("link", { name: "Test", exact: true }).click(); // program sections: Data · Test · Assets & lab · Program
  await page.getByRole("link", { name: "Requirements" }).click();
  const add = async (code: string, title: string, target: string, ref: string, cat = "essential") => {
    await page.getByLabel("Code").fill(code); await page.getByLabel("Title").fill(title);
    await page.getByLabel("Target").fill(target); await page.getByLabel("Reference").fill(ref);
    await page.getByLabel("Category").selectOption(cat);
    await page.getByRole("button", { name: "Add", exact: true }).click();
    await expect(page.locator(".vm-table")).toContainText(code);
  };
  await add("GSQR-01", "Operating ceiling", "≤ 120 m AGL", "Drone Rules 2021 · green zone");
  await add("GSQR-02", "Attitude hold in hover", "|roll| ≤ 5°", "QR §3.2");
  await add("GSQR-03", "Endurance at MTOW", "≥ 25 min", "QR §2.1");
  await add("GSQR-04", "IP54 ingress", "IP54", "QR §5.4", "desirable");

  const reqs = await api<{ id: string; code: string }[]>(page, `/programs/${prog.id}/requirements`);
  const rid = (c: string) => reqs.find((r) => r.code === c)!.id;
  const plan = await api<{ id: string }>(page, `/programs/${prog.id}/test-plans`, { method: "POST", data: { name: "Flight qualification" } });
  const tp1 = await api<{ id: string }>(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program",
    code: "TP-1", title: "Climb to ceiling", requirement_id: rid("GSQR-01"),
    limits: [{ channel: "vehicle_local_position.z", kind: "min", lo: -120 }] } }); // NED: up is negative
  await api(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program",
    code: "TP-2", title: "Hover attitude", requirement_id: rid("GSQR-02"),
    limits: [{ channel: "vehicle_attitude.roll_deg", kind: "range", lo: -5, hi: 5 }] } });
  await api(page, `/test-plans/${plan.id}/test-points`, { method: "POST", data: { scope: "program", code: "TP-3", title: "Long hover", requirement_id: rid("GSQR-03") } });
  await api(page, `/test-plans/${plan.id}/evaluate`, { method: "POST", data: {} });

  // the real log decides: did roll leave ±5° and did it stay under 120 m?
  const detail = await api<{ channels: Chan[] }>(page, `/runs/${run.id}`);
  const ch = (n: string) => detail.channels.find((c) => c.name === n)!;
  const rollFails = ch("vehicle_attitude.roll_deg").v_min < -5 || ch("vehicle_attitude.roll_deg").v_max > 5;
  expect(ch("vehicle_local_position.z").v_min).toBeGreaterThan(-120);

  await expect.poll(async () => {
    const m = await api<{ rows: { code: string; test_points: { latest_verdict: string }[] }[] }>(page, `/programs/${prog.id}/verification`);
    return m.rows.find((r) => r.code === "GSQR-01")?.test_points[0]?.latest_verdict;
  }, { timeout: 60_000 }).toBe("pass");
  await api(page, `/test-points/${tp1.id}/close`, { method: "POST", data: { run_id: run.id, note: "ceiling held" } });

  await page.reload();
  const row = (c: string) => page.locator(".vm-table tr", { hasText: c });
  await expect(row("GSQR-01")).toHaveAttribute("data-status", "verified");
  await expect(row("GSQR-01")).toContainText(`sha256 ${run.sha256.slice(0, 16)}`);
  await expect(row("GSQR-02")).toHaveAttribute("data-status", rollFails ? "failed" : "in_progress");
  await expect(row("GSQR-03")).toHaveAttribute("data-status", "in_progress");
  await expect(row("GSQR-04")).toHaveAttribute("data-status", "not_covered");
  await expect(page.locator(".tile", { hasText: "Essential" })).toContainText("1 / 3");
  await shot(page, "verification-matrix");

  const dl = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export CSV" }).click();
  expect((await dl).suggestedFilename()).toBe("verification-matrix.csv");
  const popup = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Printable report" }).click();
  await expect((await popup).locator("h1")).toHaveText("Requirement verification matrix");
});
