import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import uPlot from "uplot";

import { api } from "./auth";
import { Chan } from "./lib";

// Series colours: Apple dark-mode system palette. Estimate = blue, setpoint = orange (stepped), like the tools engineers know.
export const PALETTE = ["#0a84ff", "#ff9f0a", "#30d158", "#bf5af2", "#64d2ff", "#ffd60a", "#ff375f", "#ac8e68"];

export type Line = { label: string; t: number[]; v: (number | null)[]; step?: boolean };
export type Band = { t0: number; t1: number; label: string; color: string; bottom?: boolean };

const AXIS = { stroke: "#8e8e93", grid: { stroke: "rgba(255,255,255,0.06)" }, ticks: { stroke: "rgba(255,255,255,0.08)" }, font: "11px Geist Mono Variable" };
const mmss = (v: number) => { const s = Math.max(0, v); return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`; };

/** Multi-series engineering plot: legend, units, synced cursor, drag-to-zoom, optional flight-mode bands. */
export function Panel({ title, unit, lines, x, bands, onZoom, live, height = 220 }: {
  title: string; unit?: string; lines: Line[]; x: [number, number]; bands?: Band[]; onZoom?: (r: [number, number]) => void; live?: boolean; height?: number;
}) {
  const el = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);
  const zoom = useRef(onZoom);
  zoom.current = onZoom;
  const bandsRef = useRef(bands);
  bandsRef.current = bands;
  const shape = lines.map((l) => l.label + (l.step ? "~" : "")).join("|");

  useEffect(() => {
    const fmt = (_u: uPlot, v: number | null) => (v == null ? "—" : Math.abs(v) >= 1e5 ? v.toExponential(3) : v.toPrecision(5));
    plot.current = new uPlot({
      width: el.current!.clientWidth, height,
      cursor: { sync: { key: live ? "live" : "run" }, drag: { x: !live, y: false, setScale: false } },
      scales: { x: { time: !!live } },
      legend: { show: true, live: true },
      axes: [{ ...AXIS, ...(live ? {} : { values: (_u: uPlot, ticks: number[]) => ticks.map(mmss) }) }, { ...AXIS, size: 60 }],
      series: [
        { label: live ? "time" : "t", value: (_u, v) => (v == null ? "—" : live ? new Date(v * 1000).toLocaleTimeString() : `${mmss(v)}.${String(Math.floor((v % 1) * 1000)).padStart(3, "0")}`) },
        ...lines.map((l, i) => ({ label: l.label, stroke: PALETTE[i % PALETTE.length], width: 1.4, value: fmt, spanGaps: true,
          ...(l.step ? { paths: uPlot.paths.stepped!({ align: 1 }) } : {}) })),
      ],
      hooks: {
        drawClear: [(u) => { // flight-mode bands behind the data, labelled like PX4 Flight Review
          const ctx = u.ctx, top = u.bbox.top, h = u.bbox.height;
          ctx.save();
          ctx.font = `${10 * devicePixelRatio}px Geist Variable`;
          for (const b of bandsRef.current ?? []) {
            const a = Math.max(u.bbox.left, u.valToPos(b.t0, "x", true)), z = Math.min(u.bbox.left + u.bbox.width, u.valToPos(b.t1, "x", true));
            if (z <= a) continue;
            ctx.fillStyle = b.color + "1f";
            ctx.fillRect(a, top, z - a, h);
            const y = b.bottom ? top + h - 5 * devicePixelRatio : top + 12 * devicePixelRatio; // modes on top, procedure steps below
            if (z - a > 24 * devicePixelRatio) { // label clipped to its own band
              ctx.save(); ctx.beginPath(); ctx.rect(a, top, z - a, h); ctx.clip();
              ctx.textAlign = "left"; ctx.textBaseline = "alphabetic"; ctx.fillStyle = b.color + "cc";
              ctx.fillText(b.label, a + 4 * devicePixelRatio, y); ctx.restore();
            }
          }
          ctx.restore();
        }],
        setCursor: [(u) => { // the map follows the plot cursor (same time base: run-relative s, or epoch s when live)
          const left = u.cursor.left ?? -1;
          if (left >= 0) window.dispatchEvent(new CustomEvent("redline:cursor", { detail: { t: u.posToVal(left, "x"), live: !!live } }));
        }],
        setSelect: [(u) => {
          if (u.select.width < 4) return;
          const a = u.posToVal(u.select.left, "x"), b = u.posToVal(u.select.left + u.select.width, "x");
          u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
          zoom.current?.([a, b]);
        }],
      },
    }, [[], ...lines.map(() => [])] as unknown as uPlot.AlignedData, el.current!);
    const ro = new ResizeObserver(() => plot.current?.setSize({ width: el.current!.clientWidth, height }));
    ro.observe(el.current!);
    return () => { ro.disconnect(); plot.current?.destroy(); };
  }, [shape, live, height]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const u = plot.current;
    if (!u) return;
    const data = lines.length ? uPlot.join(lines.map((l) => [l.t, l.v] as uPlot.AlignedData)) : [[]];
    u.setData(data as uPlot.AlignedData, false);
    u.setScale("x", { min: x[0], max: x[1] });
  }, [lines, x]);

  return (
    <div className="glass card chart">
      <div className="chart-title"><span>{title}</span>{unit && <span className="muted small"> [{unit}]</span>}</div>
      <div ref={el} />
    </div>
  );
}

// ---------- preset views: what the source software shows, resolved against the channels a run actually has ----------

type PanelDef = { title: string; unit?: string; series: [string, string, ("step" | undefined)?][]; dropConstant?: boolean };
const xyz = (base: string, labels = ["X", "Y", "Z"]) => labels.map((l, i) => [`${base}[${i}]`, l] as [string, string]);

// PX4 Flight Review's standard set (alternatives separated by "|": newer/older PX4 topic names).
export const PX4_PANELS: PanelDef[] = [
  { title: "Altitude estimate", unit: "m", series: [["vehicle_gps_position.altitude_msl_m|sensor_gps.altitude_msl_m", "GPS altitude (MSL)"], ["vehicle_air_data.baro_alt_meter", "Barometer altitude"], ["vehicle_global_position.alt", "Fused altitude estimate"]] },
  ...(["Roll", "Pitch", "Yaw"] as const).map((a): PanelDef => ({ title: `${a} angle`, unit: "deg", series: [[`vehicle_attitude.${a.toLowerCase()}_deg`, `${a} estimated`], [`vehicle_attitude_setpoint.${a.toLowerCase()}_deg`, `${a} setpoint`, "step"]] })),
  ...(["Roll", "Pitch", "Yaw"] as const).map((a): PanelDef => ({ title: `${a} angular rate`, unit: "deg/s", series: [[`vehicle_angular_velocity.${a.toLowerCase()}_rate_deg`, `${a} rate estimated`], [`vehicle_rates_setpoint.${a.toLowerCase()}_rate_deg`, `${a} rate setpoint`, "step"]] })),
  ...(["x", "y", "z"] as const).map((a): PanelDef => ({ title: `Local position ${a.toUpperCase()}`, unit: "m", series: [[`vehicle_local_position.${a}`, "Estimated"], [`vehicle_local_position_setpoint.${a}`, "Setpoint", "step"]] })),
  { title: "Velocity", unit: "m/s", series: [["vehicle_local_position.vx", "X"], ["vehicle_local_position.vy", "Y"], ["vehicle_local_position.vz", "Z"]] },
  { title: "Manual control inputs", series: [["manual_control_setpoint.roll|manual_control_setpoint.y", "Roll"], ["manual_control_setpoint.pitch|manual_control_setpoint.x", "Pitch"], ["manual_control_setpoint.yaw|manual_control_setpoint.r", "Yaw"], ["manual_control_setpoint.throttle|manual_control_setpoint.z", "Throttle"]] },
  { title: "Actuator outputs", series: Array.from({ length: 8 }, (_, i) => [`actuator_outputs.output[${i}]`, `Output ${i}`] as [string, string]), dropConstant: true },
  { title: "Raw acceleration", unit: "m/s²", series: xyz("sensor_combined.accelerometer_m_s2") },
  { title: "Raw angular speed (gyroscope)", unit: "rad/s", series: xyz("sensor_combined.gyro_rad") },
  { title: "Vibration metrics", series: [["vehicle_imu_status.accel_vibration_metric", "Accel vibration"], ["vehicle_imu_status.gyro_vibration_metric", "Gyro vibration"]] },
  { title: "Battery", unit: "V · A", series: [["battery_status.voltage_v", "Voltage [V]"], ["battery_status.current_a", "Current [A]"]] },
  { title: "GPS uncertainty", unit: "m", series: [["vehicle_gps_position.eph|sensor_gps.eph", "Horizontal (eph)"], ["vehicle_gps_position.epv|sensor_gps.epv", "Vertical (epv)"]] },
  { title: "GPS satellites used", series: [["vehicle_gps_position.satellites_used|sensor_gps.satellites_used", "Satellites"]] },
  { title: "CPU & RAM", series: [["cpuload.load", "CPU load"], ["cpuload.ram_usage", "RAM usage"]] },
  // MAVLink telemetry (.tlog / live UDP)
  { title: "Attitude", unit: "rad", series: [["ATTITUDE.roll", "Roll"], ["ATTITUDE.pitch", "Pitch"], ["ATTITUDE.yaw", "Yaw"]] },
  { title: "Altitude", unit: "m", series: [["VFR_HUD.alt", "VFR HUD altitude"]] },
  { title: "Speed", unit: "m/s", series: [["VFR_HUD.groundspeed", "Ground speed"], ["VFR_HUD.airspeed", "Air speed"], ["VFR_HUD.climb", "Climb rate"]] },
  { title: "Battery (MAVLink)", unit: "mV", series: [["SYS_STATUS.voltage_battery", "Voltage"]] },
];

export type ResolvedPanel = { title: string; unit?: string; series: { chan: Chan; label: string; step: boolean }[] };

export function resolvePanels(chans: Chan[]): ResolvedPanel[] {
  const byName = new Map(chans.map((c) => [c.name, c]));
  return PX4_PANELS.map((p) => ({
    title: p.title, unit: p.unit,
    series: p.series.flatMap(([names, label, step]) => {
      const c = names.split("|").map((n) => byName.get(n)).find(Boolean);
      return c && !(p.dropConstant && c.v_min === c.v_max) ? [{ chan: c, label, step: step === "step" }] : [];
    }),
  })).filter((p) => p.series.length > 0);
}

// PX4 vehicle_status.nav_state → flight mode (src/modules/commander, navigation_state enum).
const NAV_STATE: Record<number, string> = {
  0: "Manual", 1: "Altitude", 2: "Position", 3: "Mission", 4: "Hold", 5: "Return", 6: "RC recovery", 7: "Return (GPS loss)",
  8: "Land (engine fail)", 9: "Land (GPS fail)", 10: "Acro", 12: "Descend", 13: "Termination", 14: "Offboard", 15: "Stabilized",
  17: "Takeoff", 18: "Land", 19: "Follow target", 20: "Precision land", 21: "Orbit", 22: "VTOL takeoff",
};
const MODE_COLORS = ["#0a84ff", "#30d158", "#bf5af2", "#ff9f0a", "#64d2ff", "#ffd60a", "#ff375f", "#ac8e68"];

export function modeBands(t: number[], v: number[]): Band[] {
  const out: Band[] = [];
  for (let i = 0; i < t.length; i++) {
    const m = Math.round(v[i]);
    const last = out[out.length - 1];
    if (last && last.label === (NAV_STATE[m] ?? `Mode ${m}`)) { last.t1 = t[i]; continue; }
    if (last) last.t1 = t[i];
    out.push({ t0: t[i], t1: t[i], label: NAV_STATE[m] ?? `Mode ${m}`, color: MODE_COLORS[m % MODE_COLORS.length] });
  }
  return out;
}

type Series = { t: number[]; min: number[]; max: number[] };
type DataResp = { t0: number; t1: number; channels: Record<string, Series> };

/** Min/max buckets → one line that keeps every spike (min then max per bucket). */
export function envelope(s: Series): { t: number[]; v: number[] } {
  const t: number[] = [], v: number[] = [];
  for (let i = 0; i < s.t.length; i++) {
    t.push(s.t[i]); v.push(s.min[i]);
    if (s.max[i] !== s.min[i]) { t.push(s.t[i] + 1e-6); v.push(s.max[i]); }
  }
  return { t, v };
}

function ReportPanel({ runId, panel, range, bands, onZoom }: { runId: string; panel: ResolvedPanel; range: [number, number] | null; bands: Band[]; onZoom: (r: [number, number]) => void }) {
  const ids = panel.series.map((s) => s.chan.id);
  const q = useQuery({
    queryKey: ["data", runId, ids, range],
    queryFn: () => {
      const p = new URLSearchParams({ channels: ids.join(","), max_points: "1200" });
      if (range) { p.set("t0", String(range[0])); p.set("t1", String(range[1])); }
      return api<DataResp>(`/runs/${runId}/data?${p}`);
    },
    placeholderData: (prev) => prev,
  });
  const lines = useMemo(() => panel.series.map((s) => {
    const d = q.data?.channels[s.chan.id];
    return { label: s.label, step: s.step, ...(d ? envelope(d) : { t: [], v: [] }) };
  }), [q.data, panel]);
  if (!q.data) return <div className="glass card chart skeleton" style={{ height: 270 }} />;
  // Unzoomed: fit the panel's own data (PX4 logs boot-only topics for minutes before flight topics start).
  const ts = lines.flatMap((l) => (l.t.length ? [l.t[0], l.t[l.t.length - 1]] : []));
  const x: [number, number] = range || !ts.length ? [q.data.t0, q.data.t1] : [Math.min(...ts), Math.max(...ts)];
  return <Panel title={panel.title} unit={panel.unit} lines={lines} x={x} bands={bands} onZoom={onZoom} />;
}

/** The flight report a PX4 user expects (Flight Review layout), from any ULog / tlog in REDline. */
export function FlightReport({ runId, chans, range, onZoom, extraBands = [] }: { runId: string; chans: Chan[]; range: [number, number] | null; onZoom: (r: [number, number]) => void; extraBands?: Band[] }) {
  const panels = useMemo(() => resolvePanels(chans), [chans]);
  const nav = chans.find((c) => c.name === "vehicle_status.nav_state");
  const modes = useQuery({
    queryKey: ["modes", runId, nav?.id],
    enabled: !!nav,
    queryFn: () => api<DataResp>(`/runs/${runId}/data?channels=${nav!.id}&max_points=20000`),
  });
  const bands = useMemo(() => {
    const d = nav && modes.data?.channels[nav.id];
    return d ? modeBands(d.t, d.min) : [];
  }, [modes.data, nav]);
  const legend = [...new Map(bands.map((b) => [b.label, b.color])).entries()];
  return (
    <div className="charts">
      {legend.length > 0 && (
        <div className="legend-bar small">
          <span className="muted">Flight modes</span>
          {legend.map(([l, c]) => <span key={l} className="mode-chip"><span className="sw" style={{ background: c }} />{l}</span>)}
        </div>
      )}
      {panels.map((p) => <ReportPanel key={p.title} runId={runId} panel={p} range={range} bands={[...bands, ...extraBands]} onZoom={onZoom} />)}
    </div>
  );
}
