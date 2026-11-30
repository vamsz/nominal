import "uplot/dist/uPlot.min.css";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DragEvent, FormEvent, KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";

import { api, oidc } from "./auth";
import { ago, Asset, Chan, fmtBytes, fmtDur, go, Run, toast } from "./lib";
import { limitText } from "./Plans";
import { TrackMap, useHasTracks } from "./Map";
import { ProcedurePanel, stepBands, useExecutions } from "./Procedures";
import { RunSummary } from "./Summary";
import { ConfigPanel } from "./Config";
import { Band, FlightReport, resolvePanels } from "./Views";

type Series = { t: number[]; min: number[]; max: number[] };
type RunDetail = Run & { channels: Chan[]; info: Record<string, string>; events: { t: number; level: string; text: string }[] };
type Check = { id: string; plan: string; plan_id: string; test_point: string; test_point_id: string; test_point_title: string;
  limit: { channel: string; kind: string; lo: number | null; hi: number | null; window_s: number | null }; passed: boolean | null; detail: string; t0: number | null; t1: number | null };
type Workbook = { id: string; name: string; channels: string[] };
type DataResp = { t0: number; t1: number; channels: Record<string, Series> };

const ACCEPT = ".csv,.ulg,.tlog,.log,.blf,.nmea,.txt";
// What engineers open first, per domain (PX4/MAVLink flight, CAN motor). Falls back to the most active signals.
const PREFERRED = [
  "vehicle_local_position.z", "vehicle_local_position.vz", "battery_status.voltage_v", "battery_status.current_a",
  "sensor_combined.accelerometer_m_s2[2]", "GLOBAL_POSITION_INT.relative_alt", "VFR_HUD.alt", "SYS_STATUS.voltage_battery",
  "MotorStatus.Thrust", "MotorStatus.ChamberPressure",
];
function defaultChannels(chans: Chan[]): string[] {
  const byName = new Map(chans.map((c) => [c.name, c]));
  const picked = PREFERRED.map((n) => byName.get(n)).filter((c): c is Chan => !!c && c.v_min !== c.v_max).slice(0, 3);
  if (picked.length) return picked.map((c) => c.id);
  return chans.filter((c) => c.v_min !== c.v_max && !c.formula).sort((a, b) => b.sample_count - a.sample_count).slice(0, 3).map((c) => c.id);
}
const isCan = (name: string) => /\.(log|blf)$/i.test(name);

/** XHR (not fetch) so we get upload progress for multi-GB files. */
export async function uploadRun(programId: string, file: File, dbc: File | null, onProgress: (pct: number) => void): Promise<Run> {
  const user = await oidc.getUser();
  const body = new FormData();
  body.append("file", file);
  if (dbc) body.append("dbc", dbc);
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/programs/${programId}/runs`);
    xhr.setRequestHeader("authorization", `Bearer ${user?.access_token}`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    xhr.onload = () => {
      const json = (() => { try { return JSON.parse(xhr.responseText); } catch { return null; } })();
      xhr.status < 300 ? resolve(json) : reject(new Error(json?.detail ?? `upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("network error during upload"));
    xhr.send(body);
  });
}

