import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { api } from "./auth";
import { Chan, Run } from "./lib";
import { openAuthed } from "./Verification";
import { Panel } from "./Views";
import { PanelFrame } from "./Workbook";

type Curve = { t: number[]; v: number[] };
type Metrics = { t_ignition_s: number; t_burnout_s: number; burn_time_s: number; total_impulse_ns: number; avg_thrust_n: number;
  peak_thrust_n: number; time_to_peak_s: number; baseline_n: number; end_residual_pct: number; propellant_kg: number | null;
  isp_s: number | null; motor_class: string };
type Check = { name: string; passed: boolean | null; detail: string };
type SF = { run: string; sha256: string; thrust_channel: string; metrics: Metrics; checks: Check[]; curve: Curve;
  psd: { fs_hz: number; f: number[]; p: number[]; dominant_hz: number | null } | null;
  pressure: { channel: string; unit: string; run: string; aligned_by: string; peak: number | null; avg: number | null; curve: Curve } | null };
type Cmp = { run_id: string; run: string; metrics: Metrics; curve: Curve }[];

/** A run gets the Static fire tab when a channel is measured in force units, or it is a RASP curve. Names alone
 * mislead: PX4 logs "cpuload" and unitless "vehicle_thrust_setpoint"; "kn" is knots, not kN. */
export const hasThrust = (run: Run, chans: Chan[]) =>
  run.format === "rasp" || chans.some((c) => ["N", "kN", "lbf", "kgf"].includes(c.unit));

const f = (v: number | null | undefined, d = 1, u = "") => (v == null ? "—" : `${v.toFixed(d)}${u ? ` ${u}` : ""}`);

