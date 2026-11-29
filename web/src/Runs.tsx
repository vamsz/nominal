import "uplot/dist/uPlot.min.css";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";

import { api, oidc } from "./auth";

type Run = {
  id: string; name: string; status: "queued" | "parsing" | "ready" | "failed"; error: string; filename: string;
  format: string; sha256: string; size_bytes: number; duration_s: number | null; sample_count: number; created_at: string;
  duplicate?: boolean;
};
type Chan = { id: string; name: string; unit: string; sample_count: number; v_min: number; v_max: number };
type Series = { t: number[]; min: number[]; max: number[] };

const fmtBytes = (n: number) => (n > 1e9 ? `${(n / 1e9).toFixed(2)} GB` : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${(n / 1e3).toFixed(0)} KB`);
const fmtDur = (s: number | null) => (s == null ? "—" : s > 3600 ? `${(s / 3600).toFixed(1)} h` : s > 60 ? `${(s / 60).toFixed(1)} min` : `${s.toFixed(1)} s`);

const ACCEPT = ".csv,.ulg,.tlog,.log,.blf";
const isCan = (name: string) => /\.(log|blf)$/i.test(name);

async function uploadRun(programId: string, file: File, name: string, dbc: File | null): Promise<Run> {
  const user = await oidc.getUser();
  const body = new FormData();
  body.append("file", file);
  body.append("name", name);
  if (dbc) body.append("dbc", dbc);
  const res = await fetch(`/api/programs/${programId}/runs`, { method: "POST", body, headers: { authorization: `Bearer ${user?.access_token}` } });
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail ?? res.statusText);
  return res.json();
}

export function RunsSection({ programId, canWrite, open }: { programId: string; canWrite: boolean; open: (id: string) => void }) {
  const qc = useQueryClient();
  const runs = useQuery({
    queryKey: ["runs", programId],
    queryFn: () => api<Run[]>(`/programs/${programId}/runs`),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "queued" || r.status === "parsing") ? 1500 : false),
  });
  const upload = useMutation({
    mutationFn: ({ file, name, dbc }: { file: File; name: string; dbc: File | null }) => uploadRun(programId, file, name, dbc),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["runs", programId] }),
  });

  const [needsDbc, setNeedsDbc] = useState(false);

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const file = f.get("file") as File;
    const dbc = f.get("dbc") as File | null;
    if (file?.size) upload.mutate({ file, name: String(f.get("name") ?? ""), dbc: dbc?.size ? dbc : null });
    e.currentTarget.reset();
    setNeedsDbc(false);
  }

  return (
    <section className="glass card">
      <h3>Runs</h3>
      {canWrite && (
        <form className="row" onSubmit={submit}>
          <input name="file" type="file" accept={ACCEPT} required onChange={(e) => setNeedsDbc(isCan(e.target.files?.[0]?.name ?? ""))} />
          {needsDbc && <label className="muted small">DBC <input name="dbc" type="file" accept=".dbc" required /></label>}
          <input name="name" placeholder="Run name (optional)" maxLength={200} />
          <button className="btn primary" disabled={upload.isPending}>{upload.isPending ? "Uploading…" : "Upload"}</button>
        </form>
      )}
      {upload.error && <p className="error">{upload.error.message}</p>}
      {upload.data?.duplicate && <p className="muted">Same file already uploaded — opened existing run.</p>}
      <table>
        <thead><tr><th>Run</th><th>Status</th><th>Duration</th><th>Samples</th><th>Size</th><th>Uploaded</th></tr></thead>
        <tbody>
          {runs.data?.map((r) => (
            <tr key={r.id} className={r.status === "ready" ? "clickable" : ""} onClick={() => r.status === "ready" && open(r.id)}>
              <td>
                <div>{r.name}</div>
                <div className="muted mono small">{r.filename} · {r.format}</div>
              </td>
              <td title={r.error}><span className={`pill status-${r.status}`}>{r.status}</span></td>
              <td className="mono small">{fmtDur(r.duration_s)}</td>
              <td className="mono small">{r.sample_count.toLocaleString()}</td>
              <td className="mono small">{fmtBytes(r.size_bytes)}</td>
              <td className="mono small muted">{new Date(r.created_at).toLocaleString()}</td>
            </tr>
          ))}
          {runs.data?.length === 0 && <tr><td colSpan={6} className="muted">No runs yet. Upload CSV, PX4 .ulg, MAVLink .tlog, or CAN .log/.blf (+ DBC).</td></tr>}
        </tbody>
      </table>
    </section>
  );
}

export function RunView({ id, back }: { id: string; back: () => void }) {
  const run = useQuery({ queryKey: ["run", id], queryFn: () => api<Run & { channels: Chan[] }>(`/runs/${id}`) });
  const [selected, setSelected] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [range, setRange] = useState<[number, number] | null>(null);
  const chans = run.data?.channels ?? [];
  const byId = useMemo(() => Object.fromEntries(chans.map((c) => [c.id, c])), [chans]);

  useEffect(() => { // start with the first two channels so there's something to look at
    if (chans.length && !selected.length) setSelected(chans.slice(0, 2).map((c) => c.id));
  }, [chans]); // eslint-disable-line react-hooks/exhaustive-deps

  const data = useQuery({
    queryKey: ["data", id, selected, range],
    enabled: selected.length > 0,
    placeholderData: keepPreviousData,
    queryFn: () => {
      const p = new URLSearchParams({ channels: selected.join(","), max_points: "1500" });
      if (range) { p.set("t0", String(range[0])); p.set("t1", String(range[1])); }
      return api<{ t0: number; t1: number; channels: Record<string, Series> }>(`/runs/${id}/data?${p}`);
    },
  });

  const toggle = (cid: string) => setSelected((s) => (s.includes(cid) ? s.filter((x) => x !== cid) : [...s, cid].slice(-8)));
  const shown = chans.filter((c) => c.name.toLowerCase().includes(filter.toLowerCase()));

  return (
    <>
      <header className="page-head">
        <button className="btn ghost small" onClick={back}>← Runs</button>
        <h2>{run.data?.name}</h2>
        <span className="muted mono small">{run.data && `${fmtDur(run.data.duration_s)} · ${chans.length} channels · sha256 ${run.data.sha256.slice(0, 12)}…`}</span>
        {range && <button className="btn ghost small" onClick={() => setRange(null)}>Reset zoom</button>}
      </header>
      <div className="run-layout">
        <aside className="glass card chan-list">
          <input placeholder={`Search ${chans.length} channels`} value={filter} onChange={(e) => setFilter(e.target.value)} />
          <div className="chan-scroll">
            {shown.map((c) => (
              <label key={c.id} className={selected.includes(c.id) ? "chan on" : "chan"}>
                <input type="checkbox" checked={selected.includes(c.id)} onChange={() => toggle(c.id)} />
                <span className="mono small">{c.name}</span>
                {c.unit && <span className="muted small">{c.unit}</span>}
              </label>
            ))}
          </div>
        </aside>
        <div className="charts">
          {!selected.length && <p className="glass card muted">Pick channels on the left. Drag on a chart to zoom — all charts follow.</p>}
          {selected.map((cid) => {
            const s = data.data?.channels[cid];
            return s && byId[cid] ? (
              <Chart key={cid} title={byId[cid].name} unit={byId[cid].unit} s={s} x={[data.data!.t0, data.data!.t1]} onZoom={setRange} />
            ) : null;
          })}
        </div>
      </div>
    </>
  );
}

function Chart({ title, unit, s, x, onZoom }: { title: string; unit: string; s: Series; x: [number, number]; onZoom: (r: [number, number]) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);
  const zoom = useRef(onZoom);
  zoom.current = onZoom;

  useEffect(() => {
    const axis = { stroke: "#8b919a", grid: { stroke: "rgba(255,255,255,0.06)" }, ticks: { stroke: "rgba(255,255,255,0.08)" }, font: "11px JetBrains Mono" };
    const opts: uPlot.Options = {
      width: el.current!.clientWidth, height: 190,
      cursor: { sync: { key: "run" }, drag: { x: true, y: false, setScale: false } },
      scales: { x: { time: false } },
      legend: { show: false },
      axes: [{ ...axis, label: "t [s]", labelFont: "11px Inter Variable", labelSize: 18 }, { ...axis, size: 60 }],
      series: [{}, { stroke: "#ff3b30", width: 1.25 }, { stroke: "#ff3b30", width: 1.25 }],
      bands: [{ series: [2, 1], fill: "rgba(255,59,48,0.18)" }],
      hooks: {
        setSelect: [(u) => {
          if (u.select.width < 4) return;
          const a = u.posToVal(u.select.left, "x"), b = u.posToVal(u.select.left + u.select.width, "x");
          u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
          zoom.current([a, b]);
        }],
      },
    };
    plot.current = new uPlot(opts, [[], [], []], el.current!);
    const ro = new ResizeObserver(() => plot.current?.setSize({ width: el.current!.clientWidth, height: 190 }));
    ro.observe(el.current!);
    return () => { ro.disconnect(); plot.current?.destroy(); };
  }, []);

  useEffect(() => {
    const u = plot.current!;
    u.setData([s.t, s.min, s.max], false);
    u.setScale("x", { min: x[0], max: x[1] });
  }, [s, x]);

  return (
    <div className="glass card chart">
      <div className="chart-title"><span className="mono">{title}</span>{unit && <span className="muted small"> [{unit}]</span>}</div>
      <div ref={el} />
    </div>
  );
}
