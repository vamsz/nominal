import { useQuery } from "@tanstack/react-query";

import { api } from "./auth";
import { ago, fmtDur, fmtNum, Me, Run } from "./lib";

type HomeData = {
  stats: { programs: number; runs: number; failed: number; processing: number; samples: number; assets: number };
  recent_runs: Run[];
};

export function Home({ me }: { me?: Me }) {
  const home = useQuery({
    queryKey: ["home"],
    queryFn: () => api<HomeData>("/home"),
    refetchInterval: (q) => (q.state.data?.stats.processing ? 2000 : 15000),
  });
  const s = home.data?.stats;
  const hour = new Date().getHours();

  return (
    <>
      <header className="page-head">
        <div>
          <h1>{hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening"}{me?.name ? `, ${me.name.split(" ")[0]}` : ""}</h1>
          <p className="muted">Everything across your programs. <kbd>Ctrl</kbd> <kbd>K</kbd> to search anything.</p>
        </div>
      </header>

      <div className="stats">
        <Stat label="Programs" value={s?.programs} href="#/programs" />
        <Stat label="Runs" value={s?.runs} />
        <Stat label="Samples stored" value={s && fmtNum(s.samples)} />
        <Stat label="Assets" value={s?.assets} href="#/assets" />
        <Stat label="Processing" value={s?.processing} tone={s?.processing ? "warn" : undefined} />
        <Stat label="Failed ingests" value={s?.failed} tone={s?.failed ? "bad" : undefined} />
      </div>

      <section className="glass card">
        <h3>Recent runs</h3>
        {home.data?.recent_runs.length === 0 && (
          <div className="empty">
            <p>No data yet.</p>
            <p className="muted">Open a <a href="#/programs">program</a> and drop a log file (CSV, ULog, MAVLink, CAN) to see plots in seconds.</p>
          </div>
        )}
        <table>
          <tbody>
            {home.data?.recent_runs.map((r) => (
              <tr key={r.id} className="clickable" onClick={() => { window.location.hash = r.status === "ready" ? `/runs/${r.id}` : `/programs/${r.program_id}`; }}>
                <td>
                  <div>{r.name}</div>
                  <div className="muted small">{r.program_name} · <span className="mono">{r.format}</span></div>
                </td>
                <td>{r.tags.map((t) => <span key={t} className="tag">{t}</span>)}</td>
                <td><span className={`pill status-${r.status}`}>{r.status}</span></td>
                <td className="mono small">{fmtDur(r.duration_s)}</td>
                <td className="mono small muted right">{ago(r.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

function Stat({ label, value, href, tone }: { label: string; value?: number | string; href?: string; tone?: "warn" | "bad" }) {
  const body = (
    <>
      <div className="stat-label">{label}</div>
      <div className={`stat-value ${tone ?? ""}`}>{value ?? "—"}</div>
    </>
  );
  return href ? <a className="glass stat" href={href}>{body}</a> : <div className="glass stat">{body}</div>;
}
