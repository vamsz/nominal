import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent } from "react";

import { api, oidc } from "./auth";
import { go, toast } from "./lib";
import { PanelFrame } from "./Workbook";

type TP = { code: string; title: string; plan: string; status: string; latest_verdict: string; closed_by: string | null;
  closed_at: string | null; evidence: { run_id: string; run: string; sha256: string; filename: string } | null };
type Row = { id: string; code: string; title: string; text: string; category: string; reference: string; target: string;
  status: "verified" | "failed" | "in_progress" | "not_covered"; test_points: TP[] };
type Matrix = { summary: Record<string, { total: number; verified: number; failed: number; in_progress: number; not_covered: number }>;
  rows: Row[]; untraced_points: string[] };

// 3 status colours + icon + words (never colour alone)
const STATUS: Record<Row["status"], [string, string, string]> = {
  verified: ["✓", "Verified", "s-good"], failed: ["✕", "Failed", "s-critical"],
  in_progress: ["◔", "In progress", "s-warning"], not_covered: ["○", "Not covered", "s-warning"],
};
const VERDICT: Record<string, string> = { pass: "s-good-text", fail: "s-critical-text", no_data: "muted" };

/** Open an authenticated export (CSV download / printable HTML) without exposing the token in a URL. */
export async function openAuthed(path: string, download?: string) {
  const user = await oidc.getUser();
  const res = await fetch(`/api${path}`, { headers: { authorization: `Bearer ${user?.access_token}` } });
  if (!res.ok) { toast(`export failed (${res.status})`, "err"); return; }
  const url = URL.createObjectURL(await res.blob());
  if (download) { const a = document.createElement("a"); a.href = url; a.download = download; a.click(); }
  else window.open(url, "_blank", "noopener");
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** Requirement Verification Matrix / GSQR trial tracker: requirement → test points → verdicts → raw-data evidence. */
export function VerificationTab({ programId, canPlan }: { programId: string; canPlan: boolean }) {
  const qc = useQueryClient();
  const m = useQuery({ queryKey: ["verification", programId], queryFn: () => api<Matrix>(`/programs/${programId}/verification`) });
  const add = useMutation({
    mutationFn: (b: Record<string, string>) => api(`/programs/${programId}/requirements`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["verification", programId] }); qc.invalidateQueries({ queryKey: ["reqs", programId] }); toast("Requirement added"); },
    onError: (e) => toast(e.message, "err"),
  });
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    add.mutate(Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>);
    e.currentTarget.reset();
  };
  const cats = Object.entries(m.data?.summary ?? {});

  return (
    <>
      <div className="tiles sys-tiles">
        {cats.map(([cat, s]) => (
          <div key={cat} className="tile">
            <div className="tile-label">{cat === "essential" ? "Essential (GSQR)" : "Desirable"}</div>
            <div className="tile-value">{s.verified} / {s.total} <span className="small muted">verified</span></div>
            <div className="small">
              {s.failed > 0 && <span className="s-critical-text">✕ {s.failed} failed · </span>}
              <span className="muted">{s.in_progress} in progress · {s.not_covered} not covered</span>
            </div>
          </div>
        ))}
        {!cats.length && m.data && <div className="tile"><div className="tile-label">Requirements</div><div className="tile-value">0</div><div className="small muted">Add the QR / GSQR parameters below</div></div>}
      </div>

      {canPlan && (
        <PanelFrame title="Add requirement">
          <form className="req-form" onSubmit={submit}>
            <input name="code" placeholder="GSQR-01" required maxLength={40} aria-label="Code" />
            <input name="title" placeholder="Parameter, e.g. Endurance at MTOW" required maxLength={300} aria-label="Title" />
            <input name="target" placeholder="Target, e.g. ≥ 25 min" maxLength={300} aria-label="Target" />
            <input name="reference" placeholder="Reference, e.g. GSQR §4.2.1" maxLength={200} aria-label="Reference" />
            <select name="category" aria-label="Category" defaultValue="essential"><option value="essential">Essential</option><option value="desirable">Desirable</option></select>
            <button className="btn primary small">Add</button>
          </form>
        </PanelFrame>
      )}

      <PanelFrame title="Verification matrix" actions={<>
        <button className="btn ghost small" onClick={() => openAuthed(`/programs/${programId}/verification.csv`, "verification-matrix.csv")}>Export CSV</button>
        <button className="btn ghost small" onClick={() => openAuthed(`/programs/${programId}/verification/report`)}>Printable report</button>
      </>}>
        <div className="table-wrap">
          <table className="vm-table">
            <thead><tr><th style={{ width: 130 }}>Status</th><th>Requirement</th><th style={{ width: 100 }}>Category</th><th>Target</th><th>Verified by · evidence</th></tr></thead>
            <tbody>
              {m.data?.rows.map((r) => {
                const [icon, word, cls] = STATUS[r.status];
                return (
                  <tr key={r.id} data-status={r.status}>
                    <td><span className={`stat-icon ${cls}`}>{icon}</span> {word}</td>
                    <td><b className="mono small">{r.code}</b> {r.title}{r.reference && <div className="muted small">{r.reference}</div>}</td>
                    <td><span className="pill small">{r.category}</span></td>
                    <td className="small">{r.target || <span className="muted">—</span>}</td>
                    <td>
                      {r.test_points.length === 0 && <span className="muted small">No test point verifies this yet: link one in a test plan.</span>}
                      {r.test_points.map((t) => (
                        <div key={t.code} className="vm-tp small">
                          <span className="mono">{t.code}</span> {t.title} · <span className="muted">{t.plan}</span>
                          {" · "}<span className={VERDICT[t.latest_verdict] ?? ""}>{t.latest_verdict.replace("_", " ")}</span>
                          {t.status === "closed" && <span className="s-good-text"> · closed by {t.closed_by}</span>}
                          {t.evidence && <div className="mono muted clickable" onClick={() => go(`/runs/${t.evidence!.run_id}`)} title="open the evidence run">
                            ↳ {t.evidence.run} · sha256 {t.evidence.sha256.slice(0, 16)}…</div>}
                        </div>
                      ))}
                    </td>
                  </tr>
                );
              })}
              {m.data?.rows.length === 0 && <tr><td colSpan={5} className="muted">No requirements yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </PanelFrame>
      {(m.data?.untraced_points.length ?? 0) > 0 && (
        <PanelFrame title="Test points not traced to a requirement">
          <div className="small" style={{ padding: 12 }}>{m.data!.untraced_points.join(" · ")}</div>
        </PanelFrame>
      )}
    </>
  );
}
