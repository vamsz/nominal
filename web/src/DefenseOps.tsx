import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";

import { api } from "./auth";
import { ago, Asset, Run, toast } from "./lib";
import { openAuthed } from "./Verification";
import { PanelFrame } from "./Workbook";

type PlanRow = { id: string; name: string };
type CardPoint = { code: string; condition: string; target: string; limit_text: string; abort_rule: string; status: string };
type PreflightItem = { item: string; checked: boolean };
type TestCard = {
  id: string; program_id: string; card_number: string; title: string; asset_id: string | null; plan_id: string | null;
  run_id: string | null; pilot: string; conductor: string; weather_limits: string; abort_criteria: string;
  preflight_items: PreflightItem[]; points: CardPoint[]; status: string; created_at: string;
};
type Fracas = {
  id: string; code: string; title: string; severity: string; status: string; asset_id: string | null;
  failure_run_id: string | null; retest_run_id: string | null; t0_s: number | null; t1_s: number | null;
  failure_mode: string; root_cause: string; corrective_action: string; waiver_reason: string; owner: string;
  closed_by: string | null; closed_at: string | null; created_at: string;
};
type CalCert = {
  id: string; program_id: string | null; asset_id: string | null; sensor_name: string; serial_number: string;
  channel_pattern: string; cert_number: string; lab_name: string; uncertainty: string;
  calibrated_at: string; expires_at: string; status: string; effective_status: "active" | "expired" | "revoked"; is_expired: boolean;
};
type CalCheck = { run_id: string; ok: boolean; expired: CalCert[]; revoked: CalCert[]; valid: CalCert[]; missing_channels: string[]; all_covered: boolean };
type HilBench = { id: string; name: string; location: string; hardware_stack: string; icd_summary: string; status: "available" | "maintenance" | "offline" };
type HilBooking = {
  id: string; bench_id: string; bench_name: string; title: string; firmware_version: string; setup_notes: string;
  start_at: string; end_at: string; run_id: string | null; flight_compare_run_id: string | null; status: string;
};
type HilCompare = {
  booking_id: string; hil_run: { id: string; name: string; sha256: string }; flight_run: { id: string; name: string; sha256: string };
  shared_channels: number; channels: { channel: string; unit: string; samples: number; rms_error: number; peak_diff: number; mean_bias: number }[];
};

const NEXT_CARD: Record<string, string> = { draft: "briefed", briefed: "active", active: "debriefed", debriefed: "closed" };
const CARD_BADGE: Record<string, [string, string]> = {
  draft: ["○", "s-warning"], briefed: ["◔", "s-warning"], active: ["◔", "s-good"], debriefed: ["◔", "s-good"], closed: ["✓", "s-good"],
};
const NEXT_FRACAS: Record<string, string> = { open: "root_cause", root_cause: "corrective_action", corrective_action: "retest", retest: "closed" };

// ---------- 1. Flight Test Cards ----------

