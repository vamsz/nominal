import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";

import { api } from "./auth";
import { Chan } from "./lib";

// Series colours, fixed order (never cycled): light-surface categorical palette, validated for colour-blind separation
// (worst adjacent CVD dE 11.8 on white); legends + labels always on (relief rule for the lighter slots).
const LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]; // dark-surface column
export const palette = () => (document.documentElement.dataset.theme === "dark" ? DARK : LIGHT);

/** Every mounted recorded-run plot: the workbook timeline seeks them all to one time. */
export const plotRegistry = new Set<uPlot>();

/** Move every plot's cursor to t (s from run start); hidden / out-of-range plots are skipped. Map + value table
 * follow through the same "redline:cursor" event the plots emit. */
export function seekPlots(t: number) {
  let moved = false;
  for (const u of plotRegistry) {
    const { min, max } = u.scales.x;
    if (min == null || max == null || t < min || t > max || !u.over.isConnected) continue;
    u.setCursor({ left: u.valToPos(t, "x"), top: u.over.clientHeight / 2 });
    moved = true;
  }
  if (!moved) window.dispatchEvent(new CustomEvent("redline:cursor", { detail: { t, live: false } }));
}

export type Line = { label: string; t: number[]; v: (number | null)[]; step?: boolean };
export type Band = { t0: number; t1: number; label: string; color: string; bottom?: boolean };

