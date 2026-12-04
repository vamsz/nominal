import { useQueries } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api } from "./auth";

export type Track = { id: string; name: string; kind: "vehicle" | "aircraft" | "vessel" | "satellite" | "feed"; source: string; t: number[]; lat: number[]; lon: number[]; alt: number[] };
type Footprint = { t: number; platform: [number, number, number]; center: [number, number, number]; corners: [number, number][] };
type TracksResp = { t_start: number | null; status: string; tracks: Track[]; footprints?: Footprint[] };
type Cesium = typeof import("@cesium/engine");

const COLOR = { vehicle: "#257de0", aircraft: "#f47230", vessel: "#00b894", satellite: "#d6336c", feed: "#6a4ce2" };

// Lazy: Cesium is large; only pages with a map pay for it. Static runtime + offline imagery live at /cesium/.
let cesium: Promise<Cesium> | null = null;
function loadCesium(): Promise<Cesium> {
  (window as unknown as { CESIUM_BASE_URL: string }).CESIUM_BASE_URL = "/cesium/";
  cesium ??= Promise.all([import("@cesium/engine"), import("@cesium/engine/Source/Widget/CesiumWidget.css")]).then(([c]) => c);
  return cesium;
}

/** Position at time t (linear interpolation along the track). */
function at(tr: Track, t: number): [number, number, number] | null {
  if (!tr.t.length || t < tr.t[0] || t > tr.t[tr.t.length - 1]) return null;
  let i = tr.t.findIndex((x) => x >= t);
  if (i <= 0) i = 1;
  const a = i - 1, f = (t - tr.t[a]) / (tr.t[i] - tr.t[a] || 1);
  const lerp = (v: number[]) => v[a] + (v[i] - v[a]) * f;
  return [lerp(tr.lon), lerp(tr.lat), lerp(tr.alt)];
}

