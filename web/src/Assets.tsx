import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useRef, useState } from "react";
import uPlot from "uplot";

import { api } from "./auth";
import { Asset, label, Me, toast } from "./lib";

type TrendPt = { run_id: string; run_name: string; at: string; min: number; mean: number; max: number; unit: string };
const KINDS = ["vehicle", "motor", "sensor", "ground_station", "spacecraft", "vessel", "uuv", "usv", "auv", "other"];
const MARITIME_KINDS = new Set(["vessel", "uuv", "usv", "auv"]);

export function Assets({ me }: { me?: Me }) {
  const qc = useQueryClient();
  const assets = useQuery({ queryKey: ["assets"], queryFn: () => api<Asset[]>("/assets") });
  const initial = new URLSearchParams(window.location.hash.split("?")[1]).get("asset") ?? "";
  const [assetId, setAssetId] = useState(initial);
  const [channel, setChannel] = useState("");
  const [query, setQuery] = useState("");
  const canCreate = me?.roles.some((r) => ["org_admin", "program_lead", "test_engineer"].includes(r));

  const create = useMutation({
    mutationFn: (body: Record<string, string>) => api<Asset>("/assets", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: (a) => { qc.invalidateQueries({ queryKey: ["assets"] }); toast(`Asset ${a.name} created`); },
    onError: (e) => toast(e.message, "err"),
  });
  const trend = useQuery({
    queryKey: ["trend", query, assetId],
    enabled: !!query,
    queryFn: () => api<TrendPt[]>(`/fleet/trend?channel=${encodeURIComponent(query)}${assetId ? `&asset_id=${assetId}` : ""}`),
  });

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    create.mutate(Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>);
    e.currentTarget.reset();
  }

  return (
    <>
      <header className="page-head">
        <h2>Assets & fleet</h2>
        <span className="muted">Vehicles, motors, sensors: link runs to them and track every channel across their life.</span>
      </header>

      {canCreate && (
        <form className="glass card row" onSubmit={submit}>
          <input name="name" placeholder="Name, e.g. UAS-07" required maxLength={200} />
          <select name="kind" defaultValue="vehicle">{KINDS.map((k) => <option key={k} value={k}>{label(k)}</option>)}</select>
          <input name="serial" placeholder="Serial number" maxLength={100} />
          <button className="btn primary" disabled={create.isPending}>Add asset</button>
        </form>
      )}

      <section className="glass card">
        <h3>Fleet trend</h3>
        <form className="row" onSubmit={(e) => { e.preventDefault(); setQuery(channel.trim()); }}>
          <input value={channel} onChange={(e) => setChannel(e.target.value)} placeholder="Exact channel name, e.g. MotorStatus.NozzleTemp" required />
          <select value={assetId} onChange={(e) => setAssetId(e.target.value)}>
            <option value="">All assets</option>
            {assets.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
          <button className="btn primary">Show trend</button>
        </form>
        {query && trend.data?.length === 0 && <p className="muted">No ready runs have a channel named “{query}”{assetId ? " for this asset" : ""}.</p>}
        {trend.data && trend.data.length > 0 && <TrendChart pts={trend.data} title={query} />}
      </section>

      <section className="glass card">
        <h3>{assets.data?.length ?? 0} assets</h3>
        <table>
          <thead><tr><th>Name</th><th>Kind</th><th>Serial</th><th className="right">Runs</th></tr></thead>
          <tbody>
            {assets.data?.map((a) => (
              <tr key={a.id} className={a.id === assetId ? "selected" : "clickable"} onClick={() => setAssetId(a.id)}>
                <td>{a.name}{MARITIME_KINDS.has(a.kind) && <> <a className="small muted" href={`#/maritime?asset=${a.id}`} onClick={(e) => e.stopPropagation()}>Vessel record →</a></>}</td>
                <td><span className="pill">{label(a.kind)}</span></td>
                <td className="mono small">{a.serial || "—"}</td>
                <td className="mono small right">{a.runs}</td>
              </tr>
            ))}
            {assets.data?.length === 0 && <tr><td colSpan={4} className="muted">No assets yet. Add one, then link runs to it from the run page.</td></tr>}
          </tbody>
        </table>
      </section>
    </>
  );
}

function TrendChart({ pts, title }: { pts: TrendPt[]; title: string }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const axis = { stroke: "#6e6e73", grid: { stroke: "rgba(255,255,255,0.05)" }, ticks: { stroke: "rgba(255,255,255,0.08)" }, font: "11px Geist Mono Variable" };
    const u = new uPlot({
      width: el.current!.clientWidth, height: 240,
      scales: { x: { time: true } },
      axes: [axis, { ...axis, size: 60 }],
      series: [
        { value: (_u, v) => (v == null ? "—" : new Date(v * 1000).toLocaleString()) },
        { label: "min", stroke: "#6e6e73", width: 1, points: { show: true, size: 4 } },
        { label: "mean", stroke: "#f2f3f5", width: 2, points: { show: true, size: 6 } },
        { label: "max", stroke: "#6e6e73", width: 1, points: { show: true, size: 4 } },
      ],
      bands: [{ series: [3, 1], fill: "rgba(255,255,255,0.08)" }],
    }, [pts.map((p) => new Date(p.at).getTime() / 1000), pts.map((p) => p.min), pts.map((p) => p.mean), pts.map((p) => p.max)], el.current!);
    return () => u.destroy();
  }, [pts]);
  return (
    <div className="chart">
      <div className="chart-title"><span className="mono">{title}</span>{pts[0]?.unit && <span className="muted small"> [{pts[0].unit}]</span>}
        <span className="muted small"> · {pts.length} runs, per-run min / mean / max</span></div>
      <div ref={el} />
    </div>
  );
}
