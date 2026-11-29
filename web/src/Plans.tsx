import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, oidc } from "./auth";
import { ago, Chan, Me, toast } from "./lib";
import { Progress } from "./Program";

type Limit = { id: string; channel: string; kind: string; lo: number | null; hi: number | null; window_s: number | null };
type Point = {
  id: string; code: string; title: string; conditions: string; status: string; requirement: { code: string; title: string } | null;
  limits: Limit[]; verdicts: Record<string, string>; closed_by: string | null; closed_at: string | null; closure_run_id: string | null; closure_note: string;
};
type Plan = {
  id: string; program_id: string; name: string; description: string; points: Point[];
  runs: { id: string; name: string; created_at: string }[]; summary: { points: number; closed: number; passing: number; failing: number };
};
type Req = { id: string; code: string; title: string };
type LimitDraft = { channel: string; kind: string; lo: string; hi: string; window_s: string };

export const limitText = (l: Pick<Limit, "kind" | "lo" | "hi" | "window_s">) =>
  ({ min: `≥ ${l.lo}`, max: `≤ ${l.hi}`, range: `${l.lo} … ${l.hi}`, rate: `|d/dt| ≤ ${l.hi}/s`, duration: `> ${l.hi} for ≤ ${l.window_s}s` })[l.kind] ?? l.kind;
const VERDICT = { pass: "PASS", fail: "FAIL", partial: "PARTIAL", no_data: "—" } as Record<string, string>;

async function openReport(planId: string) {
  const win = window.open("", "_blank");
  const user = await oidc.getUser();
  const res = await fetch(`/api/test-plans/${planId}/report`, { headers: { authorization: `Bearer ${user?.access_token}` } });
  if (!res.ok) { win?.close(); toast("Could not generate report", "err"); return; }
  const url = URL.createObjectURL(new Blob([await res.text()], { type: "text/html" }));
  if (win) win.location.href = url; else window.location.href = url;
}

