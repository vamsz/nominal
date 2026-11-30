import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState } from "react";

import { api } from "./auth";
import { ago, Chan, go, Me, toast } from "./lib";
import { openAuthed } from "./Verification";
import { envelope, Panel } from "./Views";
import { PanelFrame } from "./Workbook";

type Share = { id: string; run_id: string; run: string; grantee_email: string | null; grantee_org: string | null; channels: string[];
  t0_s: number | null; t1_s: number | null; note: string; expires_at: string; revoked_at: string | null; access_count: number;
  status: "active" | "expired" | "revoked"; created_at: string; owner_org?: string };
type Access = { at: string; who: string; action: string; ip: string };

const STATUS: Record<Share["status"], [string, string]> = { active: ["✓", "s-good"], expired: ["○", "s-warning"], revoked: ["✕", "s-critical"] };
const win = (s: Pick<Share, "t0_s" | "t1_s">) => (s.t0_s == null && s.t1_s == null ? "whole run" : `${(s.t0_s ?? 0).toFixed(1)}–${s.t1_s == null ? "end" : s.t1_s.toFixed(1)} s`);

/** Run header: share this run (or the zoomed part, chosen channels) with a person or an external org. Program leads only. */
export function ShareButton({ runId, programId, me, chans, range }: {
  runId: string; programId: string; me?: Me; chans: Chan[]; range: [number, number] | null;
}) {
  const program = useQuery({ queryKey: ["program", programId], queryFn: () => api<{ my_role: string | null }>(`/programs/${programId}`) });
  const [open, setOpen] = useState(false);
  const [who, setWho] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [useRange, setUseRange] = useState(true);
  const [days, setDays] = useState(30);
  const [note, setNote] = useState("");
  const [q, setQ] = useState("");
  const create = useMutation({
    mutationFn: () => api<Share>(`/runs/${runId}/shares`, { method: "POST", body: JSON.stringify({
      ...(who.includes("@") ? { grantee_email: who.trim() } : { grantee_org: who.trim().toLowerCase() }),
      channels: [...picked], expires_in_days: days, note,
      ...(useRange && range ? { t0_s: Math.max(0, range[0]), t1_s: range[1] } : {}) }) }),
    onSuccess: (s) => { setOpen(false); toast(`Shared ${s.channels.length} channels with ${s.grantee_email ?? s.grantee_org} until ${new Date(s.expires_at).toLocaleDateString()}`); },
    onError: (e) => toast(e.message, "err"),
  });
  if (!(me?.roles.includes("org_admin") || program.data?.my_role === "program_lead")) return null;
  const start = () => { setPicked(new Set()); setOpen(true); }; // explicit: nothing leaves the program unless ticked
  const shown = chans.filter((c) => !q || c.name.toLowerCase().includes(q.toLowerCase())).slice(0, 200);
  return (
    <>
      <button className="btn ghost small" onClick={start}>Share</button>
      {open && (
        <div className="palette-backdrop" onMouseDown={(e) => e.target === e.currentTarget && setOpen(false)}>
          <div className="wizard" role="dialog" aria-label="Share run">
            <header className="wizard-head"><div><h3>Share outside the program</h3><span className="muted small">Only what you pick · expires · revocable · every access audited · exports watermarked</span></div></header>
            <div className="wizard-time">
              <label>With (email, or external org id)<input value={who} onChange={(e) => setWho(e.target.value)} placeholder="officer@govt-lab.in or govt-lab" aria-label="Share with" style={{ width: 280 }} /></label>
              <label>Expires in<select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Expires in">{[1, 7, 30, 90, 365].map((d) => <option key={d} value={d}>{d} day{d > 1 ? "s" : ""}</option>)}</select></label>
              <label className="row small" style={{ gap: 6 }}><input type="checkbox" checked={useRange && !!range} disabled={!range} onChange={(e) => setUseRange(e.target.checked)} />
                {range ? `only the zoomed window (${range[0].toFixed(1)}–${range[1].toFixed(1)} s)` : "whole run (zoom a chart to share a window)"}</label>
              <label>Note<input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Purpose, e.g. TP-4 evidence for DGQA" aria-label="Note" style={{ width: 260 }} /></label>
            </div>
            <div className="wizard-cols" style={{ padding: 12 }}>
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${chans.length} channels`} aria-label="Search channels" style={{ width: 280, marginBottom: 8 }} />
              <div className="share-chans">
                {shown.map((c) => (
                  <label key={c.id} className="small"><input type="checkbox" checked={picked.has(c.name)} aria-label={`Share ${c.name}`}
                    onChange={(e) => setPicked((p) => { const n = new Set(p); if (e.target.checked) n.add(c.name); else n.delete(c.name); return n; })} /> <span className="mono">{c.name}</span> <span className="muted">{c.unit}</span></label>
                ))}
              </div>
            </div>
            <footer className="wizard-foot">
              <span className="muted small">{picked.size} channel{picked.size === 1 ? "" : "s"} selected</span>
              <span style={{ flex: 1 }} />
              <button className="btn ghost small" onClick={() => setOpen(false)}>Cancel</button>
              <button className="btn primary small" disabled={!who.trim() || !picked.size || create.isPending} onClick={() => create.mutate()}>Share</button>
            </footer>
          </div>
        </div>
      )}
    </>
  );
}

/** Program tab: every grant, its status, who opened it (audit), revoke. */
export function SharesTab({ programId }: { programId: string }) {
  const qc = useQueryClient();
  const shares = useQuery({ queryKey: ["shares", programId], queryFn: () => api<Share[]>(`/programs/${programId}/shares`) });
  const [open, setOpen] = useState<string | null>(null);
  const log = useQuery({ queryKey: ["share-access", open], enabled: !!open, queryFn: () => api<Access[]>(`/shares/${open}/access`) });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/shares/${id}/revoke`, { method: "POST" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["shares", programId] }); toast("Share revoked: access stops now"); },
  });
  if (shares.error) return <p className="glass card muted">{(shares.error as Error).message}</p>;
  return (
    <PanelFrame title="Shared outside the program">
      <div className="table-wrap"><table>
        <thead><tr><th style={{ width: 110 }}>Status</th><th>Run</th><th>With</th><th>Channels</th><th>Window</th><th>Expires</th><th className="right">Accesses</th><th /></tr></thead>
        <tbody>
          {shares.data?.map((s) => <Fragment key={s.id}>
            <tr className="clickable" onClick={() => setOpen(open === s.id ? null : s.id)}>
              <td><span className={`stat-icon ${STATUS[s.status][1]}`}>{STATUS[s.status][0]}</span> {s.status}</td>
              <td>{s.run}{s.note && <div className="muted small">{s.note}</div>}</td>
              <td className="mono small">{s.grantee_email ?? `org: ${s.grantee_org}`}</td>
              <td className="small" title={s.channels.join("\n")}>{s.channels.length}</td>
              <td className="mono small">{win(s)}</td>
              <td className="small">{new Date(s.expires_at).toLocaleDateString()}</td>
              <td className="mono small right">{s.access_count}</td>
              <td>{s.status === "active" && <button className="btn ghost small" onClick={(e) => { e.stopPropagation(); if (confirm("Revoke this share? Access stops immediately.")) revoke.mutate(s.id); }}>Revoke</button>}</td>
            </tr>
            {open === s.id && <tr><td colSpan={8}>
              <div className="small muted" style={{ marginBottom: 4 }}>Access log (from the audit log)</div>
              {log.data?.map((a, i) => <div key={i} className="mono small">{new Date(a.at).toLocaleString()} · {a.who} · {a.action} · {a.ip}</div>)}
            </td></tr>}
          </Fragment>)}
          {shares.data?.length === 0 && <tr><td colSpan={8} className="muted small">Nothing shared yet. Open a run → Share.</td></tr>}
        </tbody>
      </table></div>
    </PanelFrame>
  );
}

