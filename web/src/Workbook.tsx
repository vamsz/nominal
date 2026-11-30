import { useQuery } from "@tanstack/react-query";
import { ReactNode, useEffect, useRef, useState } from "react";

import { api } from "./auth";
import { Chan } from "./lib";
import { Icon } from "./Icons";
import { num, seekPlots } from "./Views";

type Ev = { t: number; level: string; text: string };

/** Nominal-style panel frame: grip · title · actions, white body. */
export function PanelFrame({ title, actions, children, className = "" }: { title: string; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`wb-panel ${className}`}>
      <header className="wb-panel-head"><Icon name="grip" size={14} /><span className="wb-panel-title">{title}</span><span className="wb-panel-actions">{actions}</span></header>
      <div className="wb-panel-body">{children}</div>
    </section>
  );
}

export const clock = (t: number, startUtc?: string | null) => {
  if (startUtc) {
    const d = new Date(new Date(startUtc).getTime() + t * 1000);
    return d.toISOString().replace("T", " ").replace("Z", " UTC");
  }
  const s = Math.max(0, t);
  return `T+${Math.floor(s / 60)}:${(s % 60).toFixed(3).padStart(6, "0")}`;
};

/** One time cursor for the whole workbook: scrub bar with events and the zoom window, play / step, timestamp. */
export function Timeline({ duration, range, cursor, setCursor, events, startUtc, onRange }: {
  duration: number; range: [number, number] | null; cursor: number; setCursor: (t: number) => void;
  events: Ev[]; startUtc?: string | null; onRange: (r: [number, number] | null) => void;
}) {
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const bar = useRef<HTMLDivElement>(null);
  const cur = useRef(cursor);
  cur.current = cursor;
  const [a, b] = range ?? [0, duration];

  useEffect(() => { // the video panel plays along (it keeps its own frame clock, corrected from the cursor)
    window.dispatchEvent(new CustomEvent("redline:play", { detail: { playing, speed } }));
  }, [playing, speed]);

  useEffect(() => { // playback: 10 Hz ticks across the visible window
    if (!playing) return;
    const id = window.setInterval(() => {
      const next = cur.current + 0.1 * speed;
      if (next >= b) { setPlaying(false); setCursor(b); return; }
      setCursor(Math.max(a, next));
    }, 100);
    return () => clearInterval(id);
  }, [playing, speed, a, b, setCursor]);

  useEffect(() => { // Space play/pause · , and . step one second
    const on = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).closest("input, textarea, select, button") || e.ctrlKey || e.metaKey) return;
      if (e.key === " ") { e.preventDefault(); setPlaying((p) => !p); }
      if (e.key === ",") setCursor(Math.max(0, cur.current - 1));
      if (e.key === ".") setCursor(Math.min(duration, cur.current + 1));
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [duration, setCursor]);

  const toT = (clientX: number) => {
    const r = bar.current!.getBoundingClientRect();
    return Math.max(0, Math.min(duration, ((clientX - r.left) / r.width) * duration));
  };
  const pct = (t: number) => `${(100 * t) / (duration || 1)}%`;
  const color = (l: string) => (/(ERROR|CRITICAL|EMERGENCY|ALERT|REDLINE)/i.test(l) ? "#c62828" : /WARN/i.test(l) ? "#a15c00" : "#8a8a93");

  return (
    <footer className="wb-timeline">
      <div className="wb-scrub" ref={bar} role="slider" aria-label="Time cursor" aria-valuemin={0} aria-valuemax={duration} aria-valuenow={cursor} tabIndex={0}
        onPointerDown={(e) => { (e.target as HTMLElement).setPointerCapture(e.pointerId); setCursor(toT(e.clientX)); }}
        onPointerMove={(e) => e.buttons === 1 && setCursor(toT(e.clientX))}>
        <div className="wb-run" />
        {range && <div className="wb-window" style={{ left: pct(a), width: pct(b - a) }} title="zoomed window" />}
        {events.map((e, i) => <div key={i} className="wb-tick" style={{ left: pct(e.t), background: color(e.level) }} title={`${e.level}: ${e.text}`} />)}
        <div className="wb-cursor" style={{ left: pct(cursor) }} />
      </div>
      <div className="wb-controls">
        {range && <button className="btn ghost small" onClick={() => onRange(null)} title="Reset zoom (Z)">Full run</button>}
        <span className="wb-clock mono">{clock(cursor, startUtc)}</span>
        <div className="wb-play">
          <button className="icon-btn" onClick={() => setCursor(Math.max(0, cursor - 1))} aria-label="Step back" title="Step back 1 s (,)"><Icon name="back" size={16} /></button>
          <button className="icon-btn play" onClick={() => setPlaying((p) => !p)} aria-label={playing ? "Pause" : "Play"} title="Play / pause (Space)"><Icon name={playing ? "pause" : "play"} size={16} /></button>
          <button className="icon-btn" onClick={() => setCursor(Math.min(duration, cursor + 1))} aria-label="Step forward" title="Step forward 1 s (.)"><Icon name="fwd" size={16} /></button>
        </div>
        <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} aria-label="Playback speed" className="wb-speed">
          {[0.5, 1, 2, 5, 10].map((s) => <option key={s} value={s}>{s}×</option>)}
        </select>
      </div>
    </footer>
  );
}

