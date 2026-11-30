import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { api } from "./auth";
import { ago, Chan, go, label, Me, Run, toast } from "./lib";
import { TrackMap } from "./Map";
import { openAuthed } from "./Verification";
import { Panel } from "./Views";
import { PanelFrame } from "./Workbook";

type VesselProfile = {
  imo: string; mmsi: string; callsign: string; hull_class: string; max_depth_m: number | null;
  baseline_hours: number; service_interval_hours: number; last_service_hours: number;
  last_service_at: string | null; config_summary: string;
  status: "active" | "maintenance" | "drydock" | "decommissioned";
};
type VibPoint = { run_id: string; run_name: string; at: string; channel: string; rms: number };
type VesselSummary = {
  asset: { id: string; name: string; kind: string; serial: string; created_at: string };
  profile: VesselProfile;
  running_hours: number; run_hours: number; run_count: number;
  hours_since_service: number; next_maintenance_due_hours: number; maintenance_overdue: boolean;
  open_faults: number;
  latest_sea_trial: { run_id: string; run_name: string; verdict: string; certified_at: string | null } | null;
  vibration_trend: { points: VibPoint[]; slope_per_run: number | null };
};
type VesselLogItem = {
  id: string; asset_id: string; kind: string; severity: string; title: string; detail: string;
  hours_at_event: number | null; run_id: string | null; resolved_at: string | null;
  resolved_by: string | null; created_by: string; created_at: string;
};
type LiveResp = {
  feeds: { id: string; name: string; status: string; program: string; sample_count: number;
    source: { kind: string; port?: number }; age_s: number | null; stale: boolean }[];
};

const MARITIME_ASSET_KINDS = ["vessel", "uuv", "usv", "auv"] as const;
const VESSEL_STATUS: Record<string, [string, string, string]> = {
  active: ["✓", "Active", "s-good"],
  maintenance: ["!", "Maintenance", "s-warning"],
  drydock: ["!", "Drydock", "s-warning"],
  decommissioned: ["✕", "Decommissioned", "s-critical"],
};
const TRIAL_STATUS: Record<string, [string, string, string]> = {
  pass: ["✓", "Pass", "s-good"],
  conditional: ["!", "Conditional", "s-warning"],
  fail: ["✕", "Fail", "s-critical"],
};

const fmt = (v: number | null | undefined, d = 2, u = "") => (v == null ? "—" : `${v.toFixed(d)}${u ? ` ${u}` : ""}`);

// ==================== Maritime Operations Center (#/maritime) ====================

