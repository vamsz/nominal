import { useState } from "react";

import { api } from "./auth";

export type ColMap = { index: number; name: string; unit: string; scale: number; offset: number };
export type Mapping = { delimiter: string; header: boolean; orientation: "columns" | "rows"; time_index: number;
  time_format: "s" | "ms" | "us" | "ns" | "datetime"; utc_offset_min: number; columns: ColMap[] };
export type Preview = { mapping: Mapping; names: string[]; sample: string[][]; signature: string; auto_ok: boolean;
  template: { id: string; name: string; mapping: Mapping } | null };

const TEXTY = /\.(csv|txt|dat|tsv)$/i;
const PEEK = 4 * 1024 * 1024; // same peek as the server's layout signature

/** CSV-like file → preview, when it needs the wizard (no lab template matches and the plain reader can't cope). */
export async function needsMapping(programId: string, file: File): Promise<Preview | null> {
  if (!TEXTY.test(file.name)) return null;
  const fd = new FormData();
  fd.append("file", file.slice(0, PEEK), file.name);
  const p = await api<Preview>(`/programs/${programId}/csv/preview`, { method: "POST", body: fd });
  return p.auto_ok || p.template ? null : p;
}

const FORMATS: [Mapping["time_format"], string][] = [["s", "seconds"], ["ms", "milliseconds"], ["us", "microseconds"], ["ns", "nanoseconds"], ["datetime", "date-time text"]];
const ZONES: [number, string][] = [[0, "UTC"], [330, "IST +05:30"], [540, "KST +09:00"], [480, "+08:00"], [180, "+03:00"], [120, "+02:00"], [60, "CET +01:00"], [-300, "EST −05:00"], [-480, "PST −08:00"]];
const DELIM: Record<string, string> = { ",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe" };

/** Mapping Wizard: time column + format + clock zone, which columns become channels (name, unit, calibration),
 * optionally saved as a lab template so the next file from this rig maps itself. */
export function MappingWizard({ file, preview, programId, onDone, onCancel }: {
  file: File; preview: Preview; programId: string; onDone: (m: Mapping) => void; onCancel: () => void;
}) {
  const g = preview.mapping;
  const [timeIdx, setTimeIdx] = useState(g.time_index);
  const [fmt, setFmt] = useState(g.time_format);
  const [zone, setZone] = useState(g.utc_offset_min);
  const [cols, setCols] = useState<(ColMap & { on: boolean })[]>(
    preview.names.map((n, i) => g.columns.find((c) => c.index === i) ?? { index: i, name: n, unit: "", scale: 1, offset: 0 })
      .map((c) => ({ ...c, on: g.columns.some((x) => x.index === c.index) })));
  const [save, setSave] = useState(true);
  const [tplName, setTplName] = useState(file.name.replace(/[_-]?\d{6,}.*$/, "").replace(/\.[^.]+$/, "") || "Lab export");
  const [err, setErr] = useState("");
  const set = (i: number, p: Partial<ColMap & { on: boolean }>) => setCols((cur) => cur.map((c) => (c.index === i ? { ...c, ...p } : c)));
  const chosen = cols.filter((c) => c.on && c.index !== timeIdx);

  async function go() {
    const m: Mapping = { ...g, time_index: timeIdx, time_format: fmt, utc_offset_min: fmt === "datetime" ? zone : 0,
      columns: chosen.map(({ index, name, unit, scale, offset }) => ({ index, name: name.trim(), unit: unit.trim(), scale: Number(scale) || 1, offset: Number(offset) || 0 })) };
    if (!m.columns.length) { setErr("Pick at least one column to import."); return; }
    try {
      if (save && tplName.trim()) await api(`/programs/${programId}/csv-templates`, { method: "POST", body: JSON.stringify({ name: tplName.trim(), signature: preview.signature, mapping: m }) });
      onDone(m);
    } catch (e) { setErr((e as Error).message); }
  }

  return (
    <div className="palette-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onCancel()}>
      <div className="wizard" role="dialog" aria-label="Mapping wizard">
        <header className="wizard-head">
          <div><h3>Map columns</h3><span className="muted small mono">{file.name}</span></div>
          <span className="muted small">Detected: {DELIM[g.delimiter] ?? g.delimiter}-separated · {g.header ? "header row" : "no header"} · {g.orientation === "rows" ? "one signal per line (transposed)" : "one signal per column"}</span>
        </header>
        <div className="wizard-time">
          <label>Time column<select value={timeIdx} onChange={(e) => setTimeIdx(Number(e.target.value))} aria-label="Time column">
            {preview.names.map((n, i) => <option key={i} value={i}>{n}</option>)}</select></label>
          <label>Time is<select value={fmt} onChange={(e) => setFmt(e.target.value as Mapping["time_format"])} aria-label="Time format">
            {FORMATS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          {fmt === "datetime" && <label>Logger clock<select value={zone} onChange={(e) => setZone(Number(e.target.value))} aria-label="Logger clock zone">
            {ZONES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>}
          <span className="muted small">sample: <span className="mono">{preview.sample[0]?.[timeIdx] ?? "—"}</span></span>
        </div>
        <div className="table-wrap wizard-cols">
          <table>
            <thead><tr><th></th><th>Column in file</th><th>Channel name</th><th>Unit</th><th className="right" title="engineering value = raw × scale + offset">× scale</th><th className="right">+ offset</th><th>First values</th></tr></thead>
            <tbody>{cols.filter((c) => c.index !== timeIdx).map((c) => (
              <tr key={c.index} className={c.on ? "" : "off"}>
                <td><input type="checkbox" checked={c.on} onChange={(e) => set(c.index, { on: e.target.checked })} aria-label={`Import ${preview.names[c.index]}`} /></td>
                <td className="mono small">{preview.names[c.index]}</td>
                <td><input value={c.name} onChange={(e) => set(c.index, { name: e.target.value })} aria-label={`Name for ${preview.names[c.index]}`} /></td>
                <td><input value={c.unit} onChange={(e) => set(c.index, { unit: e.target.value })} style={{ width: 70 }} aria-label={`Unit for ${preview.names[c.index]}`} /></td>
                <td><input type="number" step="any" value={c.scale} onChange={(e) => set(c.index, { scale: e.target.value as unknown as number })} style={{ width: 100 }} aria-label={`Scale for ${preview.names[c.index]}`} /></td>
                <td><input type="number" step="any" value={c.offset} onChange={(e) => set(c.index, { offset: e.target.value as unknown as number })} style={{ width: 80 }} aria-label={`Offset for ${preview.names[c.index]}`} /></td>
                <td className="mono small muted">{preview.sample.slice(0, 3).map((r) => r[c.index]).join(" · ")}</td>
              </tr>))}</tbody>
          </table>
        </div>
        <footer className="wizard-foot">
          <label className="small"><input type="checkbox" checked={save} onChange={(e) => setSave(e.target.checked)} /> Save as lab template</label>
          {save && <input value={tplName} onChange={(e) => setTplName(e.target.value)} aria-label="Template name" style={{ width: 240 }} />}
          {err && <span className="error small">{err}</span>}
          <span style={{ flex: 1 }} />
          <button className="btn ghost small" onClick={onCancel}>Cancel</button>
          <button className="btn primary small" onClick={go}>Import {chosen.length} channel{chosen.length === 1 ? "" : "s"}</button>
        </footer>
      </div>
    </div>
  );
}