export function RunsSection({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const runs = useQuery({
    queryKey: ["runs", programId],
    queryFn: () => api<Run[]>(`/programs/${programId}/runs`),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "queued" || r.status === "parsing") ? 1500 : false),
  });
  const [progress, setProgress] = useState<number | null>(null);
  const [pendingCan, setPendingCan] = useState<File | null>(null);
  const [drag, setDrag] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const dbcInput = useRef<HTMLInputElement>(null);

  const upload = useMutation({
    mutationFn: ({ file, dbc }: { file: File; dbc: File | null }) => uploadRun(programId, file, dbc, setProgress),
    onSuccess: (r) => {
      toast(r.duplicate ? `${r.name}: identical file already uploaded` : `${r.name} uploaded, processing…`);
      qc.invalidateQueries({ queryKey: ["runs", programId] });
      qc.invalidateQueries({ queryKey: ["home"] });
    },
    onError: (e) => toast(e.message, "err"),
    onSettled: () => setProgress(null),
  });

  function take(files: FileList | null) {
    const file = files?.[0];
    if (!file) return;
    if (isCan(file.name)) { setPendingCan(file); setTimeout(() => dbcInput.current?.click(), 0); return; }
    upload.mutate({ file, dbc: null });
  }
  const onDrop = (e: DragEvent) => { e.preventDefault(); setDrag(false); if (canWrite) take(e.dataTransfer.files); };

  return (
    <section className="glass card" onDragOver={(e) => { e.preventDefault(); canWrite && setDrag(true); }} onDragLeave={() => setDrag(false)} onDrop={onDrop}>
      <div className="section-head">
        <h3>Runs</h3>
        {canWrite && <button className="btn primary small" onClick={() => fileInput.current?.click()} disabled={upload.isPending}>Upload file</button>}
      </div>
      <input ref={fileInput} type="file" accept={ACCEPT} hidden onChange={(e) => { take(e.target.files); e.target.value = ""; }} />
      <input ref={dbcInput} type="file" accept=".dbc" hidden onChange={(e) => {
        const dbc = e.target.files?.[0];
        if (pendingCan && dbc) upload.mutate({ file: pendingCan, dbc });
        else if (pendingCan) toast("CAN logs need a DBC file to decode signals", "err");
        setPendingCan(null); e.target.value = "";
      }} />
      {canWrite && (
        <div className={`dropzone ${drag ? "over" : ""}`} onClick={() => fileInput.current?.click()}>
          {progress != null ? (
            <div className="progress"><div style={{ width: `${progress}%` }} /><span className="mono small">{progress < 100 ? `Uploading ${progress}%` : "Verifying checksum…"}</span></div>
          ) : (
            <span className="muted">Drop a log here or click: <span className="mono small">CSV · PX4 .ulg · MAVLink .tlog · CAN .log/.blf (+ .dbc)</span></span>
          )}
        </div>
      )}
      <table>
        <thead><tr><th>Run</th><th>Tags</th><th>Status</th><th>Duration</th><th>Samples</th><th>Size</th><th className="right">Uploaded</th></tr></thead>
        <tbody>
          {runs.data?.map((r) => (
            <tr key={r.id} className={r.status === "ready" || r.status === "live" ? "clickable" : ""} onClick={() => r.status === "ready" ? go(`/runs/${r.id}`) : r.status === "live" && go(`/live/${r.id}`)}>
              <td><div>{r.name}</div><div className="muted mono small">{r.filename}</div></td>
              <td>{r.tags.map((t) => <span key={t} className="tag">{t}</span>)}</td>
              <td title={r.error}>
                <span className={`pill status-${r.status}`}>{r.status}</span>
                {r.status === "failed" && <div className="error small clamp">{r.error}</div>}
              </td>
              <td className="mono small">{fmtDur(r.duration_s)}</td>
              <td className="mono small">{r.sample_count.toLocaleString()}</td>
              <td className="mono small">{fmtBytes(r.size_bytes)}</td>
              <td className="mono small muted right">{ago(r.created_at)}</td>
            </tr>
          ))}
          {runs.data?.length === 0 && <tr><td colSpan={7} className="muted">No runs yet{canWrite ? ": drop a file above." : "."}</td></tr>}
        </tbody>
      </table>
    </section>
  );
}

function useRunData(runId: string | undefined, ids: string[], range: [number, number] | null) {
  return useQuery({
    queryKey: ["data", runId, ids, range],
    enabled: !!runId && ids.length > 0,
    placeholderData: keepPreviousData,
    queryFn: () => {
      const p = new URLSearchParams({ channels: ids.join(","), max_points: "1500" });
      if (range) { p.set("t0", String(range[0])); p.set("t1", String(range[1])); }
      return api<DataResp>(`/runs/${runId}/data?${p}`);
    },
  });
}

