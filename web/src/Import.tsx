import { useQuery, useQueryClient } from "@tanstack/react-query";
import { DragEvent, useRef, useState } from "react";

import { api } from "./auth";
import { ago, fmtBytes, go, Run } from "./lib";
import { uploadRun } from "./Runs";
import { Mapping, MappingWizard, needsMapping, Preview } from "./Wizard";

type Program = { id: string; name: string; my_role: string | null };
type TP = { id: string; code: string; title: string; plan: string; status: string; scope: string };
type Recent = Run & { program_name: string; asset_name: string | null; asset_detected: { by: string; value: string } | null; checks_failed: number; checks_total: number };
type Item = { key: string; file: File; dbc: File | null; pct: number; runId?: string; state: "waiting" | "uploading" | "sent" | "error" | "mapping";
  error?: string; duplicate?: boolean; mapping?: Mapping; preview?: Preview; testPoints: string[] };

const RUNNABLE = /\.(ulg|tlog|csv|log|blf|nmea|txt|dat|tsv|mp4|eng|ch10|c10|ts|mpg|m2ts|cnv|xtf|n2k|raw|json)$/i;
const CAN = /\.(log|blf)$/i;

/** Walk dropped folders (DataTransfer entries) into a flat file list. */
async function filesFrom(items: DataTransferItemList): Promise<File[]> {
  const out: File[] = [];
  const walk = async (entry: FileSystemEntry | null): Promise<void> => {
    if (!entry) return;
    if (entry.isFile) out.push(await new Promise<File>((res, rej) => (entry as FileSystemFileEntry).file(res, rej)));
    else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader();
      let batch: FileSystemEntry[];
      do { // readEntries returns at most ~100 per call
        batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        for (const e of batch) await walk(e);
      } while (batch.length);
    }
  };
  await Promise.all(Array.from(items).map((it) => walk(it.webkitGetAsEntry())));
  return out;
}