export function PlanView({ id, me }: { id: string; me?: Me }) {
  const qc = useQueryClient();
  const plan = useQuery({ queryKey: ["plan", id], queryFn: () => api<Plan>(`/test-plans/${id}`), refetchInterval: 5000 });
  const program = useQuery({ queryKey: ["program", plan.data?.program_id], enabled: !!plan.data, queryFn: () => api<{ name: string; my_role: string | null }>(`/programs/${plan.data!.program_id}`) });
  const isAdmin = !!me?.roles.includes("org_admin");
  const role = program.data?.my_role ?? "";
  const canPlan = isAdmin || role === "program_lead";
  const canSign = canPlan || role === "test_engineer";
  const [signing, setSigning] = useState<Point | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["plan", id] });
  const evaluate = useMutation({ mutationFn: () => api(`/test-plans/${id}/evaluate`, { method: "POST" }), onSuccess: () => toast("Re-checking every run in the program…") });
  const reopen = useMutation({ mutationFn: (pid: string) => api(`/test-points/${pid}/reopen`, { method: "POST" }), onSuccess: refresh, onError: (e) => toast(e.message, "err") });
  const p = plan.data;
  const runs = p?.runs.slice(0, 8) ?? [];

  if (plan.error) return <div className="glass card empty"><h2>Test plan not found</h2></div>;
  return (
    <>
      <div className="crumbs muted small"><a href="#/programs">Programs</a> / <a href={`#/programs/${p?.program_id}/plans`}>{program.data?.name ?? "…"}</a> / <span>{p?.name}</span></div>
      <header className="page-head">
        <h2>{p?.name}</h2>
        <div className="head-actions">
          {canSign && <button className="btn ghost small" onClick={() => evaluate.mutate()}>Re-run checks</button>}
          <button className="btn primary small" onClick={() => openReport(id)}>Test report</button>
        </div>
      </header>
      {p && (
        <div className="stats">
          <div className="glass stat"><div className="stat-label">Test points</div><div className="stat-value">{p.summary.points}</div></div>
          <div className="glass stat"><div className="stat-label">Closed</div><div className="stat-value">{p.summary.closed}</div><Progress done={p.summary.closed} total={p.summary.points} /></div>
          <div className="glass stat"><div className="stat-label">Passing (open)</div><div className="stat-value ok">{p.summary.passing}</div></div>
          <div className="glass stat"><div className="stat-label">Failing</div><div className={`stat-value ${p.summary.failing ? "bad" : ""}`}>{p.summary.failing}</div></div>
        </div>
      )}

      <section className="glass card">
        <h3>Verdicts: test points × runs</h3>
        <div className="matrix-wrap">
          <table className="matrix">
            <thead>
              <tr>
                <th>Test point</th><th>Limits</th><th>Status</th>
                {runs.map((r) => <th key={r.id} className="run-col" title={r.name}><a href={`#/runs/${r.id}`}>{r.name}</a><div className="muted">{ago(r.created_at)}</div></th>)}
                <th />
              </tr>
            </thead>
            <tbody>
              {p?.points.map((tp) => (
                <tr key={tp.id}>
                  <td>
                    <span className="mono">{tp.code}</span> {tp.title}
                    {tp.requirement && <div className="muted small">↳ {tp.requirement.code} {tp.requirement.title}</div>}
                    {tp.conditions && <div className="muted small">{tp.conditions}</div>}
                  </td>
                  <td>{tp.limits.map((l) => <div key={l.id} className="mono small"><span className="muted">{l.channel}</span> {limitText(l)}</div>)}</td>
                  <td>
                    {tp.status === "closed"
                      ? <span className="pill status-ready" title={`${tp.closed_by} · ${tp.closure_note}`}>closed</span>
                      : <span className="pill">open</span>}
                    {tp.status === "closed" && <div className="muted small">{tp.closed_by}</div>}
                  </td>
                  {runs.map((r) => {
                    const v = tp.verdicts[r.id] ?? "no_data";
                    return <td key={r.id} className={`verdict v-${v} ${tp.closure_run_id === r.id ? "evidence" : ""}`} onClick={() => { window.location.hash = `/runs/${r.id}`; }}>{VERDICT[v]}</td>;
                  })}
                  <td className="right">
                    {tp.status === "open" && canSign && <button className="btn ghost small" onClick={() => setSigning(tp)}>Sign off</button>}
                    {tp.status === "closed" && canPlan && <button className="btn ghost small" onClick={() => reopen.mutate(tp.id)}>Reopen</button>}
                  </td>
                </tr>
              ))}
              {p?.points.length === 0 && <tr><td colSpan={4 + runs.length} className="muted">No test points yet{canPlan ? ": add one below." : "."}</td></tr>}
            </tbody>
          </table>
        </div>
        {runs.length === 0 && <p className="muted small">No processed runs in this program yet. Upload a log and every limit is checked automatically.</p>}
      </section>
      {signing && p && <SignOff point={signing} runs={p.runs} onDone={() => { setSigning(null); refresh(); }} />}
      {canPlan && p && <AddPoint plan={p} onDone={refresh} />}
    </>
  );
}

function SignOff({ point, runs, onDone }: { point: Point; runs: Plan["runs"]; onDone: () => void }) {
  const passing = runs.filter((r) => point.verdicts[r.id] === "pass");
  const [runId, setRunId] = useState(passing[0]?.id ?? "");
  const [note, setNote] = useState("");
  const close = useMutation({
    mutationFn: () => api(`/test-points/${point.id}/close`, { method: "POST", body: JSON.stringify({ run_id: runId, note }) }),
    onSuccess: () => { toast(`${point.code} closed and signed off`); onDone(); },
    onError: (e) => toast(e.message, "err"),
  });
  return (
    <section className="glass card notice">
      <h3>Sign off {point.code}: {point.title}</h3>
      {passing.length === 0 ? (
        <p className="muted">No run passes every limit of this test point yet, so it can't be closed. <button className="btn ghost small" onClick={onDone}>Cancel</button></p>
      ) : (
        <div className="row">
          <select value={runId} onChange={(e) => setRunId(e.target.value)}>{passing.map((r) => <option key={r.id} value={r.id}>Evidence: {r.name}</option>)}</select>
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Sign-off note (witness, conditions, deviations)" maxLength={5000} />
          <button className="btn primary" onClick={() => close.mutate()} disabled={!runId || close.isPending}>Close test point</button>
          <button className="btn ghost" onClick={onDone}>Cancel</button>
        </div>
      )}
    </section>
  );
}

