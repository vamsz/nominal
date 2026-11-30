import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent } from "react";

import { api } from "./auth";
import { toast } from "./lib";
import { PanelFrame } from "./Workbook";

type Plan = { id: string; name: string; planned: number; flown: number; closed: number };
type Ms = { id: string; name: string; due: string; done_at: string | null; status: "done" | "overdue" | "planned"; note: string; plan: { id: string; name: string; planned: number; closed: number } | null };
type Risk = { id: string; title: string; likelihood: number; impact: number; score: number; level: "high" | "medium" | "low"; status: string; mitigation: string; owner: string };
type T = { progress: { points: { planned: number; flown: number; closed: number }; plans: Plan[];
  requirements: { total: number; verified: number; failed: number; in_progress: number; not_covered: number };
  open_findings: Record<string, number>; runs: { total: number; weekly: { week: string; runs: number }[] } }; milestones: Ms[]; risks: Risk[] };

const MS: Record<Ms["status"], [string, string, string]> = { done: ["✓", "Done", "s-good"], overdue: ["!", "Overdue", "s-critical"], planned: ["◔", "Planned", "s-warning"] };
const LEVEL: Record<Risk["level"], string> = { high: "s-critical", medium: "s-warning", low: "s-good" };
const DAY = 86_400_000;

/** Stacked progress: closed (solid) inside flown (lighter) inside planned (track). */
function Bar({ planned, flown, closed }: { planned: number; flown: number; closed: number }) {
  const pct = (n: number) => `${planned ? (100 * n) / planned : 0}%`;
  return (
    <div className="tr-bar" title={`${closed} closed · ${flown} flown · ${planned} planned`}>
      <div className="tr-flown" style={{ width: pct(flown) }} /><div className="tr-closed" style={{ width: pct(closed) }} />
    </div>
  );
}

function Timeline({ ms }: { ms: Ms[] }) {
  if (!ms.length) return <p className="muted small" style={{ padding: 12 }}>No milestones yet.</p>;
  const now = Date.now();
  const ts = ms.map((m) => new Date(m.due).getTime());
  const a = Math.min(now, ...ts) - 10 * DAY, b = Math.max(now, ...ts) + 10 * DAY;
  const x = (t: number) => 40 + (900 * (t - a)) / (b - a);
  const color = { done: "var(--good)", overdue: "var(--fail)", planned: "var(--warn)" };
  return (
    <svg className="tr-timeline" viewBox="0 0 980 118" role="img" aria-label="Milestone timeline">
      <line x1={40} x2={940} y1={70} y2={70} stroke="var(--line-2)" />
      {[0, 0.25, 0.5, 0.75, 1].map((f) => { const t = a + f * (b - a); return <text key={f} x={x(t)} y={92} fontSize={10.5} textAnchor="middle" fill="var(--ink-3)">{new Date(t).toLocaleDateString(undefined, { day: "numeric", month: "short" })}</text>; })}
      <line x1={x(now)} x2={x(now)} y1={18} y2={78} stroke="var(--ink)" strokeDasharray="3 3" /><text x={x(now)} y={110} fontSize={10.5} textAnchor="middle" fill="var(--ink)" fontWeight={600}>today</text>
      {ms.map((m, i) => { const cx = x(new Date(m.due).getTime()); const y = 70; return (
        <g key={m.id}>
          <path d={`M${cx} ${y - 7} L${cx + 7} ${y} L${cx} ${y + 7} L${cx - 7} ${y} Z`} fill={color[m.status]} stroke="var(--panel)" strokeWidth={1.5} />
          <text x={cx} y={i % 2 ? 40 : 26} fontSize={11.5} textAnchor="middle" fill="var(--ink)">{m.name}</text>
          <line x1={cx} x2={cx} y1={i % 2 ? 44 : 30} y2={y - 8} stroke="var(--line-2)" />
        </g>); })}
    </svg>
  );
}

