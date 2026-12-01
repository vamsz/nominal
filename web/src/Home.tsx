import { useQuery } from "@tanstack/react-query";

import { api } from "./auth";
import { ago, fmtDur, go, Me, Run, SECTOR_FORMATS, useSector } from "./lib";

type Alert = { level: "fail" | "pending"; text: string; detail: string; run_id: string; at: string };
type Health = { program_id: string; program: string; points: number; closed: number; next: string | null; open_findings: number };
type HomeData = {
  stats: { programs: number; runs: number; failed: number; processing: number };
  today: { runs: number; checks_failed: number; live_now: number }; alerts: Alert[]; health: Health[];
};
type Recent = Run & { program_name: string; asset_name: string | null; checks_failed: number; checks_total: number };

/** Morning view for a test lead: what happened today, what needs attention, how each program is tracking. */
export function Home({ me }: { me?: Me }) {
  const home = useQuery({ queryKey: ["home"], queryFn: () => api<HomeData>("/home"),
    refetchInterval: (q) => (q.state.data?.stats.processing || q.state.data?.today.live_now ? 3000 : 15000) });
  const recent = useQuery({ queryKey: ["recent", 15], queryFn: () => api<Recent[]>("/runs/recent?limit=15"), refetchInterval: 15000 });
  const h = home.data;
  const sector = useSector();
  const empty = h && h.stats.runs === 0;

  return (
    <>
      <header className="page-head">
        <h2>{me?.name ? `${me.name.split(" ")[0]}'s overview` : "Overview"}</h2>
        <span className="muted small">{h ? `${h.stats.programs} programs · ${h.stats.runs} runs` : ""}</span>
        <div className="head-actions"><a className="btn primary small" href="#/connect">Connect a source</a></div>
      </header>
      {empty && (
        <div className="glass card empty">
          <p>No data yet.</p>
          <p className="muted"><a href="#/import">Import</a> a log ({SECTOR_FORMATS[sector ?? "all"]}) or start a <a href="#/live">live feed</a>.</p>
        </div>
      )}
      <div className="home-grid">
        <section className="glass card">
          <h3>Today</h3>
          <div className="kv"><span>Runs imported (24 h)</span><b>{h?.today.runs ?? "—"}</b></div>
          <div className="kv"><span>Checks failed</span><b className={h?.today.checks_failed ? "s-critical-text" : ""}>{h ? (h.today.checks_failed ? `✕ ${h.today.checks_failed}` : "0") : "—"}</b></div>
          <div className="kv"><span>Live tests now</span><b className={h?.today.live_now ? "s-good-text" : ""}>{h ? (h.today.live_now ? `● ${h.today.live_now}` : "0") : "—"}</b></div>
          <div className="kv"><span>Processing</span><b className={h?.stats.processing ? "s-warning-text" : ""}>{h?.stats.processing ?? "—"}</b></div>
        </section>
        <section className="glass card">
          <h3>Alerts</h3>
          {h && !h.alerts.length && <p className="muted small">✓ Nothing needs attention.</p>}
          {h?.alerts.map((a, i) => (
            <button key={i} className="alert-row" onClick={() => go(`/runs/${a.run_id}`)} title={a.detail}>
              <span className={a.level === "fail" ? "s-critical-text" : "s-warning-text"}>{a.level === "fail" ? "✕" : "●"}</span>
              <span className="clamp">{a.text}</span>
            </button>
          ))}
        </section>
        <section className="glass card">
          <h3>Program health</h3>
          {h && !h.health.length && <p className="muted small">No programs yet.</p>}
          {h?.health.map((p) => {
            const pct = p.points ? Math.round((100 * p.closed) / p.points) : 0;
            return (
              <a key={p.program_id} className="health-row" href={`#/programs/${p.program_id}/plans`}>
                <div className="health-top"><b className="clamp">{p.program}</b><span className="mono small">{p.points ? `${p.closed}/${p.points}` : "no test points"}</span></div>
                {p.points > 0 && <div className="meter" role="img" aria-label={`${pct}% of test points closed`}><div style={{ width: `${pct}%` }} /></div>}
                <div className="muted small clamp">{p.next ? `Next: ${p.next}` : p.points ? "All test points closed ✓" : "Add a test plan to track closure"}{p.open_findings ? ` · ${p.open_findings} open findings` : ""}</div>
              </a>
            );
          })}
        </section>
      </div>
      <section className="glass card">
        <h3>Recent runs</h3>
        <div className="table-wrap"><table className="queue">
          <thead><tr><th>Run</th><th>Program</th><th>Asset</th><th>When</th><th>Duration</th><th>Checks</th><th>Status</th></tr></thead>
          <tbody>{(recent.data ?? []).map((r) => (
            <tr key={r.id} className="clickable" onClick={() => go(r.status === "ready" ? `/runs/${r.id}` : `/programs/${r.program_id}`)}>
              <td>{r.name}</td><td className="muted small">{r.program_name}</td><td className="small">{r.asset_name ?? <span className="muted">—</span>}</td>
              <td className="muted small">{ago(r.created_at)}</td><td className="mono small">{fmtDur(r.duration_s)}</td>
              <td className="mono small">{r.checks_total ? <span className={r.checks_failed ? "s-critical-text" : "s-good-text"}>{r.checks_failed ? "✕" : "✓"} {r.checks_total - r.checks_failed}/{r.checks_total}</span> : <span className="muted">—</span>}</td>
              <td className="small">{r.status !== "ready" ? <span className={r.status === "failed" ? "s-critical-text" : "s-warning-text"}>{r.status === "failed" ? "✕ import failed" : `● ${r.status}`}</span>
                : r.checks_failed ? <span className="s-critical-text">needs review</span> : r.checks_total ? <span className="s-good-text">passed</span> : <span className="muted">ready</span>}</td>
            </tr>))}</tbody>
        </table></div>
      </section>
    </>
  );
}