function AddPoint({ plan, onDone }: { plan: Plan; onDone: () => void }) {
  const reqs = useQuery({ queryKey: ["reqs", plan.program_id], queryFn: () => api<Req[]>(`/programs/${plan.program_id}/requirements`) });
  const latest = plan.runs[0]?.id;
  const chans = useQuery({ queryKey: ["run", latest], enabled: !!latest, queryFn: () => api<{ channels: Chan[] }>(`/runs/${latest}`) });
  const blank: LimitDraft = { channel: "", kind: "max", lo: "", hi: "", window_s: "" };
  const [limits, setLimits] = useState<LimitDraft[]>([blank]);
  const set = (i: number, k: keyof LimitDraft, v: string) => setLimits((ls) => ls.map((l, j) => (j === i ? { ...l, [k]: v } : l)));
  const num = (s: string) => (s.trim() === "" ? null : Number(s));
  const create = useMutation({
    mutationFn: (b: object) => api(`/test-plans/${plan.id}/test-points`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: () => { toast("Test point added: checking all runs"); setLimits([blank]); onDone(); },
    onError: (e) => toast(e.message, "err"),
  });
  const needs = (k: string) => ({ lo: ["min", "range"].includes(k), hi: k !== "min", w: k === "duration" });

  return (
    <section className="glass card">
      <h3>Add test point</h3>
      <form onSubmit={(e) => {
        e.preventDefault();
        const f = new FormData(e.currentTarget);
        create.mutate({
          code: f.get("code"), title: f.get("title"), conditions: f.get("conditions") ?? "", requirement_id: f.get("requirement_id") || null,
          limits: limits.filter((l) => l.channel).map((l) => ({ channel: l.channel, kind: l.kind, lo: num(l.lo), hi: num(l.hi), window_s: num(l.window_s) })),
        });
        e.currentTarget.reset();
      }}>
        <div className="row">
          <input name="code" placeholder="TP-01" required maxLength={40} style={{ maxWidth: 100 }} />
          <input name="title" placeholder="Title, e.g. Hover at 50 m, 10 min" required maxLength={300} />
          <select name="requirement_id" defaultValue=""><option value="">No requirement</option>{reqs.data?.map((r) => <option key={r.id} value={r.id}>{r.code} {r.title}</option>)}</select>
        </div>
        <input name="conditions" placeholder="Conditions: wind < 5 m/s, payload 2 kg, OAT 30 °C…" maxLength={10000} style={{ width: "100%", marginTop: 8 }} />
        <datalist id="chan-names">{chans.data?.channels.map((c) => <option key={c.id} value={c.name}>{c.unit}</option>)}</datalist>
        <div className="limits-edit">
          {limits.map((l, i) => {
            const n = needs(l.kind);
            return (
              <div key={i} className="row">
                <input list="chan-names" value={l.channel} onChange={(e) => set(i, "channel", e.target.value)} placeholder="Channel (from latest run)" className="mono" />
                <select value={l.kind} onChange={(e) => set(i, "kind", e.target.value)}>
                  <option value="max">max ≤</option><option value="min">min ≥</option><option value="range">range</option>
                  <option value="rate">rate of change ≤</option><option value="duration">exceed duration ≤</option>
                </select>
                {n.lo && <input value={l.lo} onChange={(e) => set(i, "lo", e.target.value)} placeholder="low" type="number" step="any" style={{ maxWidth: 110 }} required />}
                {n.hi && <input value={l.hi} onChange={(e) => set(i, "hi", e.target.value)} placeholder={l.kind === "rate" ? "max /s" : l.kind === "duration" ? "threshold" : "high"} type="number" step="any" style={{ maxWidth: 110 }} required />}
                {n.w && <input value={l.window_s} onChange={(e) => set(i, "window_s", e.target.value)} placeholder="max seconds" type="number" step="any" style={{ maxWidth: 120 }} required />}
                {limits.length > 1 && <button type="button" className="btn ghost small" onClick={() => setLimits((ls) => ls.filter((_, j) => j !== i))}>×</button>}
              </div>
            );
          })}
          <button type="button" className="btn ghost small" onClick={() => setLimits((ls) => [...ls, blank])}>+ limit</button>
        </div>
        <button className="btn primary" disabled={create.isPending}>Add test point</button>
      </form>
    </section>
  );
}