const AXIS = { stroke: "#77777f", grid: { stroke: "rgba(128,128,128,0.14)", width: 1 }, ticks: { stroke: "rgba(128,128,128,0.3)", size: 4 }, font: "10.5px Geist Mono Variable", labelFont: "10.5px Geist Mono Variable" };
const mmss = (v: number) => { const s = Math.max(0, v); return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`; };
const TIME_INCRS = [0.001, 0.01, 0.1, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600, 86400];
const LEVEL_COLOR: Record<string, string> = { critical: "#e5484d", error: "#e5484d", redline: "#e5484d", warning: "#d28e05" };
const css = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
export type PlotEvent = { t: number; level: string; text: string };

/** Nominal-style time series chart: step / mode strip and event markers above the plot, wall-clock x axis,
 * axis label in the series colour, legend column on the right (row · axis · channels with the value at the cursor). */
export function Panel({ title, unit, lines, x, bands, onZoom, live, height = 220, caption, startEpoch, events }: {
  title: string; unit?: string; lines: Line[]; x: [number, number]; bands?: Band[]; onZoom?: (r: [number, number]) => void; live?: boolean; height?: number; caption?: string;
  startEpoch?: number | null; events?: PlotEvent[];
}) {
  const el = useRef<HTMLDivElement>(null);
  const vals = useRef<(HTMLSpanElement | null)[]>([]);
  const plot = useRef<uPlot | null>(null);
  const zoom = useRef(onZoom);
  zoom.current = onZoom;
  const bandsRef = useRef(bands);
  bandsRef.current = bands;
  const xWin = useRef(x);
  xWin.current = x;
  const evRef = useRef(events);
  evRef.current = events;
  const [hidden, setHidden] = useState<Set<number>>(new Set());
  const shape = lines.map((l) => l.label + (l.step ? "~" : "")).join("|");
  const strip = !!(bands?.length || events?.length);
  const colors = palette();

  useEffect(() => {
    const dpr = devicePixelRatio;
    const t0 = live ? 0 : startEpoch ?? null; // live x is epoch s; recorded x is run-relative s -> wall clock when the run knows its start
    const wall = (v: number) => new Date((t0! + v) * 1000).toISOString();
    const xAxis: uPlot.Axis = {
      ...AXIS, incrs: TIME_INCRS, space: 70,
      splits: t0 == null ? undefined : (_u, _i, min, max, incr) => { // ticks on round wall-clock times, like Nominal
        const out: number[] = [];
        for (let v = Math.ceil((t0 + min) / incr) * incr - t0; v <= max + 1e-9; v += incr) out.push(v);
        return out;
      },
      values: (_u, ticks, _i, _s, incr) => ticks.map((v) => t0 == null ? mmss(v) : wall(v).slice(11, incr < 1 ? 23 : 19)),
      ...(t0 != null ? { label: `${wall(xWin.current[0]).slice(0, 10)} UTC`, labelSize: 14, labelGap: 0 } : {}),
    };
    const one = lines.length === 1;
    const u = new uPlot({
      width: el.current!.clientWidth, height,
      padding: [strip ? 26 : 10, 12, 0, 0],
      cursor: { sync: { key: live ? "live" : "run" }, drag: { x: !live, y: false, setScale: false }, points: { size: 6 } },
      scales: { x: { time: false, range: () => [xWin.current[0], xWin.current[1]] } },
      legend: { show: false },
      axes: [{ ...xAxis, size: 28 },
        { ...AXIS, size: 54, label: `Axis 0${unit ? ` - ${unit}` : ""}`, labelSize: 16, labelGap: 2, ...(one ? { stroke: colors[0] } : {}) }],
      series: [{}, ...lines.map((l, i) => ({ label: l.label, stroke: colors[i % 8], width: 1.25, spanGaps: true,
        ...(l.step ? { paths: uPlot.paths.stepped!({ align: 1 }) } : {}) }))],
      hooks: {
        drawClear: [(u) => { // mode / step bands: faint fill behind the data
          const ctx = u.ctx, { top, height: h, left, width } = u.bbox;
          ctx.save();
          for (const b of bandsRef.current ?? []) {
            const a = Math.max(left, u.valToPos(b.t0, "x", true)), z = Math.min(left + width, u.valToPos(b.t1, "x", true));
            if (z > a) { ctx.fillStyle = b.color + "14"; ctx.fillRect(a, top, z - a, h); }
          }
          ctx.restore();
        }],
        draw: [(u) => { // the strip above the plot: labelled step boxes + event markers
          if (!strip) return;
          const ctx = u.ctx, { top, left, width, height: h } = u.bbox;
          const y = top - 22 * dpr, bh = 18 * dpr;
          ctx.save();
          ctx.font = `${10 * dpr}px Geist Variable`; ctx.textBaseline = "middle"; ctx.textAlign = "left";
          ctx.lineWidth = dpr;
          for (const b of bandsRef.current ?? []) {
            const a = Math.max(left, u.valToPos(b.t0, "x", true)), z = Math.min(left + width, u.valToPos(b.t1, "x", true));
            if (z - a < 2) continue;
            ctx.fillStyle = css("--glass-2") || "#eee"; ctx.fillRect(a, y, z - a, bh);
            ctx.strokeStyle = css("--line-2") || "#ccc"; ctx.strokeRect(a + 0.5, y + 0.5, z - a - 1, bh - 1);
            ctx.fillStyle = b.color; ctx.fillRect(a, y, 2 * dpr, bh);
            if (z - a > 30 * dpr) {
              ctx.save(); ctx.beginPath(); ctx.rect(a, y, z - a - 3 * dpr, bh); ctx.clip();
              ctx.fillStyle = css("--ink-2") || "#555"; ctx.fillText(b.label, a + 6 * dpr, y + bh / 2); ctx.restore();
            }
          }
          for (const e of evRef.current ?? []) {
            const px = u.valToPos(e.t, "x", true);
            if (px < left || px > left + width) continue;
            const c = LEVEL_COLOR[e.level] ?? (css("--ink-3") || "#888");
            ctx.strokeStyle = c + "88"; ctx.setLineDash([3 * dpr, 3 * dpr]);
            ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + h); ctx.stroke(); ctx.setLineDash([]);
            ctx.fillStyle = css("--panel") || "#fff"; ctx.strokeStyle = c;
            ctx.beginPath(); ctx.arc(px, y + bh / 2, 5 * dpr, 0, 7); ctx.fill(); ctx.stroke();
            ctx.fillStyle = c; ctx.beginPath(); ctx.arc(px, y + bh / 2, 2 * dpr, 0, 7); ctx.fill();
          }
          ctx.restore();
        }],
        setCursor: [(u) => {
          const idx = u.cursor.idx;
          lines.forEach((_, i) => { // legend column shows the value under the cursor (nearest earlier real sample)
            const d = u.data[i + 1] as (number | null)[];
            let j = idx ?? -1;
            while (j > 0 && d[j] == null) j--;
            const v = j >= 0 ? d[j] : null;
            const span = vals.current[i];
            if (span) span.textContent = v == null ? "" : Math.abs(v) >= 1e5 ? v.toExponential(3) : String(+v.toPrecision(5));
          });
          const left = u.cursor.left ?? -1; // the map + value table follow the plot cursor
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
    plot.current = u;
    if (!live) plotRegistry.add(u);
    const ro = new ResizeObserver(() => plot.current?.setSize({ width: el.current!.clientWidth, height }));
    ro.observe(el.current!);
    return () => { ro.disconnect(); plotRegistry.delete(u); u.destroy(); };
  }, [shape, live, height, strip, startEpoch, unit]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { // data, also right after the plot is (re)built: bands / start time arriving later rebuild it
    const u = plot.current;
    if (!u) return;
    const data = lines.length ? uPlot.join(lines.map((l) => [l.t, l.v] as uPlot.AlignedData)) : [[]];
    u.setData(data as uPlot.AlignedData, true); // x range comes from xWin (scale.range), y auto-fits
  }, [lines, x, shape, live, height, strip, startEpoch, unit]);

  const bandKey = `${bands?.length}|${events?.length}`;
  useEffect(() => { plot.current?.redraw(); }, [bandKey]);

  const toggle = (i: number) => setHidden((h) => {
    const n = new Set(h);
    if (n.has(i)) n.delete(i); else n.add(i);
    plot.current?.setSeries(i + 1, { show: !n.has(i) });
    return n;
  });

  return (
    <section className="wb-panel ts-chart">
      <header className="wb-panel-head"><span className="grip">⠿</span><span className="wb-panel-title">{title}</span>{unit && <span className="muted small mono">{unit}</span>}</header>
      {caption && <div className="chart-caption small">{caption}</div>}
      <div className="ts-body">
        <div ref={el} className="ts-plot" />
        <aside className="ts-legend">
          <div className="ts-row">Row 1</div>
          <div className="ts-axis">Axis 0</div>
          {lines.map((l, i) => (
            <button key={l.label} className={`ts-item${hidden.has(i) ? " off" : ""}`} onClick={() => toggle(i)} title={hidden.has(i) ? "Show" : "Hide"}>
              <span className="ts-sw" style={{ background: colors[i % 8] }} />
              <span className="ts-name">{l.label}</span>
              <span className="ts-val mono" ref={(e) => { vals.current[i] = e; }} />
            </button>
          ))}
        </aside>
      </div>
    </section>
  );
}

// ---------- preset views: what the source software shows, resolved against the channels a run actually has ----------

type PanelDef = { title: string; unit?: string; series: [string, string, ("step" | undefined)?][]; dropConstant?: boolean };
export const GROUPS = ["Motion", "Attitude & control", "Position", "Sensors", "Environment", "Power & system"] as const;
export type Group = (typeof GROUPS)[number];
function groupOf(title: string): Group {
  if (/^(Altitude|Velocity|Speed|Depth|Heading)/.test(title)) return "Motion";
  if (/^(Water temperature|Wind)/.test(title)) return "Environment";
  if (/^Local position/.test(title)) return "Position";
  if (/angle|angular rate|Manual control|Actuator|^Attitude/.test(title)) return "Attitude & control";
  if (/^(Battery|CPU)/.test(title)) return "Power & system";
  return "Sensors";
}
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
  // Marine: NMEA 0183 (vessel instruments)
  { title: "Speed over ground", unit: "kn", series: [["RMC.sog_kn", "SOG (RMC)"], ["VTG.sog_kn", "SOG (VTG)"], ["VHW.water_speed_kn", "Speed through water"]] },
  { title: "Depth", unit: "m", series: [["DBT.depth_m", "Below transducer"], ["DPT.depth_m", "Depth (DPT)"]] },
  { title: "Heading", unit: "deg", series: [["HDT.heading_deg", "True heading"], ["HDM.heading_mag_deg|HDG.heading_mag_deg", "Magnetic heading"], ["RMC.cog_deg|VTG.cog_deg", "Course over ground"]] },
  { title: "Water temperature", unit: "°C", series: [["MTW.water_temp_c", "Water"]] },
  { title: "Wind", unit: "m/s", series: [["MWV.wind_speed_true_ms", "True wind"], ["MWV.wind_speed_rel_ms", "Apparent wind"]] },
];

export type ResolvedPanel = { title: string; unit?: string; group: Group; series: { chan: Chan; label: string; step: boolean }[] };

export const num = (v: number) => (Math.abs(v) >= 1000 || Number.isInteger(v) ? Math.round(v).toLocaleString() : v.toPrecision(3));

export function resolvePanels(chans: Chan[]): ResolvedPanel[] {
  const byName = new Map(chans.map((c) => [c.name, c]));
  return PX4_PANELS.map((p) => {
    const series = p.series.flatMap(([names, label, step]) => {
      const c = names.split("|").map((n) => byName.get(n)).find(Boolean);
      if (!c || c.sample_count < 10) return []; // a lone sample is not a signal (the "Manual control inputs" dot)
      return p.dropConstant && c.v_min === c.v_max ? [] : [{ chan: c, label, step: step === "step" }];
    });
    return { title: p.title, unit: p.unit, group: groupOf(p.title), series };
  }).filter((p) => p.series.some((x) => x.chan.v_min !== x.chan.v_max)); // all-flat or empty panels hidden
}

// PX4 vehicle_status.nav_state → flight mode (src/modules/commander, navigation_state enum).
const NAV_STATE: Record<number, string> = {
  0: "Manual", 1: "Altitude", 2: "Position", 3: "Mission", 4: "Hold", 5: "Return", 6: "RC recovery", 7: "Return (GPS loss)",
  8: "Land (engine fail)", 9: "Land (GPS fail)", 10: "Acro", 12: "Descend", 13: "Termination", 14: "Offboard", 15: "Stabilized",
  17: "Takeoff", 18: "Land", 19: "Follow target", 20: "Precision land", 21: "Orbit", 22: "VTOL takeoff",
};


export function modeBands(t: number[], v: number[]): Band[] {
  const out: Band[] = [];
  for (let i = 0; i < t.length; i++) {
    const m = Math.round(v[i]);
    const last = out[out.length - 1];
    if (last && last.label === (NAV_STATE[m] ?? `Mode ${m}`)) { last.t1 = t[i]; continue; }
    if (last) last.t1 = t[i];
    out.push({ t0: t[i], t1: t[i], label: NAV_STATE[m] ?? `Mode ${m}`, color: palette()[m % 8] });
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

export function ReportPanel({ runId, panel, range, bands, onZoom, startEpoch, events }: { runId: string; panel: ResolvedPanel; range: [number, number] | null; bands: Band[]; onZoom: (r: [number, number]) => void; startEpoch?: number | null; events?: PlotEvent[] }) {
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
  if (!q.data) return <div className="wb-panel skeleton" style={{ height: 300 }} />;
  // Unzoomed: fit the panel's own data (PX4 logs boot-only topics for minutes before flight topics start).
  const ts = lines.flatMap((l) => (l.t.length ? [l.t[0], l.t[l.t.length - 1]] : []));
  const x: [number, number] = range || !ts.length ? [q.data.t0, q.data.t1] : [Math.min(...ts), Math.max(...ts)];
  return <Panel title={panel.title} unit={panel.unit} lines={lines} x={x} bands={bands} onZoom={onZoom} startEpoch={startEpoch} events={events} />;
}

/** Flight-report panels for a run + its flight-mode bands (PX4 nav_state). The workbook lays them out in tabs. */
export function useReport(runId: string, chans: Chan[]) {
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
  const groups = GROUPS.map((g) => ({ g, items: panels.filter((p) => p.group === g) })).filter((x) => x.items.length);
  return { panels, bands, legend, groups };
}