export function RunView({ id, canWriteFor }: { id: string; canWriteFor: (programId: string) => boolean }) {
  const run = useQuery({ queryKey: ["run", id], queryFn: () => api<RunDetail>(`/runs/${id}`) });
  const program = useQuery({ queryKey: ["program", run.data?.program_id], enabled: !!run.data, queryFn: () => api<{ name: string }>(`/programs/${run.data!.program_id}`) });
  const siblings = useQuery({ queryKey: ["runs", run.data?.program_id], enabled: !!run.data, queryFn: () => api<Run[]>(`/programs/${run.data!.program_id}/runs`) });
  const [selected, setSelected] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const params = new URLSearchParams(window.location.hash.split("?")[1]);
  const [range, setRange] = useState<[number, number] | null>(() => {
    const a = params.get("t0"), b = params.get("t1");
    return a && b ? [Math.max(0, Number(a) - 1), Number(b) + 1] : null;
  });
  const [compareId, setCompareId] = useState("");
  const qc = useQueryClient();
  const workbooks = useQuery({ queryKey: ["workbooks", run.data?.program_id], enabled: !!run.data, queryFn: () => api<Workbook[]>(`/programs/${run.data!.program_id}/workbooks`) });
  const saveWb = useMutation({
    mutationFn: (name: string) => api(`/programs/${run.data!.program_id}/workbooks`, { method: "POST", body: JSON.stringify({ name, channels: selected.map((c) => byId[c]?.name).filter(Boolean) }) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["workbooks"] }); toast("Workbook saved: open it on any run in this program"); },
    onError: (e) => toast(e.message, "err"),
  });
  const applyWb = (wid: string) => {
    const wb = workbooks.data?.find((w) => w.id === wid);
    if (!wb) return;
    const byName = Object.fromEntries(chans.map((c) => [c.name, c.id]));
    const ids = wb.channels.map((n) => byName[n]).filter(Boolean);
    if (ids.length < wb.channels.length) toast(`${wb.channels.length - ids.length} workbook channel(s) not in this run`, "err");
    setSelected(ids);
  };
  const focus = (channel: string, t0: number | null, t1: number | null) => {
    setView("channels");
    const c = chans.find((x) => x.name === channel);
    if (c && !selected.includes(c.id)) setSelected((cur) => [c.id, ...cur].slice(0, 8));
    if (t0 != null) { const pad = Math.max(0.5, ((t1 ?? t0) - t0) * 0.5); setRange([Math.max(0, t0 - pad), (t1 ?? t0) + pad]); }
  };
  const chans = run.data?.channels ?? [];
  const byId = useMemo(() => Object.fromEntries(chans.map((c) => [c.id, c])), [chans]);

  useEffect(() => { // ?ch=<id> from search, else first two channels
    if (!chans.length || selected.length) return;
    const ch = new URLSearchParams(window.location.hash.split("?")[1]).get("ch");
    setSelected(ch && byId[ch] ? [ch] : defaultChannels(chans));
  }, [chans]); // eslint-disable-line react-hooks/exhaustive-deps

  // Compare: match channels by name in run B.
  const other = useQuery({ queryKey: ["run", compareId], enabled: !!compareId, queryFn: () => api<RunDetail>(`/runs/${compareId}`) });
  const bByName = useMemo(() => Object.fromEntries((other.data?.channels ?? []).map((c) => [c.name, c.id])), [other.data]);
  const bIds = selected.map((cid) => bByName[byId[cid]?.name]).filter(Boolean) as string[];

  const a = useRunData(id, selected, range);
  const b = useRunData(compareId || undefined, bIds, range);
  const toggle = (cid: string) => setSelected((s) => (s.includes(cid) ? s.filter((x) => x !== cid) : [...s, cid].slice(-8)));
  const shown = chans.filter((c) => c.name.toLowerCase().includes(filter.toLowerCase()))
    .sort((a, b) => Number(selected.includes(b.id)) - Number(selected.includes(a.id)));  // selected pinned on top
  const r = run.data;
  const hasReport = useMemo(() => resolvePanels(chans).length >= 2, [chans]);
  const hasTracks = useHasTracks(r?.status === "ready" ? r.id : undefined);
  const execs = useExecutions(r?.id);
  const [viewPick, setView] = useState<"report" | "channels" | null>(null);
  const view = viewPick ?? (hasReport && !params.get("ch") && !params.get("t0") ? "report" : "channels");
  const compareRef = useRef<HTMLSelectElement>(null);
  useEffect(() => { // Z reset zoom · ←/→ pan a quarter window · C compare
    const on = (e: globalThis.KeyboardEvent) => {
      if ((e.target as HTMLElement).closest("input, textarea, select") || e.ctrlKey || e.metaKey || e.altKey) return;
      const k = e.key.toLowerCase(), dur = r?.duration_s ?? 0;
      if (k === "z") setRange(null);
      if (k === "c") compareRef.current?.focus();
      if ((k === "arrowleft" || k === "arrowright") && dur) {
        e.preventDefault();
        setRange((cur) => {
          const [a, b] = cur ?? [0, dur], w = b - a, step = (k === "arrowright" ? 1 : -1) * w / 4;
          const a2 = Math.max(0, Math.min(dur - w, a + step));
          return [a2, a2 + w];
        });
      }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [r?.duration_s]);

  return (
    <>
      <div className="crumbs muted small">
        <a href="#/programs">Programs</a> / <a href={`#/programs/${r?.program_id ?? ""}`}>{program.data?.name ?? "…"}</a> / <span>{r?.name}</span>
      </div>
      <header className="page-head">
        <h2>{r?.name}</h2>
        <span className="muted mono small">{r && `${fmtDur(r.duration_s)} · ${chans.length} channels · ${r.format} · sha256 ${r.sha256.slice(0, 10)}…`}</span>
        <div className="head-actions">
          {r?.status === "live" && <a className="btn small" href={`#/live/${r.id}`}>● Watch live</a>}
          {hasReport && (
            <div className="seg">
              <button className={view === "report" ? "on" : ""} onClick={() => setView("report")}>Flight report</button>
              <button className={view === "channels" ? "on" : ""} onClick={() => setView("channels")}>Channels</button>
            </div>
          )}
          <select value="" onChange={(e) => applyWb(e.target.value)} title="Apply a saved channel set">
            <option value="">Workbook…</option>
            {workbooks.data?.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
          {selected.length > 0 && <button className="btn ghost small" onClick={() => { const n = prompt("Workbook name"); if (n?.trim()) saveWb.mutate(n.trim()); }}>Save view</button>}
          <select ref={compareRef} value={compareId} onChange={(e) => setCompareId(e.target.value)} title="Overlay another run (channels matched by name) · C">
            <option value="">Compare with…</option>
            {siblings.data?.filter((x) => x.id !== id && x.status === "ready").map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
          {range && <button className="btn ghost small" onClick={() => setRange(null)}>Reset zoom</button>}
        </div>
      </header>
      {r && (Object.keys(r.info ?? {}).length > 0 || r.started_at_utc) && (
        <div className="info-chips" title={Object.entries(r.info ?? {}).map(([k, v]) => `${k}: ${v}`).join("\n")}>
          {r.info?.ver_hw && <span className="chip"><span className="muted">hardware</span> <span className="mono">{r.info.ver_hw}</span></span>}
          {(r.info?.ver_sw_release || r.info?.ver_sw) && <span className="chip"><span className="muted">firmware</span> <span className="mono">{(r.info.ver_sw_release || r.info.ver_sw).slice(0, 12)}</span></span>}
          {r.info?.sys_os_name && <span className="chip"><span className="muted">os</span> <span className="mono">{r.info.sys_os_name}</span></span>}
          {r.started_at_utc && <span className="chip"><span className="muted">started</span> <span className="mono">{new Date(r.started_at_utc).toLocaleString()}</span></span>}
          <span className="chip muted">{Object.keys(r.info ?? {}).length} fields · hover for all</span>
        </div>
      )}
      {r?.status === "ready" && <RunSummary run={r} chans={chans} onRange={setRange} onFocus={focus} />}
      {view === "report" && r && hasTracks && <TrackMap runIds={[r.id]} />}
      {view === "report" && r && <div className="run-layout report"><FlightReport runId={r.id} chans={chans} range={range} onZoom={setRange} extraBands={stepBands(execs.data)} /></div>}
      {view === "channels" && <div className="run-layout">
        <aside className="glass card chan-list">
          <input placeholder={`Search ${chans.length} channels`} value={filter} onChange={(e) => setFilter(e.target.value)} />
          <div className="chan-scroll">
            {shown.map((c) => (
              <label key={c.id} className={selected.includes(c.id) ? "chan on" : "chan"} title={`min ${c.v_min.toPrecision(4)} · max ${c.v_max.toPrecision(4)} · ${c.sample_count.toLocaleString()} samples`}>
                <input type="checkbox" checked={selected.includes(c.id)} onChange={() => toggle(c.id)} />
                <span className="mono small">{c.formula && <span className="fx" title={c.formula}>ƒ </span>}{c.name}</span>
                {c.unit && <span className="muted small">{c.unit}</span>}
              </label>
            ))}
          </div>
        </aside>
        <div className="charts">
          {compareId && other.data && <div className="legend-bar small"><span className="sw a" /> {r?.name} <span className="sw b" /> {other.data.name}</div>}
          {!selected.length && <p className="glass card muted">Pick channels on the left. Drag on a chart to zoom; all charts follow.</p>}
          {selected.map((cid) => {
            const s = a.data?.channels[cid];
            const bid = bByName[byId[cid]?.name];
            return s && byId[cid] ? (
              <Chart key={cid} title={byId[cid].name} unit={byId[cid].unit} s={s} sB={bid ? b.data?.channels[bid] : undefined}
                x={[a.data!.t0, a.data!.t1]} onZoom={setRange} bands={stepBands(execs.data)} />
            ) : null;
          })}
        </div>
      </div>}
      {r && <ProcedurePanel runId={r.id} programId={r.program_id} live={false} canWrite={canWriteFor(r.program_id)} />}
      {r?.status === "ready" && <ConfigPanel runId={r.id} siblings={siblings.data ?? []} onRange={setRange} />}
      {r && <ChecksAndEvents run={r} canWrite={canWriteFor(r.program_id)} onFocus={focus} />}
      {r && <RunMeta run={r} canWrite={canWriteFor(r.program_id)} />}
    </>
  );
}

function RunMeta({ run, canWrite }: { run: RunDetail; canWrite: boolean }) {
  const qc = useQueryClient();
  const assets = useQuery({ queryKey: ["assets"], queryFn: () => api<Asset[]>("/assets") });
  const [notes, setNotes] = useState(run.notes);
  const [tag, setTag] = useState("");
  useEffect(() => { setNotes(run.notes); }, [run.notes]);
  const patch = useMutation({
    mutationFn: (body: Partial<Pick<Run, "tags" | "notes" | "asset_id">>) => api<Run>(`/runs/${run.id}`, { method: "PATCH", body: JSON.stringify(body) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["run", run.id] }); toast("Saved"); },
    onError: (e) => toast(e.message, "err"),
  });
  const addTag = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key !== "Enter" || !tag.trim()) return;
    patch.mutate({ tags: [...run.tags, tag.trim()] });
    setTag("");
  };

  return (
    <section className="glass card meta">
      <label className="meta-field">
        <span className="meta-label">Asset</span>
        <select value={run.asset_id ?? ""} disabled={!canWrite} onChange={(e) => patch.mutate({ asset_id: e.target.value || null })}>
          <option value="">—</option>
          {assets.data?.map((a) => <option key={a.id} value={a.id}>{a.name}{a.serial ? ` (${a.serial})` : ""}</option>)}
        </select>
      </label>
      <div className="meta-field grow">
        <span className="meta-label">Tags</span>
        <div className="tags-edit">
          {run.tags.map((t) => (
            <span key={t} className="tag">{t}{canWrite && <button onClick={() => patch.mutate({ tags: run.tags.filter((x) => x !== t) })}>×</button>}</span>
          ))}
          {canWrite && <input value={tag} onChange={(e) => setTag(e.target.value)} onKeyDown={addTag} placeholder="add tag ↵" maxLength={40} />}
        </div>
      </div>
      <form className="meta-field grow" onSubmit={(e: FormEvent) => { e.preventDefault(); patch.mutate({ notes }); }}>
        <span className="meta-label">Notes</span>
        <div className="row">
          <input value={notes} onChange={(e) => setNotes(e.target.value)} disabled={!canWrite} placeholder="Test conditions, anomalies, weather…" maxLength={10000} />
          {canWrite && notes !== run.notes && <button className="btn ghost small">Save</button>}
        </div>
      </form>
    </section>
  );
}