/** Rail page: what other orgs shared with me (active grants only). */
export function SharedWithMe({ id }: { id?: string }) {
  const list = useQuery({ queryKey: ["shared"], queryFn: () => api<Share[]>("/shared") });
  if (id) return <SharedView id={id} />;
  return (
    <>
      <header className="page-head"><h2>Shared with me</h2><span className="muted small">Data other organisations granted you · every access is recorded for them</span></header>
      <PanelFrame title="Active shares">
        <div className="table-wrap"><table>
          <thead><tr><th>Run</th><th>From</th><th>Channels</th><th>Window</th><th>Expires</th></tr></thead>
          <tbody>
            {list.data?.map((s) => (
              <tr key={s.id} className="clickable" onClick={() => go(`/shared/${s.id}`)}>
                <td>{s.run}{s.note && <div className="muted small">{s.note}</div>}</td><td className="mono small">{s.owner_org}</td>
                <td className="small">{s.channels.length}</td><td className="mono small">{win(s)}</td><td className="small">{ago(s.expires_at)}</td>
              </tr>))}
            {list.data?.length === 0 && <tr><td colSpan={5} className="muted small">Nothing has been shared with you.</td></tr>}
          </tbody>
        </table></div>
      </PanelFrame>
    </>
  );
}

type View = { share: Share; owner_org: string; shared_by: string; run: { name: string; sha256: string; started_at_utc: string | null; window: [number, number] };
  channels: { id: string; name: string; unit: string }[]; watermark: string };

