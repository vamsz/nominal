import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

import { api, login } from "./helpers";

// Resumable browser upload: a real 309 MB PX4 Flight Review log (testdata/bench, fetched by deploy/bench_ulog.py)
// goes up in 8 MB SHA-256-checked chunks; the link drops mid-upload and the upload carries on when it returns.
const BENCH = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "testdata", "bench");
const FILE = "52011bbb-0bd3-40f7-93b5-95971760fd72.ulg";

test("resumable upload: real 309 MB log survives a dropped link", async ({ page, context }) => {
  test.skip(!existsSync(join(BENCH, FILE)), "run deploy/bench_ulog.py once to fetch the real bench logs");
  test.setTimeout(300_000);
  const sha = readFileSync(join(BENCH, "SHA256SUMS"), "utf8").split("\n").find((l) => l.includes(FILE))!.split(/\s+/)[0];
  await login(page);
  const prog = await api<{ id: string }>(page, "/programs", { method: "POST", data: { name: `E2E resumable ${Date.now().toString(36)}` } });
  await page.goto("/#/import");
  await page.getByLabel("Import into program").selectOption(prog.id);

  const chunks: number[] = [];
  page.on("request", (r) => { const m = r.url().match(/\/uploads\/[^/]+\/chunks\/(\d+)$/); if (m) chunks.push(Number(m[1])); });
  await page.locator('input[type="file"][multiple]:not([webkitdirectory])').setInputFiles(join(BENCH, FILE));
  const row = page.locator("tr", { hasText: FILE });
  await expect.poll(() => chunks.length, { timeout: 60_000 }).toBeGreaterThan(8);

  await context.setOffline(true); // range Wi-Fi drops
  await page.waitForTimeout(4000);
  const before = chunks.length;
  await context.setOffline(false);

  await expect(row.locator(".outcome, .muted.small", { hasText: /checks|ready|received|queued|parsing/ })).toBeVisible({ timeout: 240_000 });
  const runs = await api<{ id: string; sha256: string; size_bytes: number }[]>(page, `/programs/${prog.id}/runs`);
  expect(runs).toHaveLength(1);
  expect(runs[0].sha256).toBe(sha); // assembled bytes are exactly the original file
  expect(chunks.length).toBeGreaterThanOrEqual(37); // 309 MB / 8 MB, plus resends after the drop
  expect(before).toBeLessThan(37);
});