function Chart({ title, unit, s, sB, x, onZoom, bands }: { title: string; unit: string; s: Series; sB?: Series; x: [number, number]; onZoom: (r: [number, number]) => void; bands?: Band[] }) {
  const el = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);
  const zoom = useRef(onZoom);
  zoom.current = onZoom;
  const bandsRef = useRef(bands);
  bandsRef.current = bands;
  const compare = !!sB;

  useEffect(() => {
    const axis = { stroke: "#6e6e73", grid: { stroke: "rgba(255,255,255,0.05)" }, ticks: { stroke: "rgba(255,255,255,0.08)" }, font: "11px Geist Mono Variable" };
    const fmt = (_u: uPlot, v: number | null) => (v == null ? "—" : v.toPrecision(6));
    const series: uPlot.Series[] = [
      { label: "t [s]", value: (_u, v) => (v == null ? "—" : v.toFixed(3)) },
      { label: "min", stroke: "#f5f5f7", width: 1.25, value: fmt },
      { label: "max", stroke: "#f5f5f7", width: 1.25, value: fmt },
    ];
    const bands: uPlot.Band[] = [{ series: [2, 1], fill: "rgba(245,245,247,0.16)" }];
    if (compare) {
      series.push({ label: "B min", stroke: "#8e8e93", width: 1.25, value: fmt, spanGaps: true, dash: [4, 3] }, { label: "B max", stroke: "#8e8e93", width: 1.25, value: fmt, spanGaps: true, dash: [4, 3] });
      series[1].spanGaps = series[2].spanGaps = true;
      bands.push({ series: [4, 3], fill: "rgba(142,142,147,0.14)" });
    }
    plot.current = new uPlot({
      width: el.current!.clientWidth, height: 200,
      cursor: { sync: { key: "run" }, drag: { x: true, y: false, setScale: false } },
      scales: { x: { time: false } },
      legend: { show: true, live: true },
      axes: [{ ...axis }, { ...axis, size: 64 }],
      series, bands,
      hooks: {
        drawClear: [(u) => { // procedure steps as bands, labelled at the bottom
          const ctx = u.ctx, top = u.bbox.top, h = u.bbox.height;
          ctx.save();
          ctx.font = `${10 * devicePixelRatio}px Geist Variable`;
          for (const b of bandsRef.current ?? []) {
            const a = Math.max(u.bbox.left, u.valToPos(b.t0, "x", true)), z = Math.min(u.bbox.left + u.bbox.width, u.valToPos(b.t1, "x", true));
            if (z <= a) continue;
            ctx.fillStyle = b.color + "1f";
            ctx.fillRect(a, top, z - a, h);
            if (z - a > 24 * devicePixelRatio) { // label clipped to its own band
              ctx.save(); ctx.beginPath(); ctx.rect(a, top, z - a, h); ctx.clip();
              ctx.textAlign = "left"; ctx.textBaseline = "alphabetic"; ctx.fillStyle = b.color + "cc";
              ctx.fillText(b.label, a + 4 * devicePixelRatio, top + h - 5 * devicePixelRatio); ctx.restore();
            }
          }
          ctx.restore();
        }],
        setCursor: [(u) => { // procedure marks + map marker follow this cursor too
          const left = u.cursor.left ?? -1;
          if (left >= 0) window.dispatchEvent(new CustomEvent("redline:cursor", { detail: { t: u.posToVal(left, "x"), live: false } }));
        }],
        setSelect: [(u) => {
          if (u.select.width < 4) return;
          const a = u.posToVal(u.select.left, "x"), b = u.posToVal(u.select.left + u.select.width, "x");
          u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
          zoom.current([a, b]);
        }],
      },
    }, compare ? [[], [], [], [], []] : [[], [], []], el.current!);
    const ro = new ResizeObserver(() => plot.current?.setSize({ width: el.current!.clientWidth, height: 200 }));
    ro.observe(el.current!);
    return () => { ro.disconnect(); plot.current?.destroy(); };
  }, [compare]);

  useEffect(() => {
    const u = plot.current!;
    const data = sB ? uPlot.join([[s.t, s.min, s.max], [sB.t, sB.min, sB.max]]) : [s.t, s.min, s.max];
    u.setData(data as uPlot.AlignedData, false);
    u.setScale("x", { min: x[0], max: x[1] });
  }, [s, sB, x]);

  const bandKey = JSON.stringify(bands ?? []);
  useEffect(() => { plot.current?.redraw(); }, [bandKey]);

  return (
    <div className="glass card chart">
      <div className="chart-title"><span className="mono">{title}</span>{unit && <span className="muted small"> [{unit}]</span>}</div>
      <div ref={el} />
    </div>
  );
}


