import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";

import { api } from "./auth";
import { Chan, Run, toast } from "./lib";
import { openAuthed } from "./Verification";
import { Band } from "./Views";
import { PanelFrame } from "./Workbook";

type Program = { id: string; name: string; my_role: string | null };
type LabelDef = { name: string; color: string; description: string };
type LabelSchema = { id: string; program_id: string; name: string; labels: LabelDef[]; created_at: string };
export type DataSegment = {
  id: string; program_id: string; run_id: string; run_name: string | null; raw_sha256: string | null;
  label: string; split: "train" | "val" | "test"; t0_s: number; t1_s: number;
  source: "human" | "auto_rule" | "ai_watch"; review_status: "draft" | "approved" | "rejected";
  notes: string; channels: string[]; created_at: string;
};
type AutonomyDataset = {
  id: string; program_id: string; program_name: string; name: string; description: string; version: string;
  segment_ids: string[]; channels: string[]; sample_rate_hz: number | null;
  manifest: { segment_count?: number; splits?: Record<string, number>; labels?: Record<string, number>; sources?: Record<string, { name: string; sha256: string }> };
  created_at: string;
};

const SEG_COLOR: Record<string, string> = { approved: "#30d158", draft: "#d28e05", rejected: "#ff453a" };

export function useRunSegments(runId: string | undefined) {
  return useQuery({ queryKey: ["run-segments", runId], enabled: !!runId, queryFn: () => api<DataSegment[]>(`/runs/${runId}/segments`) });
}

export function segmentBands(segs: DataSegment[] | undefined): Band[] {
  return (segs ?? [])
    .filter((s) => s.review_status !== "rejected")
    .map((s) => ({ t0: s.t0_s, t1: s.t1_s, label: `${s.label} [${s.split}]`, color: SEG_COLOR[s.review_status] ?? "#338ced" }));
}