export function TestCardsTab({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const cards = useQuery({ queryKey: ["test-cards", programId], queryFn: () => api<TestCard[]>(`/programs/${programId}/test-cards`) });
  const plans = useQuery({ queryKey: ["plans", programId], queryFn: () => api<PlanRow[]>(`/programs/${programId}/test-plans`) });
  const runs = useQuery({ queryKey: ["runs", programId], queryFn: () => api<Run[]>(`/programs/${programId}/runs`) });
  const assets = useQuery({ queryKey: ["assets"], queryFn: () => api<Asset[]>("/assets") });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["test-cards", programId] });

  const create = useMutation({
    mutationFn: (b: object) => api<TestCard>(`/programs/${programId}/test-cards`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (c) => { refresh(); setSelectedId(c.id); toast(`Sortie card ${c.card_number} created`); },
    onError: (e) => toast(e.message, "err"),
  });
  const transition = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) => api<TestCard>(`/test-cards/${id}/transition`, { method: "POST", body: JSON.stringify({ status }) }),
    onSuccess: () => { refresh(); toast("Card status updated"); },
    onError: (e) => toast(e.message, "err"),
  });
  const syncChecks = useMutation({
    mutationFn: ({ id, run_id }: { id: string; run_id?: string }) => api<TestCard>(`/test-cards/${id}/sync-checks`, { method: "POST", body: JSON.stringify({ run_id: run_id || null }) }),
    onSuccess: () => { refresh(); toast("Test card points synced from run checks"); },
    onError: (e) => toast(e.message, "err"),
  });

  const active = cards.data?.find((c) => c.id === selectedId) ?? cards.data?.[0];

  const onCreate = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const pre = String(f.get("preflight") || "").split("\n").map((s) => s.trim()).filter(Boolean).map((item) => ({ item, checked: false }));
    create.mutate({
      card_number: String(f.get("card_number")),
      title: String(f.get("title")),
      plan_id: String(f.get("plan_id")) || null,
      asset_id: String(f.get("asset_id")) || null,
      pilot: String(f.get("pilot") || ""),
      conductor: String(f.get("conductor") || ""),
      weather_limits: String(f.get("weather_limits") || ""),
      abort_criteria: String(f.get("abort_criteria") || ""),
      preflight_items: pre,
    });
    e.currentTarget.reset();
  };

  return (
    <div className="two-col wide-left">
      <PanelFrame title="Flight test cards">
        {canWrite && (
          <form className="tr-form" onSubmit={onCreate}>
            <input name="card_number" placeholder="FTC-001" required maxLength={40} style={{ maxWidth: 110 }} />
            <input name="title" placeholder="Sortie title, e.g. Block 2 Envelope Expansion" required maxLength={300} />
            <select name="plan_id" defaultValue=""><option value="">Plan (optional)</option>{plans.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
            <select name="asset_id" defaultValue=""><option value="">Asset (optional)</option>{assets.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
            <input name="pilot" placeholder="Pilot / PIC" maxLength={200} />
            <input name="conductor" placeholder="Test conductor" maxLength={200} />
            <input name="weather_limits" placeholder="Weather limits (e.g. wind < 15 kt)" maxLength={2000} />
            <input name="abort_criteria" placeholder="Abort criteria" maxLength={5000} />
            <input name="preflight" placeholder="Preflight items (optional)" maxLength={1000} />
            <button className="btn primary small">Create card</button>
          </form>
        )}
        <div className="table-wrap">
          <table>
            <thead><tr><th>Card</th><th>Status</th><th>Pilot / Conductor</th><th className="right">Points</th></tr></thead>
            <tbody>
              {cards.data?.map((c) => {
                const [ic, cls] = CARD_BADGE[c.status] ?? ["○", "s-warning"];
                return (
                  <tr key={c.id} className={active?.id === c.id ? "selected" : "clickable"} onClick={() => setSelectedId(c.id)}>
                    <td><b className="mono">{c.card_number}</b> {c.title}</td>
                    <td><span className={`stat-icon ${cls}`}>{ic}</span> {c.status}</td>
                    <td className="small muted">{c.pilot || "—"} / {c.conductor || "—"}</td>
                    <td className="right mono small">{c.points.length}</td>
                  </tr>
                );
              })}
              {cards.data?.length === 0 && <tr><td colSpan={4} className="muted small">No flight test cards yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </PanelFrame>

      {active ? (
        <PanelFrame title={`${active.card_number} · ${active.title}`} actions={<>
          <button className="btn ghost small" onClick={() => openAuthed(`/test-cards/${active.id}/print.html`)}>Print card</button>
          {canWrite && NEXT_CARD[active.status] && (
            <button className="btn primary small" onClick={() => transition.mutate({ id: active.id, status: NEXT_CARD[active.status] })}>
              Move to {NEXT_CARD[active.status]}
            </button>
          )}
        </>}>
          <div className="def-detail">
            <div className="small muted">Status: <b>{active.status}</b> · Pilot: {active.pilot || "—"} · Conductor: {active.conductor || "—"}</div>
            {(active.weather_limits || active.abort_criteria) && (
              <div className="small"><b>Limits:</b> {active.weather_limits || "—"} · <b>Abort:</b> {active.abort_criteria || "—"}</div>
            )}
            {canWrite && (
              <div className="row">
                <select value={active.run_id ?? ""} onChange={(e) => e.target.value && syncChecks.mutate({ id: active.id, run_id: e.target.value })}>
                  <option value="">Link run & sync check verdicts…</option>
                  {runs.data?.filter((r) => r.status === "ready").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
                {active.run_id && <button className="btn ghost small" onClick={() => syncChecks.mutate({ id: active.id })}>Re-sync</button>}
              </div>
            )}
            {active.run_id && <div className="small"><a href={`#/runs/${active.run_id}`}>Open linked sortie run →</a></div>}
            <div className="table-wrap">
              <table>
                <thead><tr><th>Point</th><th>Condition</th><th>Target</th><th>Status</th></tr></thead>
                <tbody>
                  {active.points.map((p, i) => (
                    <tr key={i}>
                      <td className="mono small">{p.code}</td>
                      <td className="small">{p.condition || "—"}</td>
                      <td className="small">{p.target || "—"}</td>
                      <td><span className={`verdict-pill v-${p.status === "pass" ? "pass" : p.status === "fail" || p.status === "aborted" ? "fail" : "no_data"}`}>{p.status}</span></td>
                    </tr>
                  ))}
                  {active.points.length === 0 && <tr><td colSpan={4} className="muted small">Link a test plan at creation to populate sortie points.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        </PanelFrame>
      ) : (
        <section className="glass card muted empty">Select a flight test card to view or print it.</section>
      )}
    </div>
  );
}

// ---------- 2. FRACAS ----------

export function FracasTab({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["fracas", programId], queryFn: () => api<Fracas[]>(`/programs/${programId}/fracas`) });
  const runs = useQuery({ queryKey: ["runs", programId], queryFn: () => api<Run[]>(`/programs/${programId}/runs`) });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["fracas", programId] });

  const create = useMutation({
    mutationFn: (b: object) => api<Fracas>(`/programs/${programId}/fracas`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (r) => { refresh(); setSelectedId(r.id); toast(`${r.code} opened`); },
    onError: (e) => toast(e.message, "err"),
  });
  const transition = useMutation({
    mutationFn: ({ id, body }: { id: string; body: object }) => api<Fracas>(`/fracas/${id}/transition`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: (r) => { refresh(); toast(`${r.code} → ${r.status}`); },
    onError: (e) => toast(e.message, "err"),
  });

  const active = list.data?.find((x) => x.id === selectedId) ?? list.data?.[0];

  const onCreate = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    create.mutate({
      code: String(f.get("code") || ""),
      title: String(f.get("title")),
      severity: String(f.get("severity") || "major"),
      failure_run_id: String(f.get("failure_run_id")) || null,
      failure_mode: String(f.get("failure_mode") || ""),
      owner: String(f.get("owner") || ""),
    });
    e.currentTarget.reset();
  };

  const onTransition = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!active) return;
    const f = new FormData(e.currentTarget);
    transition.mutate({
      id: active.id,
      body: {
        status: String(f.get("status")),
        root_cause: String(f.get("root_cause") || ""),
        corrective_action: String(f.get("corrective_action") || ""),
        retest_run_id: String(f.get("retest_run_id")) || null,
        waiver_reason: String(f.get("waiver_reason") || ""),
      },
    });
  };

  return (
    <div className="two-col wide-left">
      <PanelFrame title="FRACAS reports">
        {canWrite && (
          <form className="tr-form" onSubmit={onCreate}>
            <input name="code" placeholder="Auto code" maxLength={40} style={{ maxWidth: 100 }} />
            <input name="title" placeholder="Failure title" required maxLength={300} />
            <select name="severity" defaultValue="major"><option value="critical">critical</option><option value="major">major</option><option value="minor">minor</option></select>
            <select name="failure_run_id" defaultValue=""><option value="">Failure run…</option>{runs.data?.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
            <input name="failure_mode" placeholder="Failure mode" maxLength={5000} />
            <input name="owner" placeholder="Owner" maxLength={320} style={{ maxWidth: 140 }} />
            <button className="btn primary small">Open FRACAS</button>
          </form>
        )}
        <div className="table-wrap">
          <table>
            <thead><tr><th>Code</th><th>Severity</th><th>Title</th><th>Status</th></tr></thead>
            <tbody>
              {list.data?.map((r) => (
                <tr key={r.id} className={active?.id === r.id ? "selected" : "clickable"} onClick={() => setSelectedId(r.id)}>
                  <td className="mono small">{r.code}</td>
                  <td><span className={`sev sev-${r.severity === "critical" ? "critical" : r.severity === "major" ? "high" : "low"}`}>{r.severity}</span></td>
                  <td>{r.title}<div className="small muted">{r.owner || "unassigned"} · {ago(r.created_at)}</div></td>
                  <td><span className={`stat-icon ${r.status === "closed" ? "s-good" : "s-warning"}`}>{r.status === "closed" ? "✓" : "◔"}</span> {r.status}</td>
                </tr>
              ))}
              {list.data?.length === 0 && <tr><td colSpan={4} className="muted small">No FRACAS reports yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </PanelFrame>

      {active ? (
        <PanelFrame title={`${active.code} · ${active.title}`} actions={<button className="btn ghost small" onClick={() => openAuthed(`/fracas/${active.id}/report.html`)}>Report HTML</button>}>
          <div className="def-detail">
            <div className="small muted">Status: <b>{active.status}</b> · Severity: <b>{active.severity}</b> · Owner: {active.owner || "—"}</div>
            {active.failure_run_id && <div className="small"><a href={`#/runs/${active.failure_run_id}`}>Failure evidence run →</a></div>}
            {active.retest_run_id && <div className="small"><a href={`#/runs/${active.retest_run_id}`}>Retest verification run →</a></div>}
            {canWrite && active.status !== "closed" && (
              <form key={active.id + active.status} className="def-form" onSubmit={onTransition}>
                <label className="small">Next state
                  <select name="status" defaultValue={NEXT_FRACAS[active.status] ?? "closed"}>
                    {active.status === "open" && <option value="root_cause">root_cause</option>}
                    {active.status === "root_cause" && <option value="corrective_action">corrective_action</option>}
                    {active.status === "corrective_action" && <><option value="retest">retest</option><option value="closed">closed (waiver)</option></>}
                    {active.status === "retest" && <><option value="closed">closed</option><option value="corrective_action">corrective_action</option></>}
                  </select>
                </label>
                <label className="small">Root cause<textarea name="root_cause" rows={2} defaultValue={active.root_cause} placeholder="Root cause analysis…" /></label>
                <label className="small">Corrective action<textarea name="corrective_action" rows={2} defaultValue={active.corrective_action} placeholder="Engineering fix / ECO…" /></label>
                <label className="small">Retest run (must be ready)
                  <select name="retest_run_id" defaultValue={active.retest_run_id ?? ""}>
                    <option value="">None (use waiver below to close)</option>
                    {runs.data?.filter((r) => r.status === "ready").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                  </select>
                </label>
                <label className="small">Waiver reason (if closing without retest)<input name="waiver_reason" defaultValue={active.waiver_reason} placeholder="Explicit disposition / waiver" /></label>
                <button className="btn primary small">Advance FRACAS</button>
              </form>
            )}
            {active.status === "closed" && (
              <div className="small">
                <div><b>Root cause:</b> {active.root_cause}</div>
                <div><b>Corrective action:</b> {active.corrective_action}</div>
                {active.waiver_reason && <div><b>Waiver:</b> {active.waiver_reason}</div>}
                <div className="s-good-text">✓ Closed by {active.closed_by}</div>
              </div>
            )}
          </div>
        </PanelFrame>
      ) : (
        <section className="glass card muted empty">Select a FRACAS report to inspect root cause & closure.</section>
      )}
    </div>
  );
}

// ---------- 3. Calibration Manager ----------

export function CalibrationTab({ programId, canWrite, isAdmin }: { programId: string; canWrite: boolean; isAdmin: boolean }) {
  const qc = useQueryClient();
  const certs = useQuery({ queryKey: ["calibrations", programId], queryFn: () => api<CalCert[]>(`/programs/${programId}/calibrations`) });
  const assets = useQuery({ queryKey: ["assets"], queryFn: () => api<Asset[]>("/assets") });
  const runs = useQuery({ queryKey: ["runs", programId], queryFn: () => api<Run[]>(`/programs/${programId}/runs`) });
  const [checkRunId, setCheckRunId] = useState("");
  const check = useQuery({
    queryKey: ["cal-check", programId, checkRunId],
    enabled: !!checkRunId,
    queryFn: () => api<CalCheck>(`/programs/${programId}/calibration-check?run_id=${checkRunId}`),
  });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["calibrations", programId] }); qc.invalidateQueries({ queryKey: ["cal-check", programId] }); };

  const create = useMutation({
    mutationFn: (b: object) => api<CalCert>(`/programs/${programId}/calibrations`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (c) => { refresh(); toast(`Certificate ${c.cert_number} registered`); },
    onError: (e) => toast(e.message, "err"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/calibrations/${id}/revoke`, { method: "POST" }),
    onSuccess: () => { refresh(); toast("Certificate revoked"); },
    onError: (e) => toast(e.message, "err"),
  });

  const onCreate = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    create.mutate({
      sensor_name: String(f.get("sensor_name")),
      serial_number: String(f.get("serial_number") || ""),
      channel_pattern: String(f.get("channel_pattern")),
      cert_number: String(f.get("cert_number")),
      lab_name: String(f.get("lab_name") || ""),
      uncertainty: String(f.get("uncertainty") || ""),
      calibrated_at: new Date(String(f.get("calibrated_at"))).toISOString(),
      expires_at: new Date(String(f.get("expires_at"))).toISOString(),
      asset_id: String(f.get("asset_id")) || null,
      org_wide: isAdmin && f.get("org_wide") === "on",
    });
    e.currentTarget.reset();
  };

  return (
    <>
      <PanelFrame title="Sensor calibration certificates">
        {canWrite && (
          <form className="tr-form" onSubmit={onCreate}>
            <input name="sensor_name" placeholder="Sensor, e.g. Load Cell LC-500" required maxLength={200} />
            <input name="serial_number" placeholder="Serial #" maxLength={100} style={{ maxWidth: 110 }} />
            <input name="channel_pattern" placeholder="Channel glob, e.g. sensor_combined.*" required maxLength={255} />
            <input name="cert_number" placeholder="Cert #" required maxLength={100} style={{ maxWidth: 110 }} />
            <input name="lab_name" placeholder="Cal lab" maxLength={200} />
            <input name="uncertainty" placeholder="±0.2%" maxLength={100} style={{ maxWidth: 90 }} />
            <select name="asset_id" defaultValue=""><option value="">Any asset</option>{assets.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
            <input name="calibrated_at" type="date" required aria-label="Calibrated at" />
            <input name="expires_at" type="date" required aria-label="Expires at" />
            {isAdmin && <label className="small"><input type="checkbox" name="org_wide" /> Org-wide</label>}
            <button className="btn primary small">Add cert</button>
          </form>
        )}
        <div className="table-wrap">
          <table>
            <thead><tr><th>Status</th><th>Sensor / Cert</th><th>Channel pattern</th><th>Lab / Uncertainty</th><th>Expires</th><th /></tr></thead>
            <tbody>
              {certs.data?.map((c) => {
                const ic = c.effective_status === "active" ? "✓" : "✕";
                const cls = c.effective_status === "active" ? "s-good" : "s-critical";
                return (
                  <tr key={c.id}>
                    <td><span className={`stat-icon ${cls}`}>{ic}</span> {c.effective_status}</td>
                    <td><b>{c.sensor_name}</b> <span className="mono small muted">{c.cert_number}{c.serial_number ? ` · SN ${c.serial_number}` : ""}</span></td>
                    <td className="mono small">{c.channel_pattern}</td>
                    <td className="small muted">{c.lab_name || "—"} {c.uncertainty ? `(${c.uncertainty})` : ""}</td>
                    <td className="mono small">{new Date(c.expires_at).toLocaleDateString()}</td>
                    <td className="right">{canWrite && c.status === "active" && <button className="btn ghost small" onClick={() => revoke.mutate(c.id)}>Revoke</button>}</td>
                  </tr>
                );
              })}
              {certs.data?.length === 0 && <tr><td colSpan={6} className="muted small">No calibration certificates registered yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </PanelFrame>

      <PanelFrame title="Run calibration audit">
        <div className="tr-form">
          <select value={checkRunId} onChange={(e) => setCheckRunId(e.target.value)} aria-label="Select run to check calibration">
            <option value="">Select a run to verify calibration compliance…</option>
            {runs.data?.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </div>
        {check.data && (
          <div className="def-detail small">
            <div>
              <span className={`stat-icon ${check.data.ok ? "s-good" : "s-critical"}`}>{check.data.ok ? "✓" : "✕"}</span>{" "}
              {check.data.ok ? "No expired calibrations matching this run." : `${check.data.expired.length} expired calibration(s) block procedure execution!`}
              {" · "}<span className="muted">{check.data.valid.length} active · {check.data.missing_channels.length} uncovered channels</span>
            </div>
          </div>
        )}
      </PanelFrame>
    </>
  );
}

export function RunCalBadge({ runId }: { runId: string }) {
  const cal = useQuery({ queryKey: ["run-cal", runId], queryFn: () => api<CalCheck>(`/runs/${runId}/calibration-status`) });
  if (!cal.data) return null;
  if (cal.data.expired.length > 0) {
    return <span className="pill status-failed" title={cal.data.expired.map((x) => `${x.sensor_name} (${x.cert_number})`).join(", ")}>✕ {cal.data.expired.length} calibration expired</span>;
  }
  if (cal.data.valid.length > 0) {
    return <span className="pill status-ready">✓ {cal.data.valid.length} cal active</span>;
  }
  return null;
}

// ---------- 4. HIL Bench Manager ----------

export function HilBenchesTab({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const benches = useQuery({ queryKey: ["hil-benches"], queryFn: () => api<HilBench[]>("/hil/benches") });
  const bookings = useQuery({ queryKey: ["hil-bookings", programId], queryFn: () => api<HilBooking[]>(`/programs/${programId}/hil-bookings`) });
  const runs = useQuery({ queryKey: ["runs", programId], queryFn: () => api<Run[]>(`/programs/${programId}/runs`) });
  const [cmpId, setCmpId] = useState<string | null>(null);
  const cmp = useQuery({ queryKey: ["hil-compare", cmpId], enabled: !!cmpId, queryFn: () => api<HilCompare>(`/hil-bookings/${cmpId}/compare`) });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["hil-benches"] }); qc.invalidateQueries({ queryKey: ["hil-bookings", programId] }); };

  const addBench = useMutation({
    mutationFn: (b: object) => api<HilBench>("/hil/benches", { method: "POST", body: JSON.stringify(b) }),
    onSuccess: (b) => { refresh(); toast(`HIL bench ${b.name} registered`); },
    onError: (e) => toast(e.message, "err"),
  });
  const addBooking = useMutation({
    mutationFn: (b: object) => api<HilBooking>(`/programs/${programId}/hil-bookings`, { method: "POST", body: JSON.stringify(b) }),
    onSuccess: () => { refresh(); toast("HIL bench booked"); },
    onError: (e) => toast(e.message, "err"),
  });
  const patchBooking = useMutation({
    mutationFn: ({ id, body }: { id: string; body: object }) => api<HilBooking>(`/hil-bookings/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    onSuccess: () => { refresh(); qc.invalidateQueries({ queryKey: ["hil-compare"] }); toast("Booking updated"); },
    onError: (e) => toast(e.message, "err"),
  });

  const onBench = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    addBench.mutate({
      name: String(f.get("name")), location: String(f.get("location") || ""),
      hardware_stack: String(f.get("hardware_stack") || ""), icd_summary: String(f.get("icd_summary") || ""),
    });
    e.currentTarget.reset();
  };

  const onBook = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    addBooking.mutate({
      bench_id: String(f.get("bench_id")),
      title: String(f.get("title")),
      firmware_version: String(f.get("firmware_version") || ""),
      setup_notes: String(f.get("setup_notes") || ""),
      start_at: new Date(String(f.get("start_at"))).toISOString(),
      end_at: new Date(String(f.get("end_at"))).toISOString(),
      run_id: String(f.get("run_id")) || null,
      flight_compare_run_id: String(f.get("flight_compare_run_id")) || null,
    });
    e.currentTarget.reset();
  };

  return (
    <>
      <div className="two-col">
        <PanelFrame title="HIL benches">
          {canWrite && (
            <form className="tr-form" onSubmit={onBench}>
              <input name="name" placeholder="Bench name, e.g. HIL-Bay-2" required maxLength={200} />
              <input name="location" placeholder="Lab / Bay" maxLength={200} />
              <input name="hardware_stack" placeholder="Hardware stack (Pixhawk 6X + Gazebo)" maxLength={2000} />
              <button className="btn primary small">Add bench</button>
            </form>
          )}
          <div className="table-wrap">
            <table>
              <thead><tr><th>Status</th><th>Bench</th><th>Hardware stack</th></tr></thead>
              <tbody>
                {benches.data?.map((b) => (
                  <tr key={b.id}>
                    <td><span className={`stat-icon ${b.status === "available" ? "s-good" : b.status === "offline" ? "s-critical" : "s-warning"}`}>{b.status === "available" ? "✓" : b.status === "offline" ? "✕" : "◔"}</span> {b.status}</td>
                    <td><b>{b.name}</b><div className="small muted">{b.location}</div></td>
                    <td className="small">{b.hardware_stack || "—"}</td>
                  </tr>
                ))}
                {benches.data?.length === 0 && <tr><td colSpan={3} className="muted small">No HIL benches registered.</td></tr>}
              </tbody>
            </table>
          </div>
        </PanelFrame>

        <PanelFrame title="Book HIL bench">
          {canWrite ? (
            <form className="def-form" onSubmit={onBook}>
              <select name="bench_id" required defaultValue=""><option value="">Select bench…</option>{benches.data?.map((b) => <option key={b.id} value={b.id}>{b.name} ({b.status})</option>)}</select>
              <input name="title" placeholder="Test session title" required maxLength={300} />
              <input name="firmware_version" placeholder="Firmware / build SHA" maxLength={200} />
              <div className="row">
                <input name="start_at" type="datetime-local" required aria-label="Start" />
                <input name="end_at" type="datetime-local" required aria-label="End" />
              </div>
              <div className="row">
                <select name="run_id" defaultValue=""><option value="">HIL run (optional)</option>{runs.data?.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
                <select name="flight_compare_run_id" defaultValue=""><option value="">Flight compare run…</option>{runs.data?.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
              </div>
              <button className="btn primary small">Book slot</button>
            </form>
          ) : <p className="muted small" style={{ padding: 12 }}>Read-only access.</p>}
        </PanelFrame>
      </div>

      <PanelFrame title="HIL bookings & HIL vs flight correlation">
        <div className="table-wrap">
          <table>
            <thead><tr><th>Status</th><th>Session</th><th>Bench</th><th>Window</th><th>Firmware</th><th /></tr></thead>
            <tbody>
              {bookings.data?.map((b) => (
                <tr key={b.id}>
                  <td><span className={`stat-icon ${b.status === "completed" ? "s-good" : b.status === "cancelled" ? "s-critical" : "s-warning"}`}>{b.status === "completed" ? "✓" : b.status === "cancelled" ? "✕" : "◔"}</span> {b.status}</td>
                  <td><b>{b.title}</b>{b.run_id && <div className="small"><a href={`#/runs/${b.run_id}`}>HIL run →</a></div>}</td>
                  <td className="small">{b.bench_name}</td>
                  <td className="mono small">{new Date(b.start_at).toLocaleString()} – {new Date(b.end_at).toLocaleTimeString()}</td>
                  <td className="mono small">{b.firmware_version || "—"}</td>
                  <td className="right">
                    {b.run_id && b.flight_compare_run_id && <button className="btn ghost small" onClick={() => setCmpId(b.id)}>Compare HIL vs flight</button>}
                    {canWrite && b.status !== "cancelled" && b.status !== "completed" && (
                      <button className="btn ghost small" onClick={() => patchBooking.mutate({ id: b.id, body: { status: "cancelled" } })}>Cancel</button>
                    )}
                  </td>
                </tr>
              ))}
              {bookings.data?.length === 0 && <tr><td colSpan={6} className="muted small">No HIL bookings yet.</td></tr>}
            </tbody>
          </table>
        </div>
        {cmp.data && (
          <div className="def-detail">
            <div className="small"><b>HIL vs Flight:</b> {cmp.data.hil_run.name} vs {cmp.data.flight_run.name} · {cmp.data.shared_channels} shared channels</div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Channel</th><th>Samples</th><th>RMS error</th><th>Peak diff</th><th>Mean bias</th></tr></thead>
                <tbody>
                  {cmp.data.channels.map((ch) => (
                    <tr key={ch.channel}>
                      <td className="mono small">{ch.channel} {ch.unit && <span className="muted">[{ch.unit}]</span>}</td>
                      <td className="mono small">{ch.samples}</td>
                      <td className="mono small">{ch.rms_error.toPrecision(4)}</td>
                      <td className="mono small">{ch.peak_diff.toPrecision(4)}</td>
                      <td className="mono small">{ch.mean_bias.toPrecision(4)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </PanelFrame>
    </>
  );
}