function ChecksAndEvents({ run, canWrite, onFocus }: { run: RunDetail; canWrite: boolean; onFocus: (ch: string, t0: number | null, t1: number | null) => void }) {
  const checks = useQuery({ queryKey: ["checks", run.id], queryFn: () => api<Check[]>(`/runs/${run.id}/checks`), refetchInterval: 5000 });
  const raise = useMutation({
    mutationFn: (c: Check) => api(`/programs/${run.program_id}/findings`, { method: "POST", body: JSON.stringify({
      title: `${c.test_point} ${c.limit.channel} ${limitText(c.limit)} violated`, severity: "high", body: c.detail,
      run_id: run.id, test_point_id: c.test_point_id, check_result_id: c.id, t0: c.t0, t1: c.t1 }) }),
    onSuccess: () => toast("Finding raised: see the program's Findings tab"),
    onError: (e) => toast(e.message, "err"),
  });
  const list = checks.data ?? [];
  const failed = list.filter((c) => c.passed === false).length;
  if (!list.length && !run.events.length) return null;
  return (
    <div className="two-col">
      {list.length > 0 && (
        <section className="glass card checks-events">
          <div className="section-head"><h3>Checks</h3><span className={failed ? "error small" : "ok small"}>{failed ? `${failed} failed` : "all passing"} · {list.length} limits</span></div>
          <table>
            <tbody>
              {list.map((c) => (
                <tr key={c.id} className="clickable" onClick={() => onFocus(c.limit.channel, c.t0, c.t1)}>
                  <td style={{ width: 64 }}><span className={`verdict-pill v-${c.passed === null ? "no_data" : c.passed ? "pass" : "fail"}`}>{c.passed === null ? "N/A" : c.passed ? "PASS" : "FAIL"}</span></td>
                  <td><span className="mono small">{c.test_point}</span> <span className="small">{c.test_point_title}</span>
                    <div className="mono small muted">{c.limit.channel} {limitText(c.limit)} · {c.detail}{c.t0 != null ? ` · at ${c.t0.toFixed(2)}–${c.t1?.toFixed(2)} s` : ""}</div></td>
                  <td className="right">{c.passed === false && canWrite && <button className="btn ghost small" onClick={(e) => { e.stopPropagation(); raise.mutate(c); }}>Raise finding</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      {run.events.length > 0 && (
        <section className="glass card">
          <div className="section-head"><h3>Events</h3><span className="muted small">{run.events.length} logged by the vehicle</span></div>
          <div className="events">
            {run.events.map((e, i) => (
              <div key={i} className={`event lvl-${e.level.toLowerCase()}`} onClick={() => onFocus("", e.t, e.t)}>
                <span className="mono small">{e.t.toFixed(2)}s</span><span className="lvl">{e.level}</span><span className="small">{e.text}</span>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
