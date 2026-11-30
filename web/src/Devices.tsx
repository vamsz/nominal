import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent } from "react";

import { api } from "./auth";
import { ago, go, toast } from "./lib";
import { PanelFrame } from "./Workbook";

type Up = { filename: string; size: number; status: string; chunks: string; run_id: string | null; updated_at: string };
type Dev = { id: string; device_id: string; name: string; public_key: string; last_seen_at: string | null; revoked_at: string | null; created_at: string; uploads: Up[] };

/** Edge agents at the range: register a box by its public key, watch it sync (chunk progress), revoke it. */
export function DevicesTab({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const devs = useQuery({ queryKey: ["devices", programId], queryFn: () => api<Dev[]>(`/programs/${programId}/devices`), refetchInterval: 5000 });
  const reg = useMutation({
    mutationFn: (b: Record<string, string>) => api<Dev>(`/programs/${programId}/devices`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (d) => { qc.invalidateQueries({ queryKey: ["devices", programId] }); toast(`${d.name} registered (device ${d.device_id})`); },
    onError: (e) => toast(e.message, "err"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/devices/${id}/revoke`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["devices", programId] }),
  });
  const submit = (e: FormEvent<HTMLFormElement>) => { e.preventDefault(); reg.mutate(Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>); e.currentTarget.reset(); };
  const online = (d: Dev) => !d.revoked_at && d.last_seen_at && Date.now() - new Date(d.last_seen_at).getTime() < 120_000;

  return (
    <>
      <PanelFrame title="Edge agent at the range">
        <div className="edge-howto small">
          <p className="muted">One static binary (<span className="mono">redline-edge</span>, ~2 MB). It records into a local store first, syncs when the link is up, resumes interrupted uploads chunk by chunk (SHA-256 each), can cap bandwidth, and signs every request with its own key.</p>
          <pre className="mono">{`redline-edge id  --store /data/redline           # prints this box's public key → register it below
redline-edge run --store /data/redline --api https://<server>/api \\
    --watch /data/recordings --udp 0.0.0.0:14550 --max-kbps 512`}</pre>
        </div>
        {canWrite && (
          <form className="tr-form" onSubmit={submit}>
            <input name="name" placeholder="Name, e.g. Range-3 ground station" required maxLength={200} aria-label="Device name" />
            <input name="public_key" placeholder="public_key from `redline-edge id` (64 hex)" required pattern="[0-9a-fA-F]{64}" aria-label="Device public key" style={{ minWidth: 420 }} />
            <button className="btn primary small">Register device</button>
          </form>
        )}
      </PanelFrame>
      <PanelFrame title="Devices">
        <div className="table-wrap"><table>
          <thead><tr><th style={{ width: 110 }}>Status</th><th>Device</th><th>Last seen</th><th>Recent uploads</th><th /></tr></thead>
          <tbody>
            {devs.data?.map((d) => (
              <tr key={d.id}>
                <td>{d.revoked_at ? <><span className="stat-icon s-critical">✕</span> revoked</> : online(d) ? <><span className="stat-icon s-good">✓</span> online</> : <><span className="stat-icon s-warning">○</span> offline</>}</td>
                <td><b>{d.name}</b><div className="mono small muted">{d.device_id}</div></td>
                <td className="small">{d.last_seen_at ? ago(d.last_seen_at) : "never"}</td>
                <td className="small">{d.uploads.length === 0 && <span className="muted">—</span>}
                  {d.uploads.map((u, i) => (
                    <div key={i} className={u.run_id ? "clickable" : ""} onClick={() => u.run_id && go(`/runs/${u.run_id}`)}>
                      <span className="mono">{u.filename}</span> · {u.status === "complete" ? <span className="s-good-text">✓ synced</span> : <span>chunks {u.chunks}</span>} · <span className="muted">{ago(u.updated_at)}</span>
                    </div>))}
                </td>
                <td>{canWrite && !d.revoked_at && <button className="btn ghost small" onClick={() => { if (confirm(`Revoke ${d.name}? Its requests are refused from now on.`)) revoke.mutate(d.id); }}>Revoke</button>}</td>
              </tr>))}
            {devs.data?.length === 0 && <tr><td colSpan={5} className="muted small">No devices registered.</td></tr>}
          </tbody>
        </table></div>
      </PanelFrame>
    </>
  );
}
