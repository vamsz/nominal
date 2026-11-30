import dgram from "node:dgram";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login, shot } from "./helpers";

const TLOG = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../testdata/real/ardusub_bench.tlog");

/** The real ArduSub MAVLink frames, as a ground station forwards them (one frame per datagram). */
function frames(): Buffer[] {
  const b = fs.readFileSync(TLOG), out: Buffer[] = [];
  for (let i = 0; i + 10 < b.length;) {
    const n = b[i + 9], size = b[i + 8] === 0xfe ? 8 + n : 12 + n + (b[i + 10] & 1 ? 13 : 0);
    out.push(b.subarray(i + 8, i + 8 + size));
    i += 8 + size;
  }
  return out;
}

// A pilot opens Connect, picks QGroundControl, applies the one forwarding setting (here: the real ArduSub stream sent
// to the port REDline shows) — REDline detects the vehicle and starts recording by itself.
test("connect: pick the app, data arrives, REDline detects and records it automatically", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1500, height: 1000 });
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E connect ${Date.now().toString(36)}` } });
  await page.goto("/#/");
  await page.getByRole("link", { name: "Connect a source" }).click();
  await expect(page.locator(".page-head h2")).toHaveText("Connect");
  await page.getByLabel("Record into program").selectOption(prog.id);
  await page.locator(".cx-app", { hasText: "QGroundControl" }).getByRole("button", { name: "Connect" }).click();
  const drawer = page.getByRole("dialog", { name: "Connect QGroundControl" });
  await expect(drawer).toContainText("Enable MAVLink forwarding");
  const port = Number(/Waiting for data on UDP \S+:(\d+)/.exec((await drawer.locator(".cx-status").textContent())!)![1]);
  await shot(page, "connect-waiting");

  const sock = dgram.createSocket("udp4"), fr = frames();
  let i = 0;
  const timer = setInterval(() => { for (let k = 0; k < 20; k++) sock.send(fr[i++ % fr.length], port, "127.0.0.1"); }, 100);
  try {
    await expect(drawer.locator(".cx-status")).toContainText("Connected and recording", { timeout: 30_000 });
    await expect(drawer.locator(".cx-status")).toContainText("QGroundControl · ArduPilot");
    await shot(page, "connect-recording");
    await drawer.getByRole("button", { name: "Close" }).click();
    await expect(page.locator(`.cx-src[data-port="${port}"]`)).toContainText(`:${port}`);
    await page.locator(`.cx-src[data-port="${port}"]`).getByRole("button", { name: /Recording/ }).click();
    await expect(page.locator(".ts-chart").first()).toBeVisible({ timeout: 30_000 });
    const feedId = page.url().split("/live/")[1];
    await shot(page, "connect-live");
    await api(page, `/live/${feedId}/stop`, { method: "POST", data: {} }); // free the port for the next run
  } finally {
    clearInterval(timer);
    sock.close();
  }
});