/** Inline bar on RunView to label the active cursor/zoom window or auto-propose segments from real telemetry. */
export function RunLabelBar({ runId, programId, canWrite, chans, range, cursor }: {
  runId: string; programId: string; canWrite: boolean; chans: Chan[]; range: [number, number] | null; cursor: number;
}) {
  const qc = useQueryClient();
  const schemas = useQuery({ queryKey: ["label-schemas", programId], queryFn: () => api<LabelSchema[]>(`/programs/${programId}/label-schemas`) });
  const segs = useRunSegments(runId);
  const [label, setLabel] = useState("");
  const [split, setSplit] = useState<"train" | "val" | "test">("train");
  const refresh = () => { qc.invalidateQueries({ queryKey: ["run-segments", runId] }); qc.invalidateQueries({ queryKey: ["autonomy-segments"] }); };

  const add = useMutation({
    mutationFn: (b: object) => api<DataSegment>(`/runs/${runId}/segments`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (s) => { setLabel(""); refresh(); toast(`Segment "${s.label}" (${s.t0_s.toFixed(2)}–${s.t1_s.toFixed(2)}s) saved`); },
    onError: (e) => toast(e.message, "err"),
  });
  const auto = useMutation({
    mutationFn: () => api<DataSegment[]>(`/runs/${runId}/segments/auto-propose`, { method: "POST" }),
    onSuccess: (rows) => { refresh(); toast(rows.length ? `Proposed ${rows.length} telemetry segment(s)` : "No new segments detected"); },
    onError: (e) => toast(e.message, "err"),
  });

  const t0 = range ? range[0] : Math.max(0, cursor);
  const t1 = range ? range[1] : t0 + 5;
  const schemaLabels = (schemas.data ?? []).flatMap((s) => s.labels.map((l) => l.name));
  const count = segs.data?.length ?? 0;

  return (
    <div className="glass card seg-bar">
      <span className="small muted">Autonomy segments: <b>{count}</b></span>
      <span className="mono small muted">window {t0.toFixed(2)}–{t1.toFixed(2)} s</span>
      {canWrite && (
        <form className="row" onSubmit={(e) => {
          e.preventDefault();
          if (!label.trim() || t1 <= t0) return;
          add.mutate({ label: label.trim(), split, t0_s: Number(t0.toFixed(3)), t1_s: Number(t1.toFixed(3)), channels: chans.slice(0, 12).map((c) => c.name) });
        }}>
          <input list="seg-label-opts" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Label segment (e.g. climb, hard_braking)" required maxLength={100} />
          <datalist id="seg-label-opts">{schemaLabels.map((n) => <option key={n} value={n} />)}</datalist>
          <select value={split} onChange={(e) => setSplit(e.target.value as "train" | "val" | "test")} aria-label="Split">
            <option value="train">train</option><option value="val">val</option><option value="test">test</option>
          </select>
          <button className="btn primary small" disabled={add.isPending}>Label segment</button>
          <button type="button" className="btn ghost small" onClick={() => auto.mutate()} disabled={auto.isPending}>Auto-propose</button>
        </form>
      )}
    </div>
  );
}

/** Cross-program Autonomy Data Studio (#/autonomy). */
export function AutonomyStudio() {
  const programs = useQuery({ queryKey: ["programs"], queryFn: () => api<Program[]>("/programs") });
  const [programId, setProgramId] = useState("");
  const activeProg = programId || programs.data?.[0]?.id || "";
  const progObj = programs.data?.find((p) => p.id === activeProg);
  const canWrite = ["program_lead", "test_engineer"].includes(progObj?.my_role ?? "") || !progObj?.my_role;

  return (
    <>
      <header className="page-head">
        <h2>Autonomy Data Studio</h2>
        <select value={activeProg} onChange={(e) => setProgramId(e.target.value)} aria-label="Select program">
          {programs.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </header>
      {activeProg ? <AutonomyTab programId={activeProg} canWrite={canWrite} crossProgram /> : <div className="glass card muted empty">Create a program first to curate autonomy datasets.</div>}
    </>
  );
}

/** Program tab (or Studio view) for Label Schemas, Segment Review, Auto-propose, Dataset Curation & Export. */
export function AutonomyTab({ programId, canWrite, crossProgram = false }: { programId: string; canWrite: boolean; crossProgram?: boolean }) {
  const qc = useQueryClient();
  const schemas = useQuery({ queryKey: ["label-schemas", programId], queryFn: () => api<LabelSchema[]>(`/programs/${programId}/label-schemas`) });
  const runs = useQuery({ queryKey: ["runs", programId], queryFn: () => api<Run[]>(`/programs/${programId}/runs`) });
  const segments = useQuery({
    queryKey: ["autonomy-segments", crossProgram ? "all" : programId],
    queryFn: () => api<DataSegment[]>(crossProgram ? "/autonomy/segments" : `/programs/${programId}/segments`),
  });
  const datasets = useQuery({
    queryKey: ["autonomy-datasets", crossProgram ? "all" : programId],
    queryFn: () => api<AutonomyDataset[]>(crossProgram ? "/autonomy/datasets" : `/programs/${programId}/datasets`),
  });

  const [pickedIds, setPickedIds] = useState<string[]>([]);
  const [autoRunId, setAutoRunId] = useState("");
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["label-schemas", programId] });
    qc.invalidateQueries({ queryKey: ["autonomy-segments"] });
    qc.invalidateQueries({ queryKey: ["autonomy-datasets"] });
  };

  const addSchema = useMutation({
    mutationFn: (b: object) => api<LabelSchema>(`/programs/${programId}/label-schemas`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (s) => { refresh(); toast(`Schema "${s.name}" saved`); },
    onError: (e) => toast(e.message, "err"),
  });
  const autoPropose = useMutation({
    mutationFn: (rid: string) => api<DataSegment[]>(`/runs/${rid}/segments/auto-propose`, { method: "POST" }),
    onSuccess: (rows) => { refresh(); toast(`Proposed ${rows.length} segment(s) from telemetry`); },
    onError: (e) => toast(e.message, "err"),
  });
  const review = useMutation({
    mutationFn: ({ id, review_status, split }: { id: string; review_status: string; split?: string }) =>
      api<DataSegment>(`/segments/${id}/review`, { method: "POST", body: JSON.stringify({ review_status, ...(split ? { split } : {}) }) }),
    onSuccess: refresh,
    onError: (e) => toast(e.message, "err"),
  });
  const createDataset = useMutation({
    mutationFn: (b: object) => api<AutonomyDataset>(`/programs/${programId}/datasets`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (d) => { setPickedIds([]); refresh(); toast(`Dataset ${d.name} ${d.version} locked`); },
    onError: (e) => toast(e.message, "err"),
  });

  const onSchema = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const defs = String(f.get("labels") || "").split(",").map((s) => s.trim()).filter(Boolean)
      .map((name, i) => ({ name, color: ["#338ced", "#00a888", "#d28e05", "#e76624"][i % 4], description: "" }));
    addSchema.mutate({ name: String(f.get("name")), labels: defs });
    e.currentTarget.reset();
  };

  const onDataset = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const hz = Number(f.get("sample_rate_hz"));
    const chans = String(f.get("channels") || "").split(",").map((s) => s.trim()).filter(Boolean);
    createDataset.mutate({
      name: String(f.get("name")),
      version: String(f.get("version") || "v1"),
      description: String(f.get("description") || ""),
      segment_ids: pickedIds,
      channels: chans,
      sample_rate_hz: hz > 0 ? hz : null,
    });
    e.currentTarget.reset();
  };

  const togglePick = (id: string) => setPickedIds((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]));
  const approvedProgramSegs = (segments.data ?? []).filter((s) => s.review_status === "approved" && s.program_id === programId);

  return (
    <>
      <div className="two-col">
        <PanelFrame title="Label schemas">
          {canWrite && (
            <form className="tr-form" onSubmit={onSchema}>
              <input name="name" placeholder="Schema name, e.g. Flight Maneuvers" required maxLength={200} />
              <input name="labels" placeholder="Labels (comma-separated: climb, cruise, descent, hard_braking)" required />
              <button className="btn primary small">Add schema</button>
            </form>
          )}
          <div className="table-wrap">
            <table>
              <tbody>
                {schemas.data?.map((s) => (
                  <tr key={s.id}><td><b>{s.name}</b><div className="small muted">{s.labels.map((l) => l.name).join(" · ")}</div></td></tr>
                ))}
                {schemas.data?.length === 0 && <tr><td className="muted small">No label schemas defined yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </PanelFrame>

        <PanelFrame title="Auto-propose segments from telemetry">
          {canWrite && (
            <div className="tr-form">
              <select value={autoRunId} onChange={(e) => setAutoRunId(e.target.value)} aria-label="Run for auto-propose">
                <option value="">Select ready run…</option>
                {runs.data?.filter((r) => r.status === "ready").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
              </select>
              <button className="btn primary small" disabled={!autoRunId || autoPropose.isPending} onClick={() => autoPropose.mutate(autoRunId)}>
                Auto-propose segments
              </button>
            </div>
          )}
          <p className="muted small" style={{ padding: "0 12px 12px" }}>
            Detects PX4 flight modes / climb / descent, J1939 CAN overspeed & ABS braking, STANAG 4609 target locks, and static-fire burns.
          </p>
        </PanelFrame>
      </div>

      <PanelFrame title="Segment reviewer" actions={approvedProgramSegs.length > 0 && canWrite ? (
        <button className="btn ghost small" onClick={() => setPickedIds(approvedProgramSegs.map((s) => s.id))}>Select all approved ({approvedProgramSegs.length})</button>
      ) : undefined}>
        <div className="table-wrap">
          <table>
            <thead><tr><th style={{ width: 32 }} /><th>Review</th><th>Run (SHA-256)</th><th>Label</th><th>Window</th><th>Split</th><th>Source</th><th /></tr></thead>
            <tbody>
              {segments.data?.map((s) => {
                const ic = s.review_status === "approved" ? "✓" : s.review_status === "rejected" ? "✕" : "◔";
                const cls = s.review_status === "approved" ? "s-good" : s.review_status === "rejected" ? "s-critical" : "s-warning";
                const canPick = s.review_status === "approved" && s.program_id === programId;
                return (
                  <tr key={s.id}>
                    <td>{canPick && <input type="checkbox" checked={pickedIds.includes(s.id)} onChange={() => togglePick(s.id)} aria-label={`Include ${s.label}`} />}</td>
                    <td><span className={`stat-icon ${cls}`}>{ic}</span> {s.review_status}</td>
                    <td className="small"><a href={`#/runs/${s.run_id}?t0=${s.t0_s}&t1=${s.t1_s}`}>{s.run_name ?? s.run_id}</a>
                      <div className="mono muted">{s.raw_sha256 ? `${s.raw_sha256.slice(0, 14)}…` : ""}</div></td>
                    <td><span className="tag">{s.label}</span></td>
                    <td className="mono small">{s.t0_s.toFixed(2)}–{s.t1_s.toFixed(2)} s</td>
                    <td>
                      {canWrite ? (
                        <select value={s.split} onChange={(e) => review.mutate({ id: s.id, review_status: s.review_status, split: e.target.value })}>
                          <option value="train">train</option><option value="val">val</option><option value="test">test</option>
                        </select>
                      ) : s.split}
                    </td>
                    <td className="small muted">{s.source}</td>
                    <td className="right">
                      {canWrite && s.review_status !== "approved" && <button className="btn ghost small" onClick={() => review.mutate({ id: s.id, review_status: "approved" })}>Approve</button>}
                      {canWrite && s.review_status !== "rejected" && <button className="btn ghost small" onClick={() => review.mutate({ id: s.id, review_status: "rejected" })}>Reject</button>}
                    </td>
                  </tr>
                );
              })}
              {segments.data?.length === 0 && <tr><td colSpan={8} className="muted small">No segments yet. Label a window on a run or click Auto-propose above.</td></tr>}
            </tbody>
          </table>
        </div>
      </PanelFrame>

      <PanelFrame title="Curated datasets (SHA-256 lineage & export)">
        {canWrite && (
          <form className="tr-form" onSubmit={onDataset}>
            <input name="name" placeholder="Dataset name, e.g. uav-maneuvers" required maxLength={200} />
            <input name="version" defaultValue="v1" placeholder="v1" required maxLength={40} style={{ maxWidth: 80 }} />
            <input name="channels" placeholder="Channels (comma-sep, optional = inferred)" />
            <input name="sample_rate_hz" type="number" step="any" min="0.1" placeholder="Hz (optional)" style={{ maxWidth: 110 }} />
            <input name="description" placeholder="Notes" maxLength={500} />
            <button className="btn primary small" disabled={pickedIds.length === 0 || createDataset.isPending}>
              Lock dataset ({pickedIds.length} segments)
            </button>
          </form>
        )}
        <div className="table-wrap">
          <table>
            <thead><tr><th>Dataset</th><th>Segments</th><th>Splits</th><th>Sources (raw SHA-256)</th><th className="right">Export</th></tr></thead>
            <tbody>
              {datasets.data?.map((d) => {
                const srcs = Object.values(d.manifest?.sources ?? {});
                return (
                  <tr key={d.id}>
                    <td><b>{d.name}</b> <span className="pill small">{d.version}</span>
                      {d.program_name && <div className="small muted">{d.program_name}</div>}</td>
                    <td className="mono small">{d.manifest?.segment_count ?? d.segment_ids.length}</td>
                    <td className="mono small">{Object.entries(d.manifest?.splits ?? {}).map(([k, v]) => `${k}:${v}`).join(" · ") || "—"}</td>
                    <td className="mono small muted">{srcs.map((s) => `${s.name} (${s.sha256.slice(0, 10)}…)`).join(", ") || "—"}</td>
                    <td className="right">
                      <button className="btn ghost small" onClick={() => openAuthed(`/datasets/${d.id}/export.json`, `${d.name}-${d.version}.json`)}>Export JSON</button>
                      <button className="btn ghost small" onClick={() => openAuthed(`/datasets/${d.id}/export.jsonl`, `${d.name}-${d.version}.jsonl`)}>Export JSONL</button>
                    </td>
                  </tr>
                );
              })}
              {datasets.data?.length === 0 && <tr><td colSpan={5} className="muted small">Approve segments above and lock a versioned dataset.</td></tr>}
            </tbody>
          </table>
        </div>
      </PanelFrame>
    </>
  );
}