/** Program dashboard: test campaign progress from real data, milestones, risks. */
export function TrackerTab({ programId, canPlan }: { programId: string; canPlan: boolean }) {
  const qc = useQueryClient();
  const t = useQuery({ queryKey: ["tracker", programId], queryFn: () => api<T>(`/programs/${programId}/tracker`) });
  const refresh = () => qc.invalidateQueries({ queryKey: ["tracker", programId] });
  const post = useMutation({ mutationFn: ({ path, body, method = "POST" }: { path: string; body: object; method?: string }) => api(path, { method, body: JSON.stringify(body) }),
    onSuccess: refresh, onError: (e) => toast(e.message, "err") });
  const form = (path: string, map: (f: Record<string, string>) => object) => (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault(); post.mutate({ path, body: map(Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>) }); e.currentTarget.reset();
  };
  if (!t.data) return <div className="wb-panel skeleton" style={{ height: 300 }} />;
  const { progress: p, milestones, risks } = t.data;
  const open = risks.filter((r) => r.status !== "closed");
  const maxW = Math.max(1, ...p.runs.weekly.map((w) => w.runs));
  const findings = Object.values(p.open_findings).reduce((s, n) => s + n, 0);

  return (
    <>
      <div className="tiles tr-tiles">
        <div className="tile"><div className="tile-label">Test points</div><div className="tile-value">{p.points.closed} / {p.points.planned} <span className="small muted">closed</span></div>
          <Bar {...p.points} /><div className="small muted">{p.points.flown} flown (checked against real data)</div></div>
        <div className="tile"><div className="tile-label">Requirements</div><div className="tile-value">{p.requirements.verified} / {p.requirements.total} <span className="small muted">verified</span></div>
          <div className="small">{p.requirements.failed > 0 && <span className="s-critical-text">✕ {p.requirements.failed} failing · </span>}<span className="muted">{p.requirements.not_covered} not covered</span></div></div>
        <div className="tile"><div className="tile-label">Open findings</div><div className="tile-value">{findings}</div>
          <div className="small muted">{Object.entries(p.open_findings).map(([k, n]) => `${n} ${k}`).join(" · ") || "none"}</div></div>
        <div className="tile"><div className="tile-label">Open risks</div><div className="tile-value">{open.length}</div>
          <div className="small">{open.filter((r) => r.level === "high").length > 0 ? <span className="s-critical-text">✕ {open.filter((r) => r.level === "high").length} high</span> : <span className="muted">no high risks</span>}</div></div>
        <div className="tile"><div className="tile-label">Test activity · 12 weeks</div><div className="tile-value">{p.runs.total} <span className="small muted">runs</span></div>
          <div className="tr-spark" aria-label="Runs per week">{p.runs.weekly.map((w) => <div key={w.week} title={`week of ${w.week}: ${w.runs} runs`} style={{ height: `${(100 * w.runs) / maxW}%` }} />)}</div></div>
      </div>

      <PanelFrame title="Milestones">
        <Timeline ms={milestones} />
        <div className="table-wrap"><table>
          <thead><tr><th style={{ width: 120 }}>Status</th><th>Milestone</th><th>Due</th><th>Gate (test plan)</th><th /></tr></thead>
          <tbody>{milestones.map((m) => { const [ic, w, cls] = MS[m.status]; return (
            <tr key={m.id}><td><span className={`stat-icon ${cls}`}>{ic}</span> {w}</td><td>{m.name}{m.note && <div className="muted small">{m.note}</div>}</td>
              <td className="small">{new Date(m.due).toLocaleDateString()}</td>
              <td className="small">{m.plan ? <>{m.plan.name} · {m.plan.closed}/{m.plan.planned} closed</> : <span className="muted">—</span>}</td>
              <td>{canPlan && !m.plan && <button className="btn ghost small" onClick={() => post.mutate({ path: `/milestones/${m.id}`, method: "PATCH", body: { done: m.status !== "done" } })}>{m.status === "done" ? "Reopen" : "Mark done"}</button>}</td></tr>); })}
          </tbody></table></div>
        {canPlan && (
          <form className="tr-form" onSubmit={form(`/programs/${programId}/milestones`, (f) => ({ name: f.name, due: f.due, plan_id: f.plan_id || null }))}>
            <input name="name" placeholder="Milestone, e.g. User trials (GSQR)" required maxLength={200} aria-label="Milestone name" />
            <input name="due" type="date" required aria-label="Due date" />
            <select name="plan_id" aria-label="Gate on test plan" defaultValue=""><option value="">no gate</option>{p.plans.map((x) => <option key={x.id} value={x.id}>done when “{x.name}” closes</option>)}</select>
            <button className="btn primary small">Add milestone</button>
          </form>
        )}
      </PanelFrame>

      <div className="panel-grid">
        <PanelFrame title="Test campaign">
          <div className="tr-plans">
            {p.plans.map((x) => <div key={x.id}><div className="small"><b>{x.name}</b> <span className="muted">{x.closed} closed · {x.flown} flown · {x.planned} planned</span></div><Bar {...x} /></div>)}
            {!p.plans.length && <p className="muted small">No test plans yet.</p>}
          </div>
        </PanelFrame>
        <PanelFrame title="Risk matrix (likelihood × impact)">
          <div className="tr-matrix">
            {[5, 4, 3, 2, 1].map((l) => [1, 2, 3, 4, 5].map((i) => {
              const n = open.filter((r) => r.likelihood === l && r.impact === i).length; const s = l * i;
              return <div key={`${l}${i}`} className={`tr-cell ${s >= 15 ? "hi" : s >= 8 ? "md" : "lo"}`} title={`likelihood ${l} · impact ${i}`}>{n || ""}</div>;
            }))}
          </div>
          <div className="small muted" style={{ padding: "0 12px 10px" }}>rows: likelihood 5 → 1 · columns: impact 1 → 5 · open risks only</div>
        </PanelFrame>
      </div>

      <PanelFrame title="Risk register">
        <div className="table-wrap"><table>
          <thead><tr><th>Risk</th><th style={{ width: 90 }}>L × I</th><th style={{ width: 110 }}>Level</th><th style={{ width: 140 }}>Status</th><th>Owner</th></tr></thead>
          <tbody>{risks.map((r) => (
            <tr key={r.id}><td>{r.title}{r.mitigation && <div className="muted small">Mitigation: {r.mitigation}</div>}</td>
              <td className="mono small">{r.likelihood} × {r.impact} = {r.score}</td>
              <td><span className={`stat-icon ${LEVEL[r.level]}`}>{r.level === "high" ? "!" : r.level === "medium" ? "◔" : "✓"}</span> {r.level}</td>
              <td>{canPlan ? <select value={r.status} aria-label={`Status of ${r.title}`} onChange={(e) => post.mutate({ path: `/risks/${r.id}`, method: "PATCH", body: { status: e.target.value } })}>
                {["open", "mitigating", "closed"].map((s) => <option key={s}>{s}</option>)}</select> : r.status}</td>
              <td className="small">{r.owner}</td></tr>))}
            {!risks.length && <tr><td colSpan={5} className="muted small">No risks recorded.</td></tr>}
          </tbody></table></div>
        {canPlan && (
          <form className="tr-form" onSubmit={form(`/programs/${programId}/risks`, (f) => ({ title: f.title, likelihood: Number(f.likelihood), impact: Number(f.impact), mitigation: f.mitigation, owner: f.owner }))}>
            <input name="title" placeholder="Risk, e.g. Seeker supplier delay" required maxLength={300} aria-label="Risk title" />
            <select name="likelihood" aria-label="Likelihood" defaultValue="3">{[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>likelihood {n}</option>)}</select>
            <select name="impact" aria-label="Impact" defaultValue="3">{[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>impact {n}</option>)}</select>
            <input name="mitigation" placeholder="Mitigation" maxLength={5000} aria-label="Mitigation" />
            <input name="owner" placeholder="Owner" maxLength={320} aria-label="Owner" style={{ width: 140 }} />
            <button className="btn primary small">Add risk</button>
          </form>
        )}
      </PanelFrame>
    </>
  );
}