export function MaritimeOps({ me }: { me?: Me }) {
  const qc = useQueryClient();
  const canWrite = !!me?.roles.some((r) => ["org_admin", "program_lead", "test_engineer"].includes(r));
  const vessels = useQuery({ queryKey: ["maritime-vessels"], queryFn: () => api<VesselSummary[]>("/maritime/vessels") });
  const live = useQuery({ queryKey: ["live"], queryFn: () => api<LiveResp>("/live"), refetchInterval: 5000 });
  const initAsset = new URLSearchParams(window.location.hash.split("?")[1]).get("asset") ?? "";
  const [selectedId, setSelectedId] = useState(initAsset);

  const list = vessels.data ?? [];
  const activeId = list.some((v) => v.asset.id === selectedId) ? selectedId : (list[0]?.asset.id ?? "");
  const activeVessel = list.find((v) => v.asset.id === activeId);

  const marineFeeds = (live.data?.feeds ?? []).filter((f) =>
    ["nmea_udp", "ais_digitraffic"].includes(f.source.kind) && f.status === "live");

  const createVessel = useMutation({
    mutationFn: (body: { name: string; kind: string; serial: string }) =>
      api<{ id: string }>("/assets", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: (a) => {
      qc.invalidateQueries({ queryKey: ["maritime-vessels"] });
      qc.invalidateQueries({ queryKey: ["assets"] });
      setSelectedId(a.id);
      toast("Vessel registered");
    },
    onError: (e) => toast(e.message, "err"),
  });

  const totalHours = list.reduce((s, v) => s + v.running_hours, 0);
  const dueCount = list.filter((v) => v.maintenance_overdue).length;
  const faultCount = list.reduce((s, v) => s + v.open_faults, 0);

  return (
    <>
      <header className="page-head">
        <h2>Sea &amp; Maritime Operations</h2>
        <span className="muted small">Fleet vessels &amp; UUVs · running hours, maintenance scheduler, sea trials, AIS/NMEA streams</span>
        <div className="head-actions">
          <a className="btn ghost small" href="#/assets">All assets</a>
          <a className="btn ghost small" href="#/live">Live ops</a>
        </div>
      </header>

      <div className="tiles mar-tiles">
        <div className="tile">
          <div className="tile-label">Maritime fleet</div>
          <div className="tile-value">{list.length}</div>
          <div className="tile-sub">vessels, UUVs, USVs, AUVs</div>
        </div>
        <div className="tile">
          <div className="tile-label">Fleet running hours</div>
          <div className="tile-value">{totalHours.toFixed(1)} h</div>
          <div className="tile-sub">baseline + recorded runs</div>
        </div>
        <div className="tile">
          <div className="tile-label">Maintenance status</div>
          <div className="tile-value">
            <span className={`stat-icon ${dueCount ? "s-warning" : "s-good"}`}>{dueCount ? "!" : "✓"}</span>
            {dueCount ? `${dueCount} due` : "All clear"}
          </div>
          <div className="tile-sub">{dueCount ? "service interval exceeded" : "within service intervals"}</div>
        </div>
        <div className="tile">
          <div className="tile-label">Open faults</div>
          <div className="tile-value">
            <span className={`stat-icon ${faultCount ? "s-critical" : "s-good"}`}>{faultCount ? "✕" : "✓"}</span>
            {faultCount}
          </div>
          <div className="tile-sub">unresolved vessel faults</div>
        </div>
        <div className="tile">
          <div className="tile-label">Live AIS / NMEA</div>
          <div className="tile-value">{marineFeeds.length}</div>
          <div className="tile-sub">active marine streams</div>
        </div>
      </div>

      {canWrite && (
        <form className="glass card row" onSubmit={(e: FormEvent<HTMLFormElement>) => {
          e.preventDefault();
          const fd = new FormData(e.currentTarget);
          createVessel.mutate({ name: String(fd.get("name")), kind: String(fd.get("kind")), serial: String(fd.get("serial") || "") });
          e.currentTarget.reset();
        }}>
          <input name="name" placeholder="Register vessel / UUV, e.g. R/V Explorer or BlueROV-02" required maxLength={200} />
          <select name="kind" defaultValue="uuv">{MARITIME_ASSET_KINDS.map((k) => <option key={k} value={k}>{k.toUpperCase()}</option>)}</select>
          <input name="serial" placeholder="Hull / serial ID" maxLength={100} />
          <button className="btn primary" disabled={createVessel.isPending}>Add vessel</button>
        </form>
      )}

      {list.length === 0 ? (
        <div className="glass card empty">
          <p>No maritime vessels or UUVs registered yet.</p>
          <p className="muted small">Register a vessel, UUV, USV, or AUV above (or on Assets &amp; fleet) and link sea-trial runs to it.</p>
        </div>
      ) : (
        <div className="mar-grid">
          {list.map((v) => {
            const st = VESSEL_STATUS[v.profile.status] ?? VESSEL_STATUS.active;
            const tr = v.latest_sea_trial ? (TRIAL_STATUS[v.latest_sea_trial.verdict] ?? TRIAL_STATUS.conditional) : null;
            return (
              <button key={v.asset.id} className={`glass card mar-card ${v.asset.id === activeId ? "selected" : ""}`}
                onClick={() => setSelectedId(v.asset.id)}>
                <div className="mar-card-head">
                  <div>
                    <div className="tile-title">{v.asset.name}</div>
                    <div className="muted small mono">{v.asset.kind.toUpperCase()}{v.profile.hull_class ? ` · ${v.profile.hull_class}` : ""}{v.profile.mmsi ? ` · MMSI ${v.profile.mmsi}` : ""}</div>
                  </div>
                  <span className="outcome"><span className={`stat-icon ${st[2]}`}>{st[0]}</span>{st[1]}</span>
                </div>
                <div className="mar-card-stats mono small">
                  <div><span className="muted">Hours</span><b>{v.running_hours.toFixed(1)} h</b> ({v.run_count} runs)</div>
                  <div><span className="muted">Next service</span>
                    <b className={v.maintenance_overdue ? "s-warning-text" : ""}>
                      {v.maintenance_overdue ? "DUE NOW" : `in ${v.next_maintenance_due_hours.toFixed(1)} h`}
                    </b>
                  </div>
                  <div><span className="muted">Open faults</span>
                    <b className={v.open_faults ? "s-critical-text" : ""}>{v.open_faults}</b>
                  </div>
                  <div><span className="muted">Latest trial</span>
                    {tr ? <span className="outcome"><span className={`stat-icon ${tr[2]}`}>{tr[0]}</span>{tr[1]}</span> : <span className="muted">—</span>}
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      )}

      {activeVessel && <VesselDrawer vessel={activeVessel} canWrite={canWrite} />}

      {marineFeeds.length > 0 && (
        <PanelFrame title="Live AIS &amp; NMEA streams">
          <div className="table-wrap"><table>
            <thead><tr><th>Feed</th><th>Program</th><th>Type</th><th className="right">Samples</th><th>Status</th></tr></thead>
            <tbody>{marineFeeds.map((f) => (
              <tr key={f.id} className="clickable" onClick={() => go(`/live/${f.id}`)}>
                <td><b>{f.name}</b></td><td className="muted small">{f.program}</td>
                <td className="mono small">{f.source.kind}</td>
                <td className="mono small right">{f.sample_count.toLocaleString()}</td>
                <td><span className="outcome"><span className={`stat-icon ${f.stale ? "s-warning" : "s-good"}`}>{f.stale ? "!" : "✓"}</span>{f.stale ? "quiet" : "live"}</span></td>
              </tr>
            ))}</tbody>
          </table></div>
        </PanelFrame>
      )}
    </>
  );
}

function VesselDrawer({ vessel, canWrite }: { vessel: VesselSummary; canWrite: boolean }) {
  const qc = useQueryClient();
  const id = vessel.asset.id;
  const logs = useQuery({ queryKey: ["vessel-logs", id], queryFn: () => api<VesselLogItem[]>(`/assets/${id}/vessel/logs`) });
  const [p, setP] = useState<VesselProfile>(vessel.profile);
  useEffect(() => { setP(vessel.profile); }, [vessel]);

  const saveProfile = useMutation({
    mutationFn: () => api(`/assets/${id}/vessel`, { method: "PUT", body: JSON.stringify(p) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["maritime-vessels"] }); toast("Vessel record updated"); },
    onError: (e) => toast(e.message, "err"),
  });
  const addLog = useMutation({
    mutationFn: (body: Record<string, unknown>) => api(`/assets/${id}/vessel/logs`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["vessel-logs", id] });
      qc.invalidateQueries({ queryKey: ["maritime-vessels"] });
      toast("Log entry recorded");
    },
    onError: (e) => toast(e.message, "err"),
  });
  const resolveLog = useMutation({
    mutationFn: (logId: string) => api(`/vessel-logs/${logId}/resolve`, { method: "PATCH" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["vessel-logs", id] });
      qc.invalidateQueries({ queryKey: ["maritime-vessels"] });
      toast("Entry resolved");
    },
    onError: (e) => toast(e.message, "err"),
  });

  const vibPts = vessel.vibration_trend.points;

  return (
    <section className="glass card mar-drawer">
      <div className="section-head">
        <div>
          <h3>Vessel Record · {vessel.asset.name}</h3>
          <div className="muted small mono">Serial: {vessel.asset.serial || "—"} · Running: {vessel.running_hours.toFixed(2)} h · Since service: {vessel.hours_since_service.toFixed(2)} h</div>
        </div>
        {vessel.vibration_trend.slope_per_run != null && (
          <span className="pill">Hull vib slope: {vessel.vibration_trend.slope_per_run > 0 ? "+" : ""}{vessel.vibration_trend.slope_per_run}/run</span>
        )}
      </div>

      <div className="two-col">
        <form className="mar-form" onSubmit={(e) => { e.preventDefault(); saveProfile.mutate(); }}>
          <div className="mar-fields">
            <label><span>Status</span>
              <select disabled={!canWrite} value={p.status} onChange={(e) => setP({ ...p, status: e.target.value as VesselProfile["status"] })}>
                <option value="active">Active</option><option value="maintenance">Maintenance</option>
                <option value="drydock">Drydock</option><option value="decommissioned">Decommissioned</option>
              </select>
            </label>
            <label><span>Hull / Vehicle Class</span><input disabled={!canWrite} value={p.hull_class} onChange={(e) => setP({ ...p, hull_class: e.target.value })} /></label>
            <label><span>IMO</span><input disabled={!canWrite} value={p.imo} onChange={(e) => setP({ ...p, imo: e.target.value })} /></label>
            <label><span>MMSI</span><input disabled={!canWrite} value={p.mmsi} onChange={(e) => setP({ ...p, mmsi: e.target.value })} /></label>
            <label><span>Callsign</span><input disabled={!canWrite} value={p.callsign} onChange={(e) => setP({ ...p, callsign: e.target.value })} /></label>
            <label><span>Max Depth (m)</span><input type="number" step="any" disabled={!canWrite} value={p.max_depth_m ?? ""} onChange={(e) => setP({ ...p, max_depth_m: e.target.value ? Number(e.target.value) : null })} /></label>
            <label><span>Baseline Hours</span><input type="number" step="any" disabled={!canWrite} value={p.baseline_hours} onChange={(e) => setP({ ...p, baseline_hours: Number(e.target.value) || 0 })} /></label>
            <label><span>Service Interval (h)</span><input type="number" step="any" disabled={!canWrite} value={p.service_interval_hours} onChange={(e) => setP({ ...p, service_interval_hours: Number(e.target.value) || 250 })} /></label>
          </div>
          <label className="mar-full"><span>Configuration Summary</span>
            <textarea rows={2} disabled={!canWrite} value={p.config_summary} onChange={(e) => setP({ ...p, config_summary: e.target.value })} placeholder="Thrusters, sonar payload, battery pack, firmware baseline…" />
          </label>
          {canWrite && <button className="btn primary small" disabled={saveProfile.isPending}>Save vessel profile</button>}
        </form>

        <div>
          {vibPts.length >= 2 ? (
            <Panel title={`Hull vibration trend (${vibPts[0].channel})`} x={[0, vibPts.length - 1]} xUnit="run #" unit="RMS" height={170}
              lines={[{ label: "RMS", t: vibPts.map((_, i) => i), v: vibPts.map((x) => x.rms) }]} />
          ) : (
            <div className="glass card muted small">Link at least 2 ready runs with vibration / IMU / sonar channels to track structural hull vibration slope across runs.</div>
          )}
        </div>
      </div>

      <h3 style={{ marginTop: 18 }}>Living Record Log</h3>
      {canWrite && (
        <form className="row wrap" style={{ marginBottom: 12 }} onSubmit={(e: FormEvent<HTMLFormElement>) => {
          e.preventDefault();
          const fd = new FormData(e.currentTarget);
          addLog.mutate({
            kind: String(fd.get("kind")),
            severity: String(fd.get("severity")),
            title: String(fd.get("title")),
            detail: String(fd.get("detail") || ""),
            reset_service_hours: fd.get("reset") === "on",
          });
          e.currentTarget.reset();
        }}>
          <select name="kind" defaultValue="fault">
            <option value="fault">Fault</option><option value="maintenance">Maintenance</option>
            <option value="inspection">Inspection</option><option value="modification">Modification</option>
          </select>
          <select name="severity" defaultValue="medium">
            <option value="low">Low</option><option value="medium">Medium</option>
            <option value="high">High</option><option value="critical">Critical</option>
          </select>
          <input name="title" placeholder="Entry title, e.g. Starboard thruster seal replaced" required maxLength={300} />
          <input name="detail" placeholder="Details / root cause / parts" maxLength={2000} />
          <label className="small row" style={{ gap: 4 }}><input type="checkbox" name="reset" /> Reset service counter</label>
          <button className="btn primary small" disabled={addLog.isPending}>Log entry</button>
        </form>
      )}
      <div className="table-wrap"><table>
        <thead><tr><th>Type</th><th>Severity</th><th>Title</th><th>Hours</th><th>Status</th><th>When</th><th /></tr></thead>
        <tbody>
          {(logs.data ?? []).map((lg) => (
            <tr key={lg.id}>
              <td><span className="pill">{label(lg.kind)}</span></td>
              <td><span className={`sev sev-${lg.severity}`}>{lg.severity}</span></td>
              <td>
                <div><b>{lg.title}</b></div>
                {lg.detail && <div className="muted small">{lg.detail}</div>}
                {lg.run_id && <a className="small mono" href={`#/runs/${lg.run_id}`}>linked run →</a>}
              </td>
              <td className="mono small">{lg.hours_at_event != null ? `${lg.hours_at_event.toFixed(1)} h` : "—"}</td>
              <td>
                {lg.resolved_at
                  ? <span className="outcome s-good-text">✓ Resolved</span>
                  : lg.kind === "fault" ? <span className="outcome s-critical-text">✕ Open</span> : <span className="muted small">Logged</span>}
              </td>
              <td className="mono small muted">{ago(lg.created_at)}</td>
              <td className="right">
                {canWrite && !lg.resolved_at && lg.kind === "fault" && (
                  <button className="btn ghost small" onClick={() => resolveLog.mutate(lg.id)}>Resolve</button>
                )}
              </td>
            </tr>
          ))}
          {logs.data?.length === 0 && <tr><td colSpan={7} className="muted">No log entries yet.</td></tr>}
        </tbody>
      </table></div>
    </section>
  );
}

// ==================== RunView Maritime Tab ====================

type NavDriftResp = {
  available: boolean; reason?: string; gps_source?: string; heading_source?: string; speed_source?: string;
  track_distance_m?: number; cep50_m?: number; cep95_m?: number; max_drift_m?: number; drift_pct?: number;
  series?: { t: number[]; drift_m: number[]; gps_east_m: number[]; gps_north_m: number[]; dr_east_m: number[]; dr_north_m: number[] };
};
type DiveSeg = { index: number; t_start_s: number; t_end_s: number; duration_s: number; max_depth_m: number;
  descent_rate_m_s: number; ascent_rate_m_s: number; bottom_duration_s: number; pitch_rms_deg: number | null; roll_rms_deg: number | null };
type DiveResp = {
  available: boolean; reason?: string; channel?: string; max_depth_m?: number; min_depth_m?: number;
  mean_depth_m?: number; dive_count?: number; dives?: DiveSeg[]; series?: { t: number[]; v: number[]; vz: number[] };
};
type AcousticResp = {
  available: boolean; reason?: string; primary_channel?: string; broadband_rms?: number; sample_rate_hz?: number | null;
  dominant_hz?: number | null; peaks_hz?: { hz: number; power: number }[];
  channels?: { channel: string; unit: string; rms: number; sample_rate_hz: number | null; f: number[]; p: number[]; peaks_hz: { hz: number; power: number }[] }[];
};
type EnduranceResp = {
  available: boolean; reason?: string; duration_s?: number; distance_km?: number; energy_wh?: number | null;
  wh_per_km?: number | null; wh_per_hr?: number | null; voltage_start_v?: number | null; voltage_end_v?: number | null;
  voltage_sag_v?: number | null; battery_remaining_pct?: number | null; remaining_range_km?: number | null;
  voltage_series?: { t: number[]; v: number[] } | null;
};
type CommsResp = {
  available: boolean; reason?: string; drop_channel?: string | null; rssi_channel?: string | null;
  mean_drop_rate_pct?: number | null; max_drop_rate_pct?: number | null; mean_rssi?: number | null; min_rssi?: number | null;
  drop_series?: { t: number[]; v: number[] } | null; rssi_series?: { t: number[]; v: number[] } | null;
};
type SonarResp = {
  available: boolean; reason?: string; channels?: { channel: number; name: string; frequency_khz: number }[];
  selected_channel?: number | null; ping_count?: number;
  pings?: { ping: number; t_s: number; lat: number | null; lon: number | null; heading_deg: number; depth_m: number; slant_range_m: number }[];
  matrix?: number[][]; v_min?: number; v_max?: number;
};
type WeatherResp = {
  available: boolean; conditions: Record<string, number | string>; correlation: Record<string, number>;
};
type RouteResp = {
  available: boolean; route: { name: string; waypoints: number[][] } | null; actual_track: number[][];
  xte: { mean_xte_m: number; rms_xte_m: number; max_xte_m: number; planned_distance_m: number; actual_distance_m: number; series: number[] } | null;
};
type SeaTrialResp = {
  id: string; verdict: string; certified_by: string | null; certified_at: string | null;
  metrics: { reasons?: string[] };
};

/** Marine recordings get the Maritime tab: NMEA 0183 / AIS, NMEA 2000, Sea-Bird CTD, XTF side-scan sonar. */
export const isMaritime = (run: Run) => ["nmea", "n2k", "cnv", "xtf"].includes(run.format);

export function MaritimeRunTab({ run, canWrite }: { run: Run; chans: Chan[]; canWrite: boolean }) {
  const qc = useQueryClient();
  const nav = useQuery({ queryKey: ["mar-nav", run.id], queryFn: () => api<NavDriftResp>(`/runs/${run.id}/maritime/nav-drift`) });
  const dives = useQuery({ queryKey: ["mar-dives", run.id], queryFn: () => api<DiveResp>(`/runs/${run.id}/maritime/dives`) });
  const acoustic = useQuery({ queryKey: ["mar-acous", run.id], queryFn: () => api<AcousticResp>(`/runs/${run.id}/maritime/acoustic`) });
  const endur = useQuery({ queryKey: ["mar-endur", run.id], queryFn: () => api<EnduranceResp>(`/runs/${run.id}/maritime/endurance`) });
  const comms = useQuery({ queryKey: ["mar-comms", run.id], queryFn: () => api<CommsResp>(`/runs/${run.id}/maritime/comms`) });
  const weather = useQuery({ queryKey: ["mar-weather", run.id], queryFn: () => api<WeatherResp>(`/runs/${run.id}/maritime/weather`) });
  const route = useQuery({ queryKey: ["mar-route", run.id], queryFn: () => api<RouteResp>(`/runs/${run.id}/maritime/planned-route`) });
  const trial = useQuery({ queryKey: ["mar-trial", run.id], queryFn: () => api<SeaTrialResp>(`/runs/${run.id}/sea-trial`), retry: false });

  const [sonarCh, setSonarCh] = useState<number | undefined>(undefined);
  const sonar = useQuery({
    queryKey: ["mar-sonar", run.id, sonarCh],
    enabled: run.format === "xtf",
    queryFn: () => api<SonarResp>(`/runs/${run.id}/maritime/sonar${sonarCh != null ? `?channel=${sonarCh}` : ""}`),
  });

  const [maxDrift, setMaxDrift] = useState("");
  const validate = useMutation({
    mutationFn: () => api<SeaTrialResp>(`/runs/${run.id}/sea-trial/validate`, {
      method: "POST",
      body: JSON.stringify({ max_nav_drift_m: maxDrift ? Number(maxDrift) : null }),
    }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["mar-trial", run.id] }); toast("Sea trial validated"); },
    onError: (e) => toast(e.message, "err"),
  });

  const saveWeather = useMutation({
    mutationFn: (body: Record<string, unknown>) => api(`/runs/${run.id}/maritime/weather`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["mar-weather", run.id] }); toast("Weather recorded"); },
    onError: (e) => toast(e.message, "err"),
  });

  const [wpText, setWpText] = useState("");
  const saveRoute = useMutation({
    mutationFn: (waypoints: number[][]) => api(`/runs/${run.id}/maritime/planned-route`, {
      method: "POST", body: JSON.stringify({ name: "Planned route", waypoints }),
    }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["mar-route", run.id] }); toast("Planned route saved"); },
    onError: (e) => toast(e.message, "err"),
  });

  const psdLines = useMemo(() => {
    const ch = acoustic.data?.channels?.[0];
    if (!ch || !ch.f.length) return [];
    const keep = ch.f.map((_, i) => i).filter((i) => ch.f[i] > 0 && ch.p[i] > 0);
    return [{ label: `${ch.channel} PSD`, t: keep.map((i) => ch.f[i]), v: keep.map((i) => ch.p[i]) }];
  }, [acoustic.data]);

  const tr = trial.data;
  const tv = tr ? (TRIAL_STATUS[tr.verdict] ?? TRIAL_STATUS.conditional) : null;

  return (
    <div className="mar-run">
      {/* Sea Trial Auto-Validation & Certification Report */}
      <section className="glass card">
        <div className="section-head">
          <div>
            <h3>Sea Trial Validation &amp; Certification</h3>
            {tr ? (
              <div className="row" style={{ gap: 10 }}>
                <span className="outcome"><span className={`stat-icon ${tv![2]}`}>{tv![0]}</span><b>{tv![1]}</b></span>
                <span className="muted small mono">Certified by {tr.certified_by ?? "—"} · {tr.certified_at ? ago(tr.certified_at) : ""}</span>
              </div>
            ) : (
              <span className="muted small">Auto-evaluate nav drift, hull depth limit, comms drop, range checks, and open faults.</span>
            )}
          </div>
          <div className="row">
            {canWrite && (
              <>
                <input type="number" step="any" min={0} value={maxDrift} onChange={(e) => setMaxDrift(e.target.value)}
                  placeholder="Max drift (m)" style={{ width: 130 }} aria-label="Max nav drift m" />
                <button className="btn primary small" onClick={() => validate.mutate()} disabled={validate.isPending}>
                  {tr ? "Re-validate trial" : "Validate sea trial"}
                </button>
              </>
            )}
            <button className="btn ghost small" onClick={() => openAuthed(`/runs/${run.id}/certification.html`)}>
              Certification report (PDF)
            </button>
          </div>
        </div>
        {tr?.metrics?.reasons && tr.metrics.reasons.length > 0 && (
          <div className="muted small" style={{ marginTop: 6 }}>Findings: {tr.metrics.reasons.join(" · ")}</div>
        )}
      </section>

      {/* Sonar Waterfall (XTF) */}
      {run.format === "xtf" && sonar.data?.available && (
        <SonarWaterfall data={sonar.data} onChannel={(c) => setSonarCh(c)} />
      )}

      {/* Nav Drift */}
      {nav.data?.available && nav.data.series ? (
        <>
          <div className="tiles mar-tiles">
            <div className="tile"><div className="tile-label">CEP50 drift</div><div className="tile-value">{fmt(nav.data.cep50_m, 2, "m")}</div><div className="tile-sub">{nav.data.gps_source} vs DR</div></div>
            <div className="tile"><div className="tile-label">CEP95 drift</div><div className="tile-value">{fmt(nav.data.cep95_m, 2, "m")}</div><div className="tile-sub">{nav.data.heading_source}</div></div>
            <div className="tile"><div className="tile-label">Max nav drift</div><div className="tile-value">{fmt(nav.data.max_drift_m, 2, "m")}</div><div className="tile-sub">{fmt(nav.data.drift_pct, 2, "%")} of track</div></div>
            <div className="tile"><div className="tile-label">Track distance</div><div className="tile-value">{fmt(nav.data.track_distance_m, 1, "m")}</div><div className="tile-sub">speed: {nav.data.speed_source}</div></div>
          </div>
          <Panel title="Navigation drift (GPS vs Dead-Reckoned INS)" unit="m"
            x={[nav.data.series.t[0] ?? 0, nav.data.series.t[nav.data.series.t.length - 1] ?? 1]}
            lines={[{ label: "Horizontal drift", t: nav.data.series.t, v: nav.data.series.drift_m }]} height={190} />
        </>
      ) : nav.data && (
        <div className="glass card muted small">Nav Drift Analyzer: {nav.data.reason}</div>
      )}

      {/* Dive / Cast Profile */}
      {dives.data?.available && dives.data.series ? (
        <PanelFrame title={`Dive / cast profile (${dives.data.channel}) · max ${fmt(dives.data.max_depth_m, 2, "m")} · ${dives.data.dive_count} segment(s)`}>
          <Panel title="Depth profile" unit="m"
            x={[dives.data.series.t[0] ?? 0, dives.data.series.t[dives.data.series.t.length - 1] ?? 1]}
            lines={[{ label: "Depth", t: dives.data.series.t, v: dives.data.series.v }]} height={180} />
          {dives.data.dives && dives.data.dives.length > 0 && (
            <div className="table-wrap"><table>
              <thead><tr><th>#</th><th>Window</th><th className="right">Duration</th><th className="right">Max depth</th><th className="right">Descent</th><th className="right">Ascent</th><th className="right">Bottom</th><th className="right">Pitch / Roll RMS</th></tr></thead>
              <tbody>{dives.data.dives.map((d) => (
                <tr key={d.index}>
                  <td className="mono small">{d.index}</td>
                  <td className="mono small">{d.t_start_s}–{d.t_end_s} s</td>
                  <td className="mono small right">{d.duration_s} s</td>
                  <td className="mono small right">{d.max_depth_m} m</td>
                  <td className="mono small right">{d.descent_rate_m_s} m/s</td>
                  <td className="mono small right">{d.ascent_rate_m_s} m/s</td>
                  <td className="mono small right">{d.bottom_duration_s} s</td>
                  <td className="mono small right">{d.pitch_rms_deg ?? "—"}° / {d.roll_rms_deg ?? "—"}°</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </PanelFrame>
      ) : dives.data && (
        <div className="glass card muted small">Dive Profile Analyzer: {dives.data.reason}</div>
      )}

      {/* Acoustic Signature & Hull Vibration */}
      <div className="panel-grid">
        {acoustic.data?.available ? (
          psdLines.length > 0 ? (
            <Panel title={`Acoustic / vibration PSD · dominant ${fmt(acoustic.data.dominant_hz, 2, "Hz")} · RMS ${fmt(acoustic.data.broadband_rms, 4)}`}
              lines={psdLines} x={[0, (acoustic.data.sample_rate_hz ?? 20) / 2]} xUnit="Hz" unit="power" yLog height={200} />
          ) : (
            <PanelFrame title="Acoustic signature &amp; hull vibration">
              <div style={{ padding: 12 }} className="small">
                Channel: <span className="mono">{acoustic.data.primary_channel}</span> · Broadband RMS: <b className="mono">{fmt(acoustic.data.broadband_rms, 4)}</b>
              </div>
            </PanelFrame>
          )
        ) : acoustic.data && (
          <div className="glass card muted small">Acoustic Signature: {acoustic.data.reason}</div>
        )}

        {/* Endurance & Comms */}
        <div style={{ display: "grid", gap: 10 }}>
          <PanelFrame title="Endurance &amp; battery">
            {endur.data?.available ? (
              <div className="mar-kv-grid mono small">
                <div><span className="muted">Energy</span><b>{fmt(endur.data.energy_wh, 3, "Wh")}</b></div>
                <div><span className="muted">Efficiency</span><b>{fmt(endur.data.wh_per_km, 2, "Wh/km")}</b></div>
                <div><span className="muted">Power draw</span><b>{fmt(endur.data.wh_per_hr, 2, "W")}</b></div>
                <div><span className="muted">Voltage sag</span><b>{fmt(endur.data.voltage_sag_v, 3, "V")}</b></div>
                <div><span className="muted">SOC remaining</span><b>{endur.data.battery_remaining_pct != null ? `${endur.data.battery_remaining_pct}%` : "—"}</b></div>
                <div><span className="muted">Est. range left</span><b>{fmt(endur.data.remaining_range_km, 2, "km")}</b></div>
              </div>
            ) : (
              <div style={{ padding: 12 }} className="muted small">{endur.data?.reason ?? "Loading…"}</div>
            )}
          </PanelFrame>

          <PanelFrame title="Comms link quality">
            {comms.data?.available ? (
              <div className="mar-kv-grid mono small">
                <div><span className="muted">Mean drop rate</span><b>{fmt(comms.data.mean_drop_rate_pct, 2, "%")}</b></div>
                <div><span className="muted">Max drop rate</span><b>{fmt(comms.data.max_drop_rate_pct, 2, "%")}</b></div>
                <div><span className="muted">Mean RSSI</span><b>{fmt(comms.data.mean_rssi, 1)}</b></div>
                <div><span className="muted">Min RSSI</span><b>{fmt(comms.data.min_rssi, 1)}</b></div>
              </div>
            ) : (
              <div style={{ padding: 12 }} className="muted small">{comms.data?.reason ?? "Loading…"}</div>
            )}
          </PanelFrame>
        </div>
      </div>

      {/* Weather Overlay & Sea State Correlation */}
      <PanelFrame title="Weather &amp; sea-state correlation">
        <div style={{ padding: 12, display: "grid", gap: 10 }}>
          {weather.data?.available ? (
            <div className="info-chips" style={{ margin: 0 }}>
              {Object.entries(weather.data.conditions).map(([k, v]) => (
                <span key={k} className="chip"><span className="muted">{label(k)}</span> <span className="mono">{String(v)}</span></span>
              ))}
              {Object.entries(weather.data.correlation).map(([k, v]) => (
                <span key={k} className="chip"><span className="muted">{label(k)}</span> <span className="mono">{v}</span></span>
              ))}
            </div>
          ) : (
            <span className="muted small">No metocean channels in file; attach recorded sea-state conditions below.</span>
          )}
          {canWrite && (
            <form className="row wrap" onSubmit={(e: FormEvent<HTMLFormElement>) => {
              e.preventDefault();
              const fd = new FormData(e.currentTarget);
              const numOrNull = (k: string) => (fd.get(k) ? Number(fd.get(k)) : null);
              saveWeather.mutate({
                sea_state: numOrNull("sea_state"),
                wave_height_m: numOrNull("wave_height_m"),
                wind_speed_kn: numOrNull("wind_speed_kn"),
                current_kn: numOrNull("current_kn"),
              });
            }}>
              <input name="sea_state" type="number" min={0} max={9} placeholder="Sea state (0–9)" style={{ width: 130 }} />
              <input name="wave_height_m" type="number" step="any" min={0} placeholder="Wave height (m)" style={{ width: 140 }} />
              <input name="wind_speed_kn" type="number" step="any" min={0} placeholder="Wind (kn)" style={{ width: 120 }} />
              <input name="current_kn" type="number" step="any" min={0} placeholder="Current (kn)" style={{ width: 120 }} />
              <button className="btn ghost small" disabled={saveWeather.isPending}>Attach weather</button>
            </form>
          )}
        </div>
      </PanelFrame>

      {/* Planned vs Actual Route Overlay */}
      <PanelFrame title="Planned vs actual mission route">
        <div style={{ padding: 12, display: "grid", gap: 10 }}>
          {route.data?.xte && (
            <div className="mar-kv-grid mono small">
              <div><span className="muted">Mean XTE</span><b>{route.data.xte.mean_xte_m} m</b></div>
              <div><span className="muted">RMS XTE</span><b>{route.data.xte.rms_xte_m} m</b></div>
              <div><span className="muted">Max XTE</span><b>{route.data.xte.max_xte_m} m</b></div>
              <div><span className="muted">Planned / Actual</span><b>{route.data.xte.planned_distance_m} / {route.data.xte.actual_distance_m} m</b></div>
            </div>
          )}
          {canWrite && (
            <form className="row wrap" onSubmit={(e) => {
              e.preventDefault();
              const wps = wpText.trim().split(/\n|;/).map((l) => l.split(",").map((x) => Number(x.trim())))
                .filter((p) => p.length === 2 && Number.isFinite(p[0]) && Number.isFinite(p[1]));
              if (wps.length < 2) { toast("Enter at least two 'lat, lon' waypoints", "err"); return; }
              saveRoute.mutate(wps);
            }}>
              <input value={wpText} onChange={(e) => setWpText(e.target.value)}
                placeholder="Waypoints: lat1, lon1; lat2, lon2; …" aria-label="Planned waypoints" />
              <button className="btn ghost small" disabled={saveRoute.isPending}>Set planned route</button>
            </form>
          )}
          {(route.data?.actual_track?.length || route.data?.route) && (
            <TrackMap runIds={[run.id]} height={320} plannedRoute={route.data?.route?.waypoints} />
          )}
        </div>
      </PanelFrame>
    </div>
  );
}

function SonarWaterfall({ data, onChannel }: { data: SonarResp; onChannel: (ch: number) => void }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [hover, setHover] = useState<{ ping: number; t_s: number; lat: number | null; lon: number | null; heading_deg: number; depth_m: number; slant_range_m: number; val: number } | null>(null);
  const matrix = data.matrix ?? [];
  const pings = data.pings ?? [];

  useEffect(() => {
    const cv = canvasRef.current;
    if (!cv || !matrix.length || !matrix[0]?.length) return;
    const rows = matrix.length, cols = matrix[0].length;
    cv.width = cols;
    cv.height = rows;
    const ctx2d = cv.getContext("2d");
    if (!ctx2d) return;
    const img = ctx2d.createImageData(cols, rows);
    const vmin = data.v_min ?? 0, span = Math.max(1e-6, (data.v_max ?? 1) - vmin);
    for (let r = 0; r < rows; r++) {
      const row = matrix[r];
      for (let c = 0; c < cols; c++) {
        const norm = Math.max(0, Math.min(1, ((row[c] ?? vmin) - vmin) / span));
        const off = (r * cols + c) * 4;
        // High-contrast gold/amber-on-navy sonar backscatter palette
        img.data[off] = Math.round(norm < 0.5 ? norm * 80 : 40 + (norm - 0.5) * 430);
        img.data[off + 1] = Math.round(norm < 0.35 ? norm * 90 : 30 + (norm - 0.35) * 320);
        img.data[off + 2] = Math.round(28 + (1 - Math.abs(norm - 0.45)) * 120);
        img.data[off + 3] = 255;
      }
    }
    ctx2d.putImageData(img, 0, 0);
  }, [matrix, data.v_min, data.v_max]);

  return (
    <PanelFrame title={`Sonar waterfall · ${data.ping_count ?? 0} pings`} actions={
      <div className="row" style={{ gap: 6 }}>
        {(data.channels ?? []).map((ch) => (
          <button key={ch.channel} className={`btn small ${ch.channel === data.selected_channel ? "primary" : "ghost"}`}
            onClick={() => onChannel(ch.channel)}>
            {ch.name} {ch.frequency_khz ? `(${ch.frequency_khz} kHz)` : ""}
          </button>
        ))}
      </div>
    }>
      <div className="sonar-wrap">
        <canvas ref={canvasRef} className="sonar-canvas"
          onMouseMove={(e) => {
            if (!matrix.length || !pings.length) return;
            const rect = e.currentTarget.getBoundingClientRect();
            const r = Math.min(matrix.length - 1, Math.max(0, Math.floor(((e.clientY - rect.top) / rect.height) * matrix.length)));
            const c = Math.min(matrix[0].length - 1, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * matrix[0].length)));
            const p = pings[r];
            if (p) setHover({ ...p, val: matrix[r][c] });
          }}
          onMouseLeave={() => setHover(null)} />
        <div className="sonar-meta mono small">
          {hover ? (
            <span>Ping #{hover.ping} · t={hover.t_s}s · Range {hover.slant_range_m} m · Heading {hover.heading_deg}° · Depth {hover.depth_m} m · Intensity {hover.val}</span>
          ) : (
            <span className="muted">Hover waterfall to inspect ping navigation &amp; backscatter intensity ({matrix.length} × {matrix[0]?.length ?? 0})</span>
          )}
        </div>
      </div>
    </PanelFrame>
  );
}