function SharedView({ id }: { id: string }) {
  const v = useQuery({ queryKey: ["shared", id], queryFn: () => api<View>(`/shared/${id}`), retry: false });
  const ids = (v.data?.channels ?? []).slice(0, 12).map((c) => c.id);
  const data = useQuery({ queryKey: ["shared-data", id, ids.join(",")], enabled: ids.length > 0,
    queryFn: () => api<{ t0: number; t1: number; channels: Record<string, { t: number[]; min: number[]; max: number[] }> }>(`/shared/${id}/data?channels=${ids.join(",")}&max_points=1500`) });
  if (v.error) return <div className="glass card empty"><h2>Share unavailable</h2><p className="muted">{(v.error as Error).message}</p></div>;
  if (!v.data) return <div className="wb-panel skeleton" style={{ height: 300 }} />;
  const d = v.data;
  const start = d.run.started_at_utc ? new Date(d.run.started_at_utc).getTime() / 1000 : null;
  const rows = d.channels.filter((c) => data.data?.channels[c.id]).map((c) => ({ title: c.name, unit: c.unit, lines: [{ label: c.name, ...envelope(data.data!.channels[c.id]) }] }));
  return (
    <>
      <div className="crumbs muted small"><a href="#/shared">Shared with me</a> / <span>{d.run.name}</span></div>
      <header className="page-head">
        <h2>{d.run.name}</h2>
        <span className="muted small">from {d.owner_org} · shared by {d.shared_by} · {d.channels.length} channels · window {d.run.window[0].toFixed(1)}–{d.run.window[1].toFixed(1)} s · expires {new Date(d.share.expires_at).toLocaleDateString()}</span>
        <div className="head-actions"><button className="btn ghost small" onClick={() => openAuthed(`/shared/${id}/export.csv?channels=${d.channels.map((c) => c.id).slice(0, 20).join(",")}`, `${d.run.name}-shared.csv`)}>Export CSV (watermarked)</button></div>
      </header>
      {d.share.note && <p className="small muted" style={{ margin: "0 0 10px" }}>“{d.share.note}”</p>}
      <div className="watermarked" data-watermark={d.watermark}>
        {rows.length > 0 && data.data && <Panel title="Shared data" rows={rows} x={[data.data.t0, data.data.t1]} startEpoch={start} height={rows.length > 3 ? 120 : 170} />}
      </div>
      <p className="mono small muted">Source sha256 {d.run.sha256} · {d.watermark}</p>
    </>
  );
}
