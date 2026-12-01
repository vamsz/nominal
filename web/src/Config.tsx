import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "./auth";
import { Run } from "./lib";

type Cfg = { identity: Record<string, string>; parameters: Record<string, number>; captured: boolean; changes: { t: number | null; name: string; value: number }[]; previous: { run_id: string; run: string } | null };
type Diff = { other: { run: string }; identity: { field: string; this: string | null; other: string | null }[]; changed: { name: string; this: number; other: number }[];
  only_this: { name: string; value: number }[]; only_other: { name: string; value: number }[]; same: number };

const LABEL: Record<string, string> = { hardware: "Hardware", hardware_subtype: "Board", firmware: "Firmware", firmware_git: "Firmware build", firmware_branch: "Branch",
  board_id: "Board ID", os: "OS", os_version: "OS version", airframe: "Airframe" };
const mmss = (t: number) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;

/** Config Tracker: what hardware / firmware / parameters this run used, and what changed vs another run. */
export function ConfigPanel({ runId, siblings, onRange }: { runId: string; siblings: Run[]; onRange: (r: [number, number]) => void }) {
  const cfg = useQuery({ queryKey: ["config", runId], queryFn: () => api<Cfg>(`/runs/${runId}/config`) });
  const [against, setAgainst] = useState<string>("");
  const [filter, setFilter] = useState("");
  const target = against || (cfg.data?.previous ? "previous" : "");
  const d = useQuery({ queryKey: ["config-diff", runId, target], enabled: !!target, queryFn: () => api<Diff>(`/runs/${runId}/config/diff?against=${target}`) });
  const c = cfg.data;
  if (!c || (!c.captured && !Object.keys(c.identity).length)) return null;
  const rows = (d.data?.changed ?? []).filter((x) => x.name.toLowerCase().includes(filter.toLowerCase()));

  return (
    <section className="glass card config">
      <div className="proc-head">
        <h3>Configuration{d.data ? ` · what changed vs ${d.data.other.run}` : ""}</h3>
        <select value={against} onChange={(e) => setAgainst(e.target.value)} aria-label="Compare configuration with">
          <option value="">{c.previous ? `Previous on this vehicle: ${c.previous.run}` : "Compare with…"}</option>
          {siblings.filter((r) => r.id !== runId && r.status === "ready").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
        </select>
      </div>
      <div className="info-chips">
        {Object.entries(c.identity).map(([k, v]) => <span key={k} className="chip"><span className="muted">{LABEL[k] ?? k}</span> <span className="mono">{String(v).slice(0, 24)}</span></span>)}
        {c.captured && <span className="chip"><span className="muted">parameters</span> <span className="mono">{Object.keys(c.parameters).length}</span></span>}
      </div>
      {!c.captured && <p className="muted small">Parameters weren't captured for this run yet: re-parse it (Details → Re-parse) to record them.</p>}
      {c.changes.length > 0 && (
        <div className="cfg-block">
          <div className="small muted">Changed during this run</div>
          {c.changes.slice(0, 12).map((x, i) => (
            <button key={i} className="look-item" onClick={() => x.t != null && onRange([Math.max(0, x.t - 5), x.t + 5])}>
              <span className="mono muted small">{x.t != null ? mmss(x.t) : "--:--"}</span><span className="pill small">param</span>
              <span className="look-text mono small">{x.name} → {x.value}</span><span className="muted small">view →</span>
            </button>
          ))}
        </div>
      )}
      {d.data && (
        <div className="cfg-block">
          <div className="small">
            <b>{d.data.changed.length}</b> parameters differ · {d.data.only_this.length} only here · {d.data.only_other.length} only there · <span className="muted">{d.data.same} identical</span>
          </div>
          {d.data.identity.length > 0 && (
            <div className="table-wrap"><table className="queue"><thead><tr><th>Identity</th><th>This run</th><th>{d.data.other.run}</th></tr></thead>
              <tbody>{d.data.identity.map((x) => <tr key={x.field}><td>{LABEL[x.field] ?? x.field}</td><td className="mono small">{x.this ?? "—"}</td><td className="mono small">{x.other ?? "—"}</td></tr>)}</tbody></table></div>
          )}
          {d.data.changed.length > 0 && <>
            <input placeholder={`Filter ${d.data.changed.length} changed parameters`} value={filter} onChange={(e) => setFilter(e.target.value)} />
            <div className="table-wrap cfg-scroll"><table className="queue"><thead><tr><th>Parameter</th><th>This run</th><th>{d.data.other.run}</th></tr></thead>
              <tbody>{rows.slice(0, 300).map((x) => <tr key={x.name}><td className="mono small">{x.name}</td><td className="mono small">{x.this}</td><td className="mono small muted">{x.other}</td></tr>)}</tbody></table></div>
          </>}
        </div>
      )}
    </section>
  );
}