/** Value table: every key channel's value at the time cursor, big mono numbers (Nominal "Value table"). */
export function ValueTable({ runId, chans, cursor }: { runId: string; chans: { chan: Chan; label: string }[]; cursor: number }) {
  const [t, setT] = useState(cursor);
  useEffect(() => { setT(cursor); }, [cursor]);
  useEffect(() => { // hovering any plot also drives the readout
    const on = (e: Event) => { const d = (e as CustomEvent<{ t: number; live: boolean }>).detail; if (!d.live) setT(d.t); };
    window.addEventListener("redline:cursor", on);
    return () => window.removeEventListener("redline:cursor", on);
  }, []);
  const [q, setQ] = useState(t);
  useEffect(() => { const id = window.setTimeout(() => setQ(Math.round(t * 10) / 10), 120); return () => clearTimeout(id); }, [t]);
  const ids = chans.map((c) => c.chan.id).join(",");
  const vals = useQuery({ queryKey: ["values", runId, ids, q], enabled: !!ids, placeholderData: (p) => p,
    queryFn: () => api<{ values: Record<string, { v: number; age_s: number }> }>(`/runs/${runId}/values?t=${q}&channels=${ids}`) });
  return (
    <div className="value-table">
      {chans.map(({ chan, label }) => {
        const x = vals.data?.values[chan.id];
        return (
          <div key={chan.id} className="vt-cell" title={chan.name}>
            <div className="vt-name">{label}</div>
            <div className="vt-value mono">{x ? num(x.v) : "—"}<span className="vt-unit">{chan.unit}</span></div>
          </div>
        );
      })}
    </div>
  );
}

/** Logs panel: the vehicle's / procedure / AI-watch messages on the run timeline; click to seek. */
export function LogsPanel({ events, onSeek }: { events: Ev[]; onSeek: (t: number) => void }) {
  if (!events.length) return <p className="muted small" style={{ padding: 12 }}>No messages logged in this run.</p>;
  return (
    <div className="logs">
      <table>
        <thead><tr><th>Time</th><th>Level</th><th>Message</th></tr></thead>
        <tbody>{events.map((e, i) => (
          <tr key={i} className="clickable" onClick={() => { onSeek(e.t); seekPlots(e.t); }}>
            <td className="mono small">{`${Math.floor(e.t / 60)}:${(e.t % 60).toFixed(1).padStart(4, "0")}`}</td>
            <td><span className={`pill small lvl-${e.level.toLowerCase()}`}>{e.level}</span></td>
            <td className="small">{e.text}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}