/** NMEA files can end in .log too: only real CAN logs need the DBC. */
async function isCan(f: File) {
  if (!CAN.test(f.name)) return false;
  if (/\.blf$/i.test(f.name)) return true;
  const head = await f.slice(0, 512).text();
  return !/^\s*(#.*\n\s*)*[$!\\]/.test(head);
}

export function Import() {
  const qc = useQueryClient();
  const programs = useQuery({ queryKey: ["programs"], queryFn: () => api<Program[]>("/programs") });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api<{ roles: string[] }>("/me") });
  const writable = (programs.data ?? []).filter((p) => me.data?.roles.includes("org_admin") || ["program_lead", "test_engineer"].includes(p.my_role ?? ""));
  const [pid, setPid] = useState("");
  const program = pid || writable[0]?.id || "";
  const points = useQuery({ queryKey: ["test-points", program], enabled: !!program, queryFn: () => api<TP[]>(`/programs/${program}/test-points`) });
  const linkable = (points.data ?? []).filter((t) => t.scope === "linked" && t.status === "open");
  const [tps, setTps] = useState<string[]>([]);
  const tpsRef = useRef<string[]>([]);
  tpsRef.current = tps;
  const [items, setItems] = useState<Item[]>([]);
  const [drag, setDrag] = useState(false);
  const busy = useRef(false);
  const queue = useRef<Item[]>([]);
  const pending = items.some((i) => i.state !== "error") && true;
  const recent = useQuery({ queryKey: ["recent"], queryFn: () => api<Recent[]>("/runs/recent?limit=50"),
    refetchInterval: (q) => (pending || q.state.data?.some((r) => r.status === "queued" || r.status === "parsing") ? 2000 : 15000) });
  const byId = new Map((recent.data ?? []).map((r) => [r.id, r]));
  const patch = (key: string, p: Partial<Item>) => setItems((cur) => cur.map((i) => (i.key === key ? { ...i, ...p } : i)));

  async function pump() { // two uploads at a time: big files over thin range links shouldn't starve each other
    if (busy.current) return;
    busy.current = true;
    const worker = async () => {
      for (let it = queue.current.shift(); it; it = queue.current.shift()) {
        patch(it.key, { state: "uploading" });
        try {
          const run = await uploadRun(program, it.file, it.dbc, (pct) => patch(it!.key, { pct }), it.mapping, it.testPoints);
          patch(it.key, { state: "sent", pct: 100, runId: run.id, duplicate: !!run.duplicate });
          qc.invalidateQueries({ queryKey: ["recent"] });
        } catch (e) {
          patch(it.key, { state: "error", error: (e as Error).message });
        }
      }
    };
    await Promise.all([worker(), worker()]);
    busy.current = false;
  }

  async function take(files: File[]) {
    if (!program) return;
    const dbc = files.find((f) => /\.dbc$/i.test(f.name)) ?? null;
    const add: Item[] = [];
    for (const f of files.filter((x) => RUNNABLE.test(x.name) || !x.name.includes("."))) {
      const can = await isCan(f);
      add.push({ key: `${f.name}:${f.size}:${f.lastModified}:${Math.random()}`, file: f, dbc: can ? dbc : null, pct: 0, testPoints: tpsRef.current,
        state: can && !dbc ? "error" : "waiting", error: can && !dbc ? "CAN log needs a .dbc: drop it together with the log" : undefined });
    }
    for (const it of add.filter((i) => i.state === "waiting")) { // unknown lab CSVs wait for the Mapping Wizard
      try {
        const preview = await needsMapping(program, it.file);
        if (preview) Object.assign(it, { state: "mapping", preview });
      } catch (e) { Object.assign(it, { state: "error", error: (e as Error).message }); }
    }
    setItems((cur) => [...add, ...cur]);
    queue.current.push(...add.filter((i) => i.state === "waiting"));
    pump();
  }
  const [mapping, setMapping] = useState<Item | null>(null);
  const mapped = (it: Item, m: Mapping) => { // template saved by the wizard → same-layout files queued here map themselves
    const next = { ...it, state: "waiting" as const, mapping: m };
    setItems((cur) => cur.map((i) => (i.key === it.key ? next : i)));
    queue.current.push(next);
    setMapping(null);
    pump();
  };

  const onDrop = async (e: DragEvent) => { e.preventDefault(); setDrag(false); take(await filesFrom(e.dataTransfer.items)); };
  const statusOf = (i: Item) => {
    if (i.state === "error") return <span className="pill status-failed">{i.error}</span>;
    if (i.state === "waiting") return <span className="muted small">waiting</span>;
    if (i.state === "mapping") return <button className="btn small" onClick={() => setMapping(i)}>Map columns</button>;
    if (i.state === "uploading") return <div className="bar"><div style={{ width: `${i.pct}%` }} /><span>{i.pct}%</span></div>;
    const r = i.runId ? byId.get(i.runId) : undefined;
    if (!r) return <span className="muted small">{i.duplicate ? "already imported" : "received"}</span>;
    return <Outcome r={r} duplicate={i.duplicate} />;
  };

  return (
    <>
      {mapping?.preview && <MappingWizard file={mapping.file} preview={mapping.preview} programId={program}
        onCancel={() => setMapping(null)} onDone={(m) => mapped(mapping, m)} />}
      <header className="page-head">
        <h2>Import</h2>
        <span className="muted small">Drop files or whole folders · checksum → format → asset → time → channels → checks → notify</span>
        <div className="head-actions">
          <select value={program} onChange={(e) => { setPid(e.target.value); setTps([]); }} aria-label="Import into program">
            {writable.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          {linkable.length > 0 && (
            <details className="tp-pick">
              <summary className="btn ghost small">{tps.length ? `Executes ${tps.length} test point${tps.length > 1 ? "s" : ""}` : "Executes test points…"}</summary>
              <div className="glass tp-pick-menu">
                <div className="muted small">Linked test points judge only the runs that execute them.</div>
                {linkable.map((t) => (
                  <label key={t.id} className="small">
                    <input type="checkbox" checked={tps.includes(t.id)} onChange={(e) => setTps((cur) => (e.target.checked ? [...cur, t.id] : cur.filter((x) => x !== t.id)))} />
                    <span className="mono">{t.code}</span> {t.title} <span className="muted">· {t.plan}</span>
                  </label>
                ))}
              </div>
            </details>
          )}
        </div>
      </header>
      {!writable.length ? <p className="glass card muted">You need program lead or test engineer rights in a program to import.</p> : (
        <section className={`glass card dropzone big ${drag ? "drag" : ""}`} onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)} onDrop={onDrop}>
          <div className="drop-title">Drop files or a folder here</div>
          <div className="muted small">PX4 ULog · MAVLink tlog · CSV · NMEA 0183 / 2000 / AIS · Sea-Bird .cnv · Triton .xtf · ROS 2 bags (.mcap/.db3) · CAN (.log/.blf + .dbc)</div>
          <div className="row" style={{ justifyContent: "center", marginTop: 12 }}>
            <label className="btn small">Choose files<input type="file" multiple hidden onChange={(e) => { take(Array.from(e.target.files ?? [])); e.target.value = ""; }} /></label>
            <label className="btn ghost small">Choose folder<input type="file" multiple hidden {...{ webkitdirectory: "" }} onChange={(e) => { take(Array.from(e.target.files ?? [])); e.target.value = ""; }} /></label>
          </div>
        </section>
      )}
      {items.length > 0 && (
        <section className="glass card">
          <h3>This session</h3>
          <div className="table-wrap"><table className="queue">
            <thead><tr><th>File</th><th>Size</th><th>Status</th></tr></thead>
            <tbody>{items.map((i) => (
              <tr key={i.key} className={i.runId ? "clickable" : ""} onClick={() => i.runId && byId.get(i.runId)?.status === "ready" && go(`/runs/${i.runId}`)}>
                <td className="mono small">{i.file.webkitRelativePath || i.file.name}{i.dbc && <span className="muted"> + {i.dbc.name}</span>}</td>
                <td className="mono small">{fmtBytes(i.file.size)}</td>
                <td>{statusOf(i)}</td>
              </tr>))}</tbody>
          </table></div>
        </section>
      )}
      <section className="glass card">
        <h3>Recent imports · all programs</h3>
        <div className="table-wrap"><table className="queue">
          <thead><tr><th>Run</th><th>Program</th><th>Format</th><th>Asset</th><th>Result</th><th>When</th></tr></thead>
          <tbody>{(recent.data ?? []).map((r) => (
            <tr key={r.id} className={r.status === "ready" ? "clickable" : ""} onClick={() => r.status === "ready" && go(`/runs/${r.id}`)}>
              <td>{r.name}</td><td className="muted small">{r.program_name}</td><td className="mono small">{r.format}</td>
              <td className="small">{r.asset_name ?? <span className="muted">—</span>}{r.asset_detected && <span className="pill small" title={`matched ${r.asset_detected.by} ${r.asset_detected.value}`}>auto</span>}</td>
              <td><Outcome r={r} /></td><td className="muted small">{ago(r.created_at)}</td>
            </tr>))}</tbody>
        </table></div>
      </section>
    </>
  );
}

/** Three states only: pass (green), fail (red), pending (amber); always icon + text. */
function Outcome({ r, duplicate }: { r: Recent; duplicate?: boolean }) {
  if (r.status === "failed") return <span className="outcome s-critical-text">✕ parse failed <span className="muted small clamp" title={r.error}>{r.error}</span></span>;
  if (r.status !== "ready") return <span className="outcome s-warning-text">● {r.status}…</span>;
  const dup = duplicate ? <span className="muted small"> · already imported</span> : null;
  if (!r.checks_total) return <span className="outcome">✓ ready · no checks{dup}</span>;
  return r.checks_failed
    ? <span className="outcome s-critical-text">✕ {r.checks_failed} of {r.checks_total} checks failed{dup}</span>
    : <span className="outcome s-good-text">✓ {r.checks_total} of {r.checks_total} checks passed{dup}</span>;
}