/** 3D map of every track in the given runs (recorded or live). Offline globe; follows the plot cursor. */
export function TrackMap({ runIds, live, windowS, height = 360, follow, plannedRoute }: { runIds: string[]; live?: boolean; windowS?: number; height?: number; follow?: boolean; plannedRoute?: number[][] }) {
  const el = useRef<HTMLDivElement>(null);
  const viewer = useRef<import("@cesium/engine").CesiumWidget | null>(null);
  const C = useRef<Cesium | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const framed = useRef(false);
  const results = useQueries({
    queries: runIds.map((id) => ({
      queryKey: ["tracks", id, windowS ?? null],
      queryFn: () => api<TracksResp>(`/runs/${id}/tracks?max_points=3000${windowS ? `&window_s=${windowS}` : ""}`),
      refetchInterval: live ? 2000 : false,
    })),
  });
  const data = results.map((r) => r.data).filter(Boolean) as TracksResp[];
  const all = data.flatMap((d, k) => d.tracks.map((t) => ({ ...t, key: `${runIds[k]}:${t.id}`, t0: d.t_start ?? 0 })));

  useEffect(() => {
    let dead = false;
    loadCesium().then(async (Cs) => {
      if (dead || !el.current) return;
      C.current = Cs;
      try {
        const imagery = await Cs.TileMapServiceImageryProvider.fromUrl(Cs.buildModuleUrl("Assets/Textures/NaturalEarthII"));
        // offline world imagery shipped with Cesium (no ion, no CDN), rendered monochrome to match the UI
        const base = new Cs.ImageryLayer(imagery, { saturation: 0.35, brightness: 1.05, contrast: 1.0 });
        viewer.current = new Cs.CesiumWidget(el.current, { baseLayer: base, requestRenderMode: true, scene3DOnly: true });
        const sc = viewer.current.scene; // map surface follows the theme
        const dark = document.documentElement.dataset.theme === "dark";
        sc.globe.baseColor = Cs.Color.fromCssColorString(dark ? "#1a1d20" : "#dfe3e6");
        sc.backgroundColor = Cs.Color.fromCssColorString(dark ? "#101214" : "#eceef0");
        if (dark) { base.brightness = 0.55; base.saturation = 0.2; }
        if (sc.skyBox) sc.skyBox.show = false;
        if (sc.skyAtmosphere) sc.skyAtmosphere.show = false;
        if (sc.sun) sc.sun.show = false;
        if (sc.moon) sc.moon.show = false;
        setReady(true);
      } catch (e) {
        setError(`3D map unavailable: ${(e as Error).message}`);
      }
    });
    return () => { dead = true; viewer.current?.destroy(); viewer.current = null; };
  }, []);

  // draw / update tracks
  useEffect(() => {
    const v = viewer.current, Cs = C.current;
    if (!ready || !v || !Cs) return;
    v.entities.removeAll();
    const lats = all.flatMap((t) => t.lat), lons = all.flatMap((t) => t.lon);
    const span = all.length ? Math.max(Math.max(...lats) - Math.min(...lats), Math.max(...lons) - Math.min(...lons)) : 0;
    if (all.length && span < 5) { // range grid: a local-area aid (feeds spread over continents get the bare globe)
      const pad = span * 0.4 + 0.0002;
      const clampLat = (x: number) => Math.max(-89.9, Math.min(89.9, x)), clampLon = (x: number) => Math.max(-180, Math.min(180, x));
      v.entities.add({ rectangle: {
        coordinates: Cs.Rectangle.fromDegrees(clampLon(Math.min(...lons) - pad), clampLat(Math.min(...lats) - pad), clampLon(Math.max(...lons) + pad), clampLat(Math.max(...lats) + pad)),
        material: new Cs.GridMaterialProperty({ color: Cs.Color.BLACK.withAlpha(0.18), cellAlpha: 0.04, lineCount: new Cs.Cartesian2(10, 10), lineThickness: new Cs.Cartesian2(1, 1) }),
      } });
    }
    for (const tr of all) {
      const color = Cs.Color.fromCssColorString(COLOR[tr.kind]);
      const pos = Cs.Cartesian3.fromDegreesArrayHeights(tr.lon.flatMap((lo, i) => [lo, tr.lat[i], tr.alt[i]]));
      if (pos.length > 1) v.entities.add({ polyline: { positions: pos, width: tr.kind === "vehicle" ? 2.5 : 1.5, material: color } });
      const n = tr.t.length - 1;
      v.entities.add({
        position: Cs.Cartesian3.fromDegrees(tr.lon[n], tr.lat[n], tr.alt[n]),
        point: { pixelSize: tr.kind === "vehicle" ? 10 : 6, color, outlineColor: Cs.Color.WHITE, outlineWidth: 1.5 },
        label: { show: all.length <= 25 || tr.kind === "vehicle", // a busy sea lane: points, not 200 overlapping labels
          text: tr.kind === "vessel" ? tr.name : `${tr.name}  ${Math.round(tr.alt[n])} m`, font: "bold 13px Arial, sans-serif", fillColor: Cs.Color.fromCssColorString("#18181b"),
          showBackground: true, backgroundPadding: new Cs.Cartesian2(7, 4), backgroundColor: Cs.Color.fromCssColorString("rgba(255,255,255,0.9)"), pixelOffset: new Cs.Cartesian2(10, -12),
          horizontalOrigin: Cs.HorizontalOrigin.LEFT },
      });
    }
    const fps = data.flatMap((d) => d.footprints ?? []);
    for (const f of fps.slice(-20)) { // STANAG 4609: what the sensor saw — line of sight + image footprint on the ground
      v.entities.add({ polyline: { positions: Cs.Cartesian3.fromDegreesArrayHeights([f.platform[1], f.platform[0], f.platform[2], f.center[1], f.center[0], f.center[2]]),
        width: 1.5, material: new Cs.PolylineDashMaterialProperty({ color: Cs.Color.fromCssColorString("#f47230") }) } });
      if (f.corners.length === 4) v.entities.add({ polygon: { hierarchy: Cs.Cartesian3.fromDegreesArray(f.corners.flatMap(([la, lo]) => [lo, la])),
        material: Cs.Color.fromCssColorString("#f47230").withAlpha(0.25), outline: true, outlineColor: Cs.Color.fromCssColorString("#f47230") } });
      v.entities.add({ position: Cs.Cartesian3.fromDegrees(f.center[1], f.center[0], f.center[2]), point: { pixelSize: 7, color: Cs.Color.fromCssColorString("#f47230") },
        label: { text: "frame centre", font: "11px Arial, sans-serif", pixelOffset: new Cs.Cartesian2(8, -8), horizontalOrigin: Cs.HorizontalOrigin.LEFT,
          fillColor: Cs.Color.fromCssColorString("#18181b"), showBackground: true, backgroundColor: Cs.Color.fromCssColorString("rgba(255,255,255,0.85)") } });
    }
    if (plannedRoute && plannedRoute.length >= 2) {
      const pos = Cs.Cartesian3.fromDegreesArray(plannedRoute.flatMap(([la, lo]) => [lo, la]));
      v.entities.add({ polyline: { positions: pos, width: 2, material: new Cs.PolylineDashMaterialProperty({ color: Cs.Color.fromCssColorString("#f2a600") }) } });
      plannedRoute.forEach(([la, lo], wi) => v.entities.add({
        position: Cs.Cartesian3.fromDegrees(lo, la, 0),
        point: { pixelSize: 6, color: Cs.Color.fromCssColorString("#f2a600"), outlineColor: Cs.Color.WHITE, outlineWidth: 1 },
        label: { show: plannedRoute.length <= 15, text: `WP${wi + 1}`, font: "11px Arial, sans-serif", pixelOffset: new Cs.Cartesian2(8, -8),
          fillColor: Cs.Color.fromCssColorString("#18181b"), showBackground: true, backgroundColor: Cs.Color.fromCssColorString("rgba(255,255,255,0.85)") },
      }));
    }
    if (!framed.current && all.length && results.every((r) => !r.isLoading)) { // frame once every feed has answered
      framed.current = true;
      fit();
    }
    v.scene.requestRender();
  }, [ready, JSON.stringify(all.map((t) => [t.key, t.t.length, t.t[t.t.length - 1]])), JSON.stringify(plannedRoute ?? [])]); // eslint-disable-line react-hooks/exhaustive-deps

  function fit() {
    const v = viewer.current, Cs = C.current;
    if (!v || !Cs || !all.length) return;
    const pts = [...all.flatMap((tr) => tr.lon.map((lo, i) => Cs.Cartesian3.fromDegrees(lo, tr.lat[i], tr.alt[i]))),
      ...data.flatMap((d) => d.footprints ?? []).map((f) => Cs.Cartesian3.fromDegrees(f.center[1], f.center[0], f.center[2]))];
    const sphere = Cs.BoundingSphere.fromPoints(pts);
    v.camera.flyToBoundingSphere(sphere, { duration: 0, offset: new Cs.HeadingPitchRange(0, -0.55, Math.max(sphere.radius * 4.5, 120)) });
    v.scene.requestRender();
  }

  // follow the plot cursor
  useEffect(() => {
    const onCursor = (e: Event) => {
      const { t, live: isLive } = (e as CustomEvent<{ t: number; live: boolean }>).detail;
      const v = viewer.current, Cs = C.current;
      if (!v || !Cs || isLive !== !!live) return;
      const marker = v.entities.getById("cursor") ?? v.entities.add({ id: "cursor", point: { pixelSize: 12, color: Cs.Color.WHITE, outlineColor: Cs.Color.fromCssColorString("#6a4ce2"), outlineWidth: 3 } });
      const p = all.map((tr) => at(tr, live ? t - tr.t0 : t)).find(Boolean);
      marker.show = !!p;
      if (p) marker.position = new Cs.ConstantPositionProperty(Cs.Cartesian3.fromDegrees(p[0], p[1], p[2]));
      if (follow && p) { // mission replay: the camera rides along, keeping its heading / tilt / distance
        const cam = v.camera;
        const range = Math.max(150, Math.min(20_000, Cs.Cartesian3.distance(cam.positionWC, Cs.Cartesian3.fromDegrees(p[0], p[1], p[2]))));
        cam.lookAt(Cs.Cartesian3.fromDegrees(p[0], p[1], p[2]), new Cs.HeadingPitchRange(cam.heading, Math.min(-0.25, cam.pitch), range));
      }
      const fps = data.flatMap((d) => d.footprints ?? []); // sensor line of sight at this moment (STANAG 4609)
      const near = fps.reduce<(typeof fps)[number] | null>((b, f) => (Math.abs(f.t - t) < 5 && (!b || Math.abs(f.t - t) < Math.abs(b.t - t)) ? f : b), null);
      const los = v.entities.getById("los-now") ?? v.entities.add({ id: "los-now", polyline: { positions: [], width: 3, material: Cs.Color.fromCssColorString("#ec4647") } });
      los.show = !!near;
      if (near && los.polyline) los.polyline.positions = new Cs.ConstantProperty(Cs.Cartesian3.fromDegreesArrayHeights(
        [near.platform[1], near.platform[0], near.platform[2], near.center[1], near.center[0], near.center[2]]));
      v.scene.requestRender();
    };
    window.addEventListener("redline:cursor", onCursor);
    return () => window.removeEventListener("redline:cursor", onCursor);
  });

  const counts = { vehicle: all.filter((t) => t.kind === "vehicle").length, aircraft: all.filter((t) => t.kind === "aircraft").length,
    vessel: all.filter((t) => t.kind === "vessel").length, satellite: all.filter((t) => t.kind === "satellite").length, feed: all.filter((t) => t.kind === "feed").length };
  return (
    <div className="glass card map-card">
      <div className="chart-title">
        <span>Map</span>
        <span className="muted small">
          {counts.vehicle > 0 && <><span className="sw" style={{ background: COLOR.vehicle }} /> vehicle </>}
          {counts.aircraft > 0 && <><span className="sw" style={{ background: COLOR.aircraft }} /> {counts.aircraft} aircraft </>}
          {counts.vessel > 0 && <><span className="sw" style={{ background: COLOR.vessel }} /> {counts.vessel} ships </>}
          {counts.satellite > 0 && <><span className="sw" style={{ background: COLOR.satellite }} /> {counts.satellite} satellites </>}
          {counts.feed > 0 && <><span className="sw" style={{ background: COLOR.feed }} /> {counts.feed} feed </>}
          {data.some((d) => d.footprints?.length) && <><span className="sw" style={{ background: "#f47230" }} /> sensor footprint </>}
          {!all.length && (results.some((r) => r.isLoading) ? "loading positions…" : "no position data yet")}
          {all.length > 0 && <button className="btn ghost small map-fit" onClick={fit}>Fit all</button>}
        </span>
      </div>
      {error ? <p className="muted small">{error}</p> : <div ref={el} className="map" style={{ height }} data-tracks={all.length} data-footprints={data.reduce((n, d) => n + (d.footprints?.length ?? 0), 0)} />}
    </div>
  );
}

/** Ask once whether a run has any track (so pages only show a map when there is something to put on it). */
export function useHasTracks(runId: string | undefined) {
  const [has, setHas] = useState(false);
  useEffect(() => {
    if (!runId) return;
    api<TracksResp>(`/runs/${runId}/tracks?max_points=10`).then((r) => setHas(r.tracks.length > 0)).catch(() => setHas(false));
  }, [runId]);
  return has;
}