/** Static fire: tared thrust + aligned chamber pressure from ignition, standard metrics, PSD / ringing, motor-to-motor. */
export function StaticFireTab({ run }: { run: Run & { program_id: string } }) {
  const [pRun, setPRun] = useState("");
  const [thr, setThr] = useState("5");
  const [prop, setProp] = useState("");
  const [cmp, setCmp] = useState<string[]>([]);
  const others = useQuery({ queryKey: ["runs", run.program_id], queryFn: () => api<Run[]>(`/programs/${run.program_id}/runs`) });
  const qs = new URLSearchParams({ threshold: String((Number(thr) || 5) / 100) });
  if (pRun) qs.set("pressure_run", pRun);
  if (Number(prop) > 0) qs.set("propellant_kg", prop);
  const sf = useQuery({ queryKey: ["static-fire", run.id, qs.toString()], queryFn: () => api<SF>(`/runs/${run.id}/static-fire?${qs}`), placeholderData: (p) => p });
  const compare = useQuery({ queryKey: ["sf-compare", run.id, cmp.join(",")], enabled: cmp.length > 0,
    queryFn: () => api<Cmp>(`/programs/${run.program_id}/static-fire/compare?runs=${[run.id, ...cmp].join(",")}`) });
  const ready = (others.data ?? []).filter((r) => r.id !== run.id && r.status === "ready");

  const m = sf.data?.metrics;
  const win: [number, number] = m ? [-0.25 * m.burn_time_s, 1.35 * m.burn_time_s] : [0, 1];
  const rows = useMemo(() => {
    if (!sf.data) return [];
    const r = [{ title: "Thrust (tared)", unit: "N", lines: [{ label: sf.data.thrust_channel, ...sf.data.curve }] }];
    if (sf.data.pressure) r.push({ title: "Chamber pressure", unit: sf.data.pressure.unit, lines: [{ label: sf.data.pressure.channel, ...sf.data.pressure.curve }] });
    return r;
  }, [sf.data]);
  const spec = sf.data?.psd;
  const psdLines = useMemo(() => {
    if (!spec) return [];
    const keep = spec.f.map((_, i) => i).filter((i) => spec.f[i] > 0 && spec.p[i] > 0);
    return [{ label: "Thrust PSD", t: keep.map((i) => spec.f[i]), v: keep.map((i) => spec.p[i]) }];
  }, [spec]);

  if (sf.error) return <p className="glass card error">{(sf.error as Error).message}</p>;
  if (!sf.data || !m) return <div className="wb-panel skeleton" style={{ height: 320 }} />;
  const pz = sf.data.pressure;
  const tiles: [string, string, string?][] = [
    ["Motor class", m.motor_class, "share of the impulse class + average thrust"],
    ["Total impulse", f(m.total_impulse_ns, 1, "N·s")], ["Burn time", f(m.burn_time_s, 3, "s"), `above ${thr} % of peak`],
    ["Average thrust", f(m.avg_thrust_n, 1, "N")], ["Peak thrust", f(m.peak_thrust_n, 1, "N"), `${f(m.time_to_peak_s, 3, "s")} after ignition`],
    ["Specific impulse", m.isp_s ? f(m.isp_s, 1, "s") : "—", m.propellant_kg ? `${m.propellant_kg} kg propellant` : "enter propellant mass"],
    ...(pz ? [["Peak chamber pressure", f(pz.peak, 2, pz.unit), `aligned by ${pz.aligned_by}`], ["Average chamber pressure", f(pz.avg, 2, pz.unit)]] as [string, string, string?][] : []),
  ];
  const band = [{ t0: 0, t1: m.burn_time_s, label: "Burn", color: "#f47230" }];

  return (
    <>
      <div className="sf-controls">
        <label>Chamber pressure from<select value={pRun} onChange={(e) => setPRun(e.target.value)} aria-label="Pressure source">
          <option value="">this run</option>
          {ready.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
        <label>Burn threshold<span><input type="number" min={1} max={50} value={thr} onChange={(e) => setThr(e.target.value)} aria-label="Burn threshold %" /> % of peak</span></label>
        <label>Propellant mass<span><input type="number" step="any" min={0} value={prop} onChange={(e) => setProp(e.target.value)} placeholder={m.propellant_kg ? String(m.propellant_kg) : "kg"} aria-label="Propellant mass kg" /> kg</span></label>
        <span style={{ flex: 1 }} />
        <button className="btn ghost small" onClick={() => openAuthed(`/runs/${run.id}/static-fire/report?${qs}`)}>Static fire report</button>
      </div>
      <div className="tiles sf-tiles">
        {tiles.map(([l, v, sub]) => <div key={l} className="tile"><div className="tile-label">{l}</div><div className="tile-value">{v}</div>{sub && <div className="small muted">{sub}</div>}</div>)}
      </div>
      <Panel title="Static fire · t = 0 at ignition" rows={rows} x={win} xUnit="s" bands={band} height={170} />
      <div className="panel-grid">
        <PanelFrame title="Checks">
          <div className="sf-checks">
            {sf.data.checks.map((c) => (
              <div key={c.name} className="small">
                <span className={`stat-icon ${c.passed ? "s-good" : c.passed === false ? "s-critical" : "s-warning"}`}>{c.passed ? "✓" : c.passed === false ? "✕" : "–"}</span>
                <b>{c.passed ? "Pass" : c.passed === false ? "Fail" : "N/A"}</b> · {c.name}<div className="muted">{c.detail}</div>
              </div>))}
          </div>
        </PanelFrame>
        {spec && psdLines.length > 0
          ? <Panel title={`Thrust spectrum (PSD) · dominant ${f(spec.dominant_hz, 1, "Hz")}`} lines={psdLines} x={[0, spec.fs_hz / 2]} xUnit="Hz" unit="N²/Hz" yLog height={200} />
          : <PanelFrame title="Thrust spectrum"><p className="muted small" style={{ padding: 12 }}>Too few samples during the burn for a spectrum (needs ≥ 64).</p></PanelFrame>}
      </div>
      <PanelFrame title="Motor-to-motor compare" actions={<span className="muted small">each curve from its own ignition</span>}>
        <div className="sf-cmp-pick">
          {ready.map((r) => (
            <label key={r.id} className="small"><input type="checkbox" checked={cmp.includes(r.id)} onChange={(e) => setCmp((c) => e.target.checked ? [...c, r.id].slice(0, 7) : c.filter((x) => x !== r.id))} /> {r.name}</label>
          ))}
          {!ready.length && <span className="muted small">Upload other firings to this program to compare them here.</span>}
        </div>
        {compare.data && <>
          <Panel title="Thrust from ignition" x={[-0.1, Math.max(...compare.data.map((c) => c.metrics.burn_time_s)) * 1.3]} xUnit="s" unit="N" height={220}
            lines={compare.data.map((c) => ({ label: c.run, ...c.curve }))} />
          <div className="table-wrap"><table>
            <thead><tr><th>Firing</th><th>Class</th><th className="right">Impulse N·s</th><th className="right">Burn s</th><th className="right">Avg N</th><th className="right">Peak N</th><th className="right">Δ impulse</th></tr></thead>
            <tbody>{compare.data.map((c) => (
              <tr key={c.run_id}><td>{c.run}</td><td className="mono small">{c.metrics.motor_class}</td>
                <td className="mono small right">{f(c.metrics.total_impulse_ns)}</td><td className="mono small right">{f(c.metrics.burn_time_s, 3)}</td>
                <td className="mono small right">{f(c.metrics.avg_thrust_n)}</td><td className="mono small right">{f(c.metrics.peak_thrust_n)}</td>
                <td className="mono small right">{f(100 * (c.metrics.total_impulse_ns / compare.data![0].metrics.total_impulse_ns - 1), 1, "%")}</td></tr>))}
            </tbody></table></div>
        </>}
      </PanelFrame>
    </>
  );
}
