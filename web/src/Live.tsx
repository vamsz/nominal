import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { api, oidc } from "./auth";
import { Chan, go, Run, toast } from "./lib";
import { TrackMap } from "./Map";
import { ProcedurePanel, stepBands, useExecutions } from "./Procedures";
import { Line, Panel, resolvePanels } from "./Views";

type Source = { kind: string; port?: number; bbox?: number[]; source_run?: string; speed?: number; stop_reason?: string };
export type Feed = Run & { source: Source; program: string; channels: number | null; alerts: number; age_s: number | null; stale: boolean; t_start: number | null; received_age_s: number | null };
type LiveResp = { agent_online: boolean; mavlink_ports: number[]; nmea_ports: number[]; feeds: Feed[] };
type Msg = { status?: string; ping?: number; ch?: Record<string, { n: string; u: string; t: number[]; v: number[] }>; alerts?: Alert[]; events?: Ev[] };
type Alert = { test_point: string; title: string; channel: string; observed: number; detail: string; t_ns: number; text: string };
type Ev = { t: number; level: string; text: string };
type Program = { id: string; name: string; my_role: string | null };

const KIND_LABEL: Record<string, string> = { push: "HTTP push", mavlink_udp: "MAVLink UDP", nmea_udp: "NMEA 0183 UDP", sbs_tcp: "ADS-B receiver", signalk_tcp: "Signal K", opensky: "ADS-B · OpenSky", ais_digitraffic: "AIS · Digitraffic", replay: "Replay" };
const HEADLINE = ["DBT.depth_m", "RMC.sog_kn", "vehicle_local_position.z", "VFR_HUD.alt", "GLOBAL_POSITION_INT.relative_alt", "vehicle_attitude.roll_deg", "battery_status.voltage_v"];

