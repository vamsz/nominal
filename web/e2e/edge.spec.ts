import { execSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const REAL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real");
const sh = (cmd: string) => execSync(cmd, { encoding: "utf-8", timeout: 300_000 });

// The real Rust edge agent (Docker image redline-edge) against the running stack: device key → registered in the UI →
// a real PX4 log dropped in the watch folder syncs into the program; a throttled upload killed mid-way resumes.
test("edge agent: signed device, folder sync, resume after a dropped link", async ({ page }) => {
  test.setTimeout(300_000);
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "redline-edge-"));
  const store = path.join(tmp, "store"), watch = path.join(tmp, "watch");
  fs.mkdirSync(store); fs.mkdirSync(watch);
  const vols = `-v "${store}:/store" -v "${watch}:/watch"`;
  const agent = (args: string) => sh(`docker run --rm --user root --network redline_default ${vols} redline-edge:latest ${args}`);

  const id = JSON.parse(agent("id --store /store").trim());
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E edge ${Date.now().toString(36)}` } });
  await page.goto(`/#/programs/${prog.id}/devices`);
  await page.getByLabel("Device name").fill("Range-3 ground station");
  await page.getByLabel("Device public key").fill(id.public_key);
  await page.getByRole("button", { name: "Register device" }).click();
  await expect(page.locator("tr", { hasText: "Range-3 ground station" })).toContainText(id.device_id);

  fs.copyFileSync(path.join(REAL, "sample.ulg"), path.join(watch, "sortie_7.ulg"));
  await page.waitForTimeout(3000); // the recorder "finished" writing it
  const out = agent("run --api http://web:8080/api --store /store --watch /watch --once --chunk-kib 256");
  expect(out).toContain('"event":"synced"');
  const row = page.locator("tr", { hasText: "Range-3 ground station" });
  await expect(row).toContainText("online", { timeout: 15_000 });
  await expect(row).toContainText("sortie_7.ulg");
  await expect(row).toContainText("✓ synced");
  await expect.poll(async () => (await api<{ name: string; status: string }[]>(page, `/programs/${prog.id}/runs`))
    .find((r) => r.name === "sortie_7")?.status, { timeout: 90_000 }).toBe("ready");
  await shot(page, "edge-devices");

  // thin link: 2 Mbit/s cap, 64 KiB chunks; the box loses power mid-upload, then comes back
  fs.copyFileSync(path.join(REAL, "px4_v6x_hexa_flight.ulg"), path.join(watch, "sortie_8.ulg"));
  await page.waitForTimeout(3000);
  sh(`docker run -d --name redline-edge-resume --user root --network redline_default ${vols} redline-edge:latest run --api http://web:8080/api --store /store --watch /watch --once --chunk-kib 64 --max-kbps 2000`);
  await page.waitForTimeout(8000);
  const partial = sh("docker logs redline-edge-resume");
  sh("docker rm -f redline-edge-resume");
  const sentBefore = (partial.match(/"event":"chunk"/g) ?? []).length;
  expect(sentBefore).toBeGreaterThan(5);
  const resumed = agent("run --api http://web:8080/api --store /store --watch /watch --once --chunk-kib 64");
  const firstChunk = Number(/"chunk":(\d+)/.exec(resumed)![1]);
  expect(firstChunk).toBeGreaterThan(sentBefore); // continued where it stopped, did not start over
  expect(resumed).toContain('"event":"synced"');
  await expect.poll(async () => (await api<{ name: string; status: string }[]>(page, `/programs/${prog.id}/runs`))
    .find((r) => r.name === "sortie_8")?.status, { timeout: 120_000 }).toBe("ready");
});
