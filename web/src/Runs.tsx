import "uplot/dist/uPlot.min.css";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DragEvent, FormEvent, KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";

import { api, oidc } from "./auth";
import { ago, Asset, Chan, fmtBytes, fmtDur, go, Run, toast } from "./lib";

type Series = { t: number[]; min: number[]; max: number[] };
type RunDetail = Run & { channels: Chan[] };
type DataResp = { t0: number; t1: number; channels: Record<string, Series> };

const ACCEPT = ".csv,.ulg,.tlog,.log,.blf";
const isCan = (name: string) => /\.(log|blf)$/i.test(name);

/** XHR (not fetch) so we get upload progress for multi-GB files. */
async function uploadRun(programId: string, file: File, dbc: File | null, onProgress: (pct: number) => void): Promise<Run> {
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
            <tr key={r.id} className={r.status === "ready" ? "clickable" : ""} onClick={() => r.status === "ready" && go(`/runs/${r.id}`)}>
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
  const [range, setRange] = useState<[number, number] | null>(null);
  const [compareId, setCompareId] = useState("");
  const chans = run.data?.channels ?? [];
  const byId = useMemo(() => Object.fromEntries(chans.map((c) => [c.id, c])), [chans]);

  useEffect(() => { // ?ch=<id> from search, else first two channels
    if (!chans.length || selected.length) return;
    const ch = new URLSearchParams(window.location.hash.split("?")[1]).get("ch");
    setSelected(ch && byId[ch] ? [ch] : chans.slice(0, 2).map((c) => c.id));
  }, [chans]); // eslint-disable-line react-hooks/exhaustive-deps

  // Compare: match channels by name in run B.
  const other = useQuery({ queryKey: ["run", compareId], enabled: !!compareId, queryFn: () => api<RunDetail>(`/runs/${compareId}`) });
  const bByName = useMemo(() => Object.fromEntries((other.data?.channels ?? []).map((c) => [c.name, c.id])), [other.data]);
  const bIds = selected.map((cid) => bByName[byId[cid]?.name]).filter(Boolean) as string[];

  const a = useRunData(id, selected, range);
  const b = useRunData(compareId || undefined, bIds, range);
  const toggle = (cid: string) => setSelected((s) => (s.includes(cid) ? s.filter((x) => x !== cid) : [...s, cid].slice(-8)));
  const shown = chans.filter((c) => c.name.toLowerCase().includes(filter.toLowerCase()));
  const r = run.data;

  return (
    <>
      <div className="crumbs muted small">
        <a href="#/programs">Programs</a> / <a href={`#/programs/${r?.program_id ?? ""}`}>{program.data?.name ?? "…"}</a> / <span>{r?.name}</span>
      </div>
      <header className="page-head">
        <h2>{r?.name}</h2>
        <span className="muted mono small">{r && `${fmtDur(r.duration_s)} · ${chans.length} channels · ${r.format} · sha256 ${r.sha256.slice(0, 10)}…`}</span>
        <div className="head-actions">
          <select value={compareId} onChange={(e) => setCompareId(e.target.value)} title="Overlay another run (channels matched by name)">
            <option value="">Compare with…</option>
            {siblings.data?.filter((x) => x.id !== id && x.status === "ready").map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
          {range && <button className="btn ghost small" onClick={() => setRange(null)}>Reset zoom</button>}
        </div>
      </header>
      {r && <RunMeta run={r} canWrite={canWriteFor(r.program_id)} />}
      <div className="run-layout">
        <aside className="glass card chan-list">
          <input placeholder={`Search ${chans.length} channels`} value={filter} onChange={(e) => setFilter(e.target.value)} />
          <div className="chan-scroll">
            {shown.map((c) => (
              <label key={c.id} className={selected.includes(c.id) ? "chan on" : "chan"} title={`min ${c.v_min.toPrecision(4)} · max ${c.v_max.toPrecision(4)} · ${c.sample_count.toLocaleString()} samples`}>
                <input type="checkbox" checked={selected.includes(c.id)} onChange={() => toggle(c.id)} />
                <span className="mono small">{c.name}</span>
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
                x={[a.data!.t0, a.data!.t1]} onZoom={setRange} />
            ) : null;
          })}
        </div>
      </div>
    </>
  );
}

function RunMeta({ run, canWrite }: { run: RunDetail; canWrite: boolean }) {
  const qc = useQueryClient();
  const assets = useQuery({ queryKey: ["assets"], queryFn: () => api<Asset[]>("/assets") });
  const [notes, setNotes] = useState(run.notes);
  const [tag, setTag] = useState("");
  useEffect(() => setNotes(run.notes), [run.notes]);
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

function Chart({ title, unit, s, sB, x, onZoom }: { title: string; unit: string; s: Series; sB?: Series; x: [number, number]; onZoom: (r: [number, number]) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);
  const zoom = useRef(onZoom);
  zoom.current = onZoom;
  const compare = !!sB;

  useEffect(() => {
    const axis = { stroke: "#8b919a", grid: { stroke: "rgba(255,255,255,0.06)" }, ticks: { stroke: "rgba(255,255,255,0.08)" }, font: "11px JetBrains Mono" };
    const fmt = (_u: uPlot, v: number | null) => (v == null ? "—" : v.toPrecision(6));
    const series: uPlot.Series[] = [
      { label: "t [s]", value: (_u, v) => (v == null ? "—" : v.toFixed(3)) },
      { label: "min", stroke: "#ff3b30", width: 1.25, value: fmt },
      { label: "max", stroke: "#ff3b30", width: 1.25, value: fmt },
    ];
    const bands: uPlot.Band[] = [{ series: [2, 1], fill: "rgba(255,59,48,0.18)" }];
    if (compare) {
      series.push({ label: "B min", stroke: "#0a84ff", width: 1.25, value: fmt, spanGaps: true }, { label: "B max", stroke: "#0a84ff", width: 1.25, value: fmt, spanGaps: true });
      series[1].spanGaps = series[2].spanGaps = true;
      bands.push({ series: [4, 3], fill: "rgba(10,132,255,0.18)" });
    }
    plot.current = new uPlot({
      width: el.current!.clientWidth, height: 200,
      cursor: { sync: { key: "run" }, drag: { x: true, y: false, setScale: false } },
      scales: { x: { time: false } },
      legend: { show: true, live: true },
      axes: [{ ...axis }, { ...axis, size: 64 }],
      series, bands,
      hooks: {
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

  return (
    <div className="glass card chart">
      <div className="chart-title"><span className="mono">{title}</span>{unit && <span className="muted small"> [{unit}]</span>}</div>
      <div ref={el} />
    </div>
  );
}