/** One WebSocket per live run. Token goes as the first message (never in the URL). Reconnects while the feed is live. */
function useLiveStream(runId: string | undefined, onMsg: (m: Msg) => void) {
  const cb = useRef(onMsg);
  cb.current = onMsg;
  const [state, setState] = useState<"connecting" | "open" | "closed">("connecting");
  useEffect(() => {
    if (!runId) return;
    let ws: WebSocket | null = null, stop = false, timer = 0;
    const connect = async () => {
      const user = await oidc.getUser();
      ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/live/${runId}/ws`);
      ws.onopen = () => { ws!.send(user?.access_token ?? ""); setState("open"); };
      ws.onmessage = (e) => { const m: Msg = JSON.parse(e.data); if (!m.ping) cb.current(m); if (m.status && m.status !== "live") stop = true; };
      ws.onclose = () => { setState("closed"); if (!stop) timer = window.setTimeout(connect, 2000); };
    };
    connect();
    return () => { stop = true; clearTimeout(timer); ws?.close(); };
  }, [runId]);
  return state;
}

// ---------- dashboard: every feed from every connected system ----------

export function LiveOps() {
  const live = useQuery({ queryKey: ["live"], queryFn: () => api<LiveResp>("/live"), refetchInterval: 2000 });
  const feeds = live.data?.feeds ?? [];
  const active = feeds.filter((f) => f.status === "live");
  const ended = feeds.filter((f) => f.status !== "live");
  return (
    <>
      <header className="page-head">
        <h2>Live operations</h2>
        <span className="muted small">{active.length} live feed{active.length === 1 ? "" : "s"} · every connected system on one screen</span>
        <div className="head-actions">
          <span className={`pill ${live.data?.agent_online ? "status-live" : "status-failed"}`}>{live.data?.agent_online ? "live agent online" : "live agent offline"}</span>
        </div>
      </header>
      <StartFeed resp={live.data} />
      {active.length > 0 && <TrackMap runIds={active.map((f) => f.id)} live windowS={900} height={420} />}
      {active.length > 0 ? (
        <div className="feed-grid">{active.map((f) => <FeedCard key={f.id} f={f} />)}</div>
      ) : (
        <div className="glass card empty"><p className="muted">No live feeds. Start one above: point a vehicle, ground station, test stand or Telegraf at REDline and watch it here.</p></div>
      )}
      {ended.length > 0 && (
        <section className="glass card">
          <h3>Recorded in the last 24 h</h3>
          <div className="table-wrap"><table>
            <thead><tr><th>Session</th><th>Program</th><th>Source</th><th>Samples</th><th>Redlines</th><th>Status</th></tr></thead>
            <tbody>{ended.map((f) => (
              <tr key={f.id} className={f.status === "ready" ? "clickable" : ""} onClick={() => f.status === "ready" && go(`/runs/${f.id}`)}>
                <td>{f.name}</td><td className="muted">{f.program}</td><td className="small">{KIND_LABEL[f.source.kind]}</td>
                <td className="mono small">{f.sample_count.toLocaleString()}</td><td className={f.alerts ? "fail-text" : "muted"}>{f.alerts}</td>
                <td><span className={`pill status-${f.status}`}>{f.status}</span>{f.error && <div className="error small">{f.error}</div>}</td>
              </tr>))}</tbody>
          </table></div>
        </section>
      )}
    </>
  );
}

function FeedCard({ f }: { f: Feed }) {
  const [head, setHead] = useState<{ name: string; unit: string; t: number[]; v: number[] } | null>(null);
  const [alerts, setAlerts] = useState(f.alerts);
  useLiveStream(f.id, (m) => {
    if (m.alerts?.length) setAlerts((a) => a + m.alerts!.length);
    if (!m.ch) return;
    setHead((prev) => {
      const entries = Object.values(m.ch!);
      const better = entries.find((c) => HEADLINE.includes(c.n));  // upgrade to a headline channel when it appears
      const keep = prev && (HEADLINE.includes(prev.name) || !better);
      const pick = keep ? entries.find((c) => c.n === prev.name) : better ?? entries[0];
      const h = pick && prev && pick.n === prev.name ? prev : null;
      if (!pick) return prev;
      const t = [...(h?.t ?? []), ...pick.t], v = [...(h?.v ?? []), ...pick.v];
      const cut = t.findIndex((x) => x >= t[t.length - 1] - 60);
      return { name: pick.n, unit: pick.u, t: t.slice(cut), v: v.slice(cut) };
    });
  });
  const last = head?.v[head.v.length - 1];
  return (
    <a className={`glass card feed ${alerts ? "alerting" : ""}`} href={`#/live/${f.id}`}>
      <div className="feed-top">
        <span className={`dot ${f.stale ? "stale" : "on"}`} />
        <span className="feed-name">{f.name}</span>
        <span className="chip small">{KIND_LABEL[f.source.kind]}</span>
      </div>
      <div className="muted small">{f.program} · {f.channels} channels · {f.sample_count.toLocaleString()} samples{f.stale && f.age_s != null ? ` · quiet ${Math.round(f.age_s)} s` : ""}</div>
      {head ? (
        <div className="feed-value">
          <div><div className="muted small mono clamp">{head.name}</div><div className="big mono">{last?.toPrecision(5)} <span className="muted small">{head.unit}</span></div></div>
          <Spark t={head.t} v={head.v} />
        </div>
      ) : <div className="feed-value muted small">{f.stale ? "Waiting for data…" : "Connecting…"}</div>}
      {alerts > 0 && <div className="fail-text small">● {alerts} redline alert{alerts > 1 ? "s" : ""}</div>}
    </a>
  );
}

function Spark({ t, v }: { t: number[]; v: number[] }) {
  if (t.length < 2) return null;
  const t0 = t[0], t1 = t[t.length - 1] || t0 + 1, lo = Math.min(...v), hi = Math.max(...v);
  const pts = t.map((x, i) => `${((x - t0) / (t1 - t0 || 1)) * 160},${44 - ((v[i] - lo) / (hi - lo || 1)) * 40}`).join(" ");
  return <svg className="spark" viewBox="0 0 160 48" preserveAspectRatio="none"><polyline points={pts} fill="none" stroke="#0a84ff" strokeWidth="1.5" /></svg>;
}

function StartFeed({ resp }: { resp?: LiveResp }) {
  const qc = useQueryClient();
  const programs = useQuery({ queryKey: ["programs"], queryFn: () => api<Program[]>("/programs") });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api<{ roles: string[] }>("/me") });
  const writable = (programs.data ?? []).filter((p) => me.data?.roles.includes("org_admin") || ["program_lead", "test_engineer"].includes(p.my_role ?? ""));
  const [pid, setPid] = useState("");
  const [kind, setKind] = useState("mavlink_udp");
  const [name, setName] = useState("");
  const [port, setPort] = useState(14550);
  const [bbox, setBbox] = useState("12.80, 77.40, 13.40, 78.00"); // Bengaluru: HAL Airport + Kempegowda (BLR)
  const [seaBox, setSeaBox] = useState("59.40, 22.50, 60.60, 27.50"); // Gulf of Finland: Helsinki ↔ Tallinn lanes
  const [nmeaPort, setNmeaPort] = useState(10110);
  const [rx, setRx] = useState("piaware.local:30003");
  const [sk, setSk] = useState("openplotter.local:8375");
  const [src, setSrc] = useState("");
  const [speed, setSpeed] = useState(1);
  const [created, setCreated] = useState<Feed | null>(null);
  const program = pid || writable[0]?.id || "";
  const runs = useQuery({ queryKey: ["runs", program], enabled: !!program && kind === "replay", queryFn: () => api<Run[]>(`/programs/${program}/runs`) });
  const start = useMutation({
    mutationFn: () => api<Feed>(`/programs/${program}/live`, { method: "POST", body: JSON.stringify({
      kind, name, ...(kind === "mavlink_udp" ? { port } : {}), ...(kind === "nmea_udp" ? { port: nmeaPort } : {}),
      ...(kind === "sbs_tcp" ? { host: rx.split(":")[0].trim(), port: Number(rx.split(":")[1] || 30003) } : {}),
      ...(kind === "signalk_tcp" ? { host: sk.split(":")[0].trim(), port: Number(sk.split(":")[1] || 8375) } : {}),
      ...(kind === "opensky" ? { bbox: bbox.split(",").map(Number) } : {}), ...(kind === "ais_digitraffic" ? { bbox: seaBox.split(",").map(Number) } : {}),
      ...(kind === "replay" ? { source_run_id: src, speed } : {}) }) }),
    onSuccess: (f) => { qc.invalidateQueries({ queryKey: ["live"] }); setCreated(f); if (f.source.kind !== "push") go(`/live/${f.id}`); },
    onError: (e) => toast(e.message, "err"),
  });
  if (!writable.length) return null;
  const submit = (e: FormEvent) => { e.preventDefault(); start.mutate(); };
  return (
    <section className="glass card">
      <h3>Start a live feed</h3>
      <form className="row wrap" onSubmit={submit}>
        <select value={program} onChange={(e) => setPid(e.target.value)} aria-label="Program">{writable.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
        <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Source">
          <option value="mavlink_udp">MAVLink UDP: vehicle, QGC, MAVProxy, SITL</option>
          <option value="push">HTTP push: Telegraf, LabVIEW, Node-RED, scripts</option>
          <option value="nmea_udp">NMEA 0183 UDP: vessel instruments, OpenCPN, Signal K, AIS receiver</option>
          <option value="signalk_tcp">Signal K server: OpenPlotter, Cerbo GX, signalk-server (TCP 8375)</option>
          <option value="sbs_tcp">ADS-B receiver: dump1090, readsb, PiAware (SBS port)</option>
          <option value="opensky">ADS-B air picture (OpenSky)</option>
          <option value="ais_digitraffic">AIS ship traffic (Digitraffic, Baltic)</option>
          <option value="replay">Replay a recorded run in real time</option>
        </select>
        {kind === "mavlink_udp" && <input type="number" min={resp?.mavlink_ports[0]} max={resp?.mavlink_ports[1]} value={port} onChange={(e) => setPort(Number(e.target.value))} aria-label="UDP port" style={{ width: 110 }} />}
        {kind === "nmea_udp" && <input type="number" min={resp?.nmea_ports[0]} max={resp?.nmea_ports[1]} value={nmeaPort} onChange={(e) => setNmeaPort(Number(e.target.value))} aria-label="NMEA UDP port" style={{ width: 110 }} />}
        {kind === "ais_digitraffic" && <input value={seaBox} onChange={(e) => setSeaBox(e.target.value)} placeholder="lat_min, lon_min, lat_max, lon_max" style={{ width: 260 }} aria-label="Sea area" />}
        {kind === "signalk_tcp" && <input value={sk} onChange={(e) => setSk(e.target.value)} placeholder="boat-server:8375" style={{ width: 220 }} aria-label="Signal K server" />}
        {kind === "sbs_tcp" && <input value={rx} onChange={(e) => setRx(e.target.value)} placeholder="receiver-host:30003" style={{ width: 220 }} aria-label="ADS-B receiver" />}
        {kind === "opensky" && <input value={bbox} onChange={(e) => setBbox(e.target.value)} placeholder="lat_min, lon_min, lat_max, lon_max" style={{ width: 260 }} aria-label="Bounding box" />}
        {kind === "replay" && <>
          <select value={src} onChange={(e) => setSrc(e.target.value)} aria-label="Run to replay"><option value="">Run to replay…</option>
            {runs.data?.filter((r) => r.status === "ready").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
          <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} aria-label="Speed">{[1, 2, 5, 10].map((s) => <option key={s} value={s}>{s}×</option>)}</select>
        </>}
        <input placeholder="Name (optional), e.g. Sortie 14 hover" value={name} onChange={(e) => setName(e.target.value)} />
        <button className="btn" disabled={start.isPending || (kind === "replay" && !src)}>Start feed</button>
      </form>
      {kind === "mavlink_udp" && <p className="muted small">Then forward telemetry to <span className="mono">udp://&lt;this-server&gt;:{port}</span>. QGC: Application Settings → MAVLink → forwarding · MAVProxy: <span className="mono">--out=udp:&lt;server&gt;:{port}</span> · PX4 SITL: <span className="mono">mavlink start -o {port} -t &lt;server&gt;</span></p>}
      {kind === "nmea_udp" && <p className="muted small">Then send NMEA 0183 / AIS sentences to <span className="mono">udp://&lt;this-server&gt;:{nmeaPort}</span>. OpenCPN: Options → Connections → add network output (UDP) · Signal K: NMEA 0183 TCP/UDP server → forward · AIS receivers (rtl-ais, dAISy): UDP output.</p>}
      {created?.source.kind === "push" && <PushHelp feed={created} />}
    </section>
  );
}

export function PushHelp({ feed }: { feed: Feed }) {
  const url = `${location.origin}/api/live/${feed.id}/write`;
  return (
    <div className="push-help">
      <p className="small">Feed <b>{feed.name}</b> is live. Send data with a program API key (Program → Connections → API keys). <a href={`#/live/${feed.id}`}>Open live view →</a></p>
      <div className="small muted">curl (InfluxDB line protocol)</div>
      <pre className="mono small">{`curl -X POST ${url} -H "Authorization: Bearer rlk_…" \\
  --data-binary 'thrust_stand,stand=B thrust_n=1203.5,pc_bar=41.2'`}</pre>
      <div className="small muted">Telegraf: any of its inputs (Modbus, OPC UA, MQTT, SNMP, serial…) → REDline</div>
      <pre className="mono small">{`[agent]
  omit_hostname = true
[[outputs.http]]
  url = "${url}"
  data_format = "influx"
  [outputs.http.headers]
    Authorization = "Bearer rlk_…"`}</pre>
      <div className="small muted">Python SDK</div>
      <pre className="mono small">{`with client.live_stream("${feed.id}") as s:
    s.enqueue("engine.rpm", time.time_ns(), 7200.0)`}</pre>
    </div>
  );
}

// ---------- one feed, live ----------

type Buf = { name: string; unit: string; t: number[]; v: number[]; last: number };
const WINDOWS = [30, 120, 600];

export function LiveView({ id }: { id: string }) {
  const qc = useQueryClient();
  const run = useQuery({ queryKey: ["run", id], queryFn: () => api<Run & { channels: Chan[]; events: Ev[]; program_id: string }>(`/runs/${id}`), refetchInterval: 15000 });
  const r0 = run.data;
  const feeds = useQuery({ queryKey: ["live"], queryFn: () => api<LiveResp>("/live"), refetchInterval: 5000 });
  const feed = feeds.data?.feeds.find((f) => f.id === id);
  const bufs = useRef<Record<string, Buf>>({});
  const [tick, setTick] = useState(0);
  const [win, setWin] = useState(30);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [events, setEvents] = useState<Ev[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [status, setStatus] = useState<string>("live");

  const conn = useLiveStream(id, (m) => {
    if (m.status) setStatus(m.status);
    for (const [cid, c] of Object.entries(m.ch ?? {})) {
      const b = (bufs.current[cid] ??= { name: c.n, unit: c.u, t: [], v: [], last: NaN });
      b.t.push(...c.t); b.v.push(...c.v); b.last = c.v[c.v.length - 1];
      if (b.t.length > 20000) { b.t.splice(0, b.t.length - 20000); b.v.splice(0, b.v.length - 20000); }
    }
    if (m.alerts?.length) setAlerts((a) => [...m.alerts!, ...a].slice(0, 50));
    if (m.events?.length) setEvents((e) => [...m.events!.slice().reverse(), ...e].slice(0, 200));
  });
  useEffect(() => { const i = window.setInterval(() => setTick((x) => x + 1), 250); return () => clearInterval(i); }, []); // 4 Hz redraw
  useEffect(() => { if (status !== "live") { qc.invalidateQueries({ queryKey: ["run", id] }); } }, [status]); // eslint-disable-line react-hooks/exhaustive-deps

  const stop = useMutation({
    mutationFn: () => api(`/live/${id}/stop`, { method: "POST" }),
    onSuccess: () => { toast("Feed stopped and saved as a run: checks and formulas are running"); qc.invalidateQueries({ queryKey: ["live"] }); go(`/runs/${id}`); },
    onError: (e) => toast(e.message, "err"),
  });

  // channel catalog = what the API knows (history) + what has streamed since
  const all = useMemo(() => {
    const m = new Map<string, Chan>();
    for (const c of run.data?.channels ?? []) m.set(c.id, c);
    for (const [cid, b] of Object.entries(bufs.current)) if (!m.has(cid)) m.set(cid, { id: cid, name: b.name, unit: b.unit, sample_count: b.t.length, v_min: Math.min(...b.v), v_max: Math.max(...b.v), v_mean: null });
    return [...m.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [run.data, Math.floor(tick / 8)]); // eslint-disable-line react-hooks/exhaustive-deps
  // live: stats aren't final yet, so treat every streamed channel as a signal; show the Flight plots unless asked
  const allPanels = useMemo(() => resolvePanels(all.map((c) => ({ ...c, v_min: 0, v_max: 1, sample_count: 10 }))), [all]);
  const [allPlots, setAllPlots] = useState(false);
  const flight = allPanels.filter((p) => p.group === "Motion");
  const panels = allPlots || !flight.length ? allPanels : flight;

  // history: what the feed already recorded, so opening a feed (or a quiet one) shows real data, not empty axes
  const tStart = feed?.t_start ?? null;
  const endEpoch = tStart != null && r0?.duration_s != null ? tStart + r0.duration_s : null;
  const histIds = useMemo(() => [...new Set([...allPanels.flatMap((p) => p.series.map((x) => x.chan.id)), ...picked])].slice(0, 20), [allPanels, picked]);
  const hist = useQuery({
    queryKey: ["live-history", id, histIds.join(","), win, Math.floor((r0?.duration_s ?? 0) / win)],
    enabled: histIds.length > 0 && endEpoch != null,
    queryFn: () => api<{ channels: Record<string, { t: number[]; min: number[]; max: number[] }> }>(
      `/runs/${id}/data?channels=${histIds.join(",")}&t0=${Math.max(0, (r0!.duration_s ?? 0) - Math.max(win * 2, 600))}&max_points=1500`),
  });
  useEffect(() => { // merge history under the streamed buffer (streamed samples are newer and win)
    if (!hist.data || tStart == null) return;
    for (const [cid, d] of Object.entries(hist.data.channels)) {
      const c = all.find((x) => x.id === cid);
      const b = (bufs.current[cid] ??= { name: c?.name ?? cid, unit: c?.unit ?? "", t: [], v: [], last: NaN });
      const first = b.t.length ? b.t[0] : Infinity;
      const ht: number[] = [], hv: number[] = [];
      d.t.forEach((t, i) => { const e = tStart + t; if (e < first) { ht.push(e); hv.push(d.min[i]); if (d.max[i] !== d.min[i]) { ht.push(e + 1e-6); hv.push(d.max[i]); } } });
      b.t = [...ht, ...b.t]; b.v = [...hv, ...b.v];
      if (Number.isNaN(b.last) && hv.length) b.last = hv[hv.length - 1];
    }
    setTick((x) => x + 1);
  }, [hist.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const latest = Math.max(0, ...Object.values(bufs.current).map((b) => b.t[b.t.length - 1] ?? 0), endEpoch ?? 0);
  const now = latest || Date.now() / 1000; // anchored to the newest real sample, never scrolling over empty time
  // quiet = we stopped RECEIVING (server clock), not "sample stamps are old" (AIS reports carry the ship's own time)
  const quietFor = feed?.received_age_s ?? (latest ? Date.now() / 1000 - latest : null);
  const x: [number, number] = [now - win, now];
  const execs = useExecutions(id, true);
  const bands = stepBands(execs.data, true, now);
  // sparse channels (an AIS ship reporting every few minutes) widen their own window to show the last report,
  // instead of an empty plot
  const fromFor = (cid: string) => {
    const b = bufs.current[cid];
    const lastT = b?.t[b.t.length - 1];
    return lastT != null && lastT < now - win ? lastT - win * 0.25 : now - win;
  };
  const line = (cid: string, label: string, step = false, from0?: number): Line => {
    const b = bufs.current[cid];
    if (!b) return { label, t: [], v: [], step };
    const from = b.t.findIndex((t) => t >= (from0 ?? now - win));
    return { label, step, t: from < 0 ? [] : b.t.slice(from), v: from < 0 ? [] : b.v.slice(from) };
  };
  const shown = all.filter((c) => c.name.toLowerCase().includes(filter.toLowerCase()));
  const r = run.data;
  // recorded WATCH events (run-relative t) + ones streamed since this page opened (epoch t), newest first
  const watchItems = [...events.filter((e) => e.level === "WATCH"),
    ...(r?.events ?? []).filter((e) => e.level === "WATCH").map((e) => ({ ...e, t: (feed?.t_start ?? 0) + e.t })).reverse()]
    .filter((e, i, all) => all.findIndex((x) => x.text === e.text && Math.abs(x.t - e.t) < 1) === i);
  const isLive = status === "live" && r?.status === "live";

  return (
    <>
      <div className="crumbs muted small"><a href="#/live">Live</a> / <span>{r?.name}</span></div>
      <header className="page-head">
        <h2>{isLive && <span className="dot on big-dot" />} {r?.name}</h2>
        <span className="muted small">{feed?.program} · {feed && KIND_LABEL[feed.source.kind]}{feed?.source.port ? ` :${feed.source.port}` : ""} · {all.length} channels · {conn === "open" ? "streaming" : conn}</span>
        <div className="head-actions">
          <div className="seg">{WINDOWS.map((w) => <button key={w} className={win === w ? "on" : ""} onClick={() => setWin(w)}>{w < 60 ? `${w} s` : `${w / 60} min`}</button>)}</div>
          <button className="btn ghost" onClick={() => window.dispatchEvent(new CustomEvent("redline:ask", { detail: "What changed in the last minute on this feed, and is anything abnormal?" }))}>✦ Ask AI what changed</button>
          {isLive ? <button className="btn" onClick={() => stop.mutate()} disabled={stop.isPending}>Stop &amp; save run</button>
            : <a className="btn" href={`#/runs/${id}`}>Open recorded run</a>}
        </div>
      </header>
      {isLive && (quietFor == null || quietFor > (feed?.source.kind === "ais_digitraffic" ? 120 : feed?.source.kind === "opensky" ? 60 : 30)) && (
        <div className="glass card quiet-box" role="status">
          {quietFor == null
            ? <><b>No data received yet.</b> <span className="muted">Send data to this feed (see the Live page for how); plots appear as samples arrive.</span></>
            : <><b>Feed quiet for {quietFor < 3600 ? `${Math.round(quietFor / 60)} min` : `${(quietFor / 3600).toFixed(1)} h`}.</b>{" "}
              <span className="muted">Last data received {new Date(Date.now() - quietFor * 1000).toLocaleString()}. The plots show the last data received; quiet feeds close automatically after 30 min.</span></>}
        </div>
      )}
      {watchItems.length > 0 && (
        <div className="glass card watch-box">
          <div className="small muted">AI watch · what changed (last 15 s vs the minute before)</div>
          {watchItems.slice(0, 4).map((e, i) => <div key={i} className="small"><span className="mono muted">{new Date(e.t * 1000).toLocaleTimeString()}</span> {e.text}</div>)}
        </div>
      )}
      {r && <ProcedurePanel runId={id} programId={r.program_id} live={isLive} canWrite />}
      {alerts.length > 0 && (
        <div className="glass card alert-box">
          {alerts.slice(0, 5).map((a, i) => <div key={i} className="fail-text small"><b>{a.test_point}</b> {a.title}: <span className="mono">{a.channel}</span> {a.detail} <span className="muted">· {new Date(a.t_ns / 1e6).toLocaleTimeString()}</span></div>)}
        </div>
      )}
      <div className="run-layout">
        <aside className="glass card chan-list">
          <input placeholder={`Search ${all.length} channels`} value={filter} onChange={(e) => setFilter(e.target.value)} />
          <div className="chan-scroll">
            {shown.map((c) => {
              const b = bufs.current[c.id];
              return (
                <label key={c.id} className={picked.includes(c.id) ? "chan on" : "chan"}>
                  <input type="checkbox" checked={picked.includes(c.id)} onChange={() => setPicked((p) => (p.includes(c.id) ? p.filter((x) => x !== c.id) : [...p, c.id].slice(-8)))} />
                  <span className="mono small">{c.name}</span>
                  <span className="mono small live-val">{b && Number.isFinite(b.last) ? b.last.toPrecision(4) : ""}</span>
                </label>
              );
            })}
          </div>
        </aside>
        <div className="charts">
          {all.some((c) => /\.(lat|latitude|latitude_deg)$/.test(c.name)) && <TrackMap runIds={[id]} live windowS={Math.max(win, 600)} />}
          {!picked.length && !panels.length && <p className="glass card muted">{conn === "open" ? all.length ? "Tick channels on the left to plot them; their recent history loads straight away." : "Waiting for the first samples…" : "Connecting to the live stream…"}</p>}
          {picked.map((cid) => {
            const c = all.find((x) => x.id === cid);
            const f0 = fromFor(cid);
            return c ? <Panel key={cid} live title={c.name} unit={c.unit} lines={[line(cid, c.name, false, f0)]} x={[Math.min(f0, now - win), now]} bands={bands} height={180}
              caption={f0 < now - win ? `sparse channel: last report ${Math.round(now - (bufs.current[cid]?.t.slice(-1)[0] ?? now))} s ago` : undefined} /> : null;
          })}
          {flight.length > 0 && flight.length < allPanels.length && (
            <button className="plot-group-head" onClick={() => setAllPlots((v) => !v)}>
              <span className="chev">{allPlots ? "\u25BE" : "\u25B8"}</span>
              <b>{allPlots ? "All plots" : "Motion plots"}</b>
              <span className="muted small">{allPlots ? `${allPanels.length} plots · show Flight only` : `${allPanels.length - flight.length} more: attitude, sensors, power`}</span>
            </button>
          )}
          {panels.map((p) => <Panel key={p.title} live title={p.title} unit={p.unit} lines={p.series.map((s) => line(s.chan.id, s.label, s.step))} x={x} bands={bands} height={200} />)}
        </div>
      </div>
      {(events.length > 0 || (r?.events?.length ?? 0) > 0) && (
        <section className="glass card">
          <h3>Events</h3>
          <div className="events">
            {events.map((e, i) => <div key={i} className={`event lvl-${e.level.toLowerCase()}`}><span className="mono muted small">{new Date(e.t * 1000).toLocaleTimeString()}</span> <span className="pill small">{e.level}</span> {e.text}</div>)}
          </div>
        </section>
      )}
    </>
  );
}
