import { useEffect, useState, useSyncExternalStore } from "react";

// ---------- routing: hash URLs (#/runs/<id>) — deep links + back button, no router dependency ----------

const subscribe = (cb: () => void) => {
  window.addEventListener("hashchange", cb);
  return () => window.removeEventListener("hashchange", cb);
};

/** Current path segments, e.g. "#/runs/abc" → ["runs", "abc"]. */
export function useRoute(): string[] {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  return hash.replace(/^#\/?/, "").split("?")[0].split("/").filter(Boolean);
}

export const go = (path: string) => { window.location.hash = path; };

// ---------- toasts ----------

export type Toast = { id: number; kind: "ok" | "err"; text: string };
let toasts: Toast[] = [];
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export function toast(text: string, kind: Toast["kind"] = "ok") {
  const id = Date.now() + Math.random();
  toasts = [...toasts, { id, kind, text }];
  emit();
  setTimeout(() => { toasts = toasts.filter((t) => t.id !== id); emit(); }, kind === "err" ? 7000 : 3500);
}

export function useToasts(): Toast[] {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => listeners.delete(cb); }, () => toasts);
}

// ---------- formatting ----------

export const label = (r: string) => r.replace(/_/g, " ");
export const fmtBytes = (n: number) => (n > 1e9 ? `${(n / 1e9).toFixed(2)} GB` : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, n / 1e3).toFixed(0)} KB`);
export const fmtDur = (s: number | null) => (s == null ? "—" : s > 3600 ? `${(s / 3600).toFixed(1)} h` : s > 60 ? `${(s / 60).toFixed(1)} min` : `${s.toFixed(1)} s`);
export const fmtNum = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)}B` : n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : String(n));
export function ago(iso: string) {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}

// ---------- shared types ----------

export type Me = { id: string; email: string; name: string; org: string; roles: string[]; classification?: string };
export type Run = {
  id: string; program_id: string; name: string; status: "queued" | "parsing" | "ready" | "failed" | "live"; error: string;
  filename: string; format: string; sha256: string; size_bytes: number; duration_s: number | null; sample_count: number;
  created_at: string; duplicate?: boolean; asset_id: string | null; tags: string[]; notes: string; program_name?: string;
  started_at_utc?: string | null;
};
export type Chan = { id: string; name: string; unit: string; sample_count: number; v_min: number; v_max: number; v_mean: number | null; formula?: string | null };
export type Asset = { id: string; name: string; kind: string; serial: string; created_at: string; runs: number };


// ---------- appearance: light / dark / system (Settings menu); remembered per browser ----------
export type ThemePref = "light" | "dark" | "system";
const THEME_KEY = "redline.theme";
export const themePref = (): ThemePref => (localStorage.getItem(THEME_KEY) as ThemePref) || "light";
export function applyTheme(p: ThemePref = themePref()): "light" | "dark" {
  const dark = p === "dark" || (p === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  return dark ? "dark" : "light";
}
export function setThemePref(p: ThemePref) {
  localStorage.setItem(THEME_KEY, p);
  applyTheme(p);
  window.dispatchEvent(new Event("redline:theme"));
}
export function useTheme(): [ThemePref, "light" | "dark"] {
  const [pref, setPref] = useState<ThemePref>(themePref());
  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const on = () => { applyTheme(); setPref(themePref()); };
    window.addEventListener("redline:theme", on);
    mq.addEventListener("change", on);
    return () => { window.removeEventListener("redline:theme", on); mq.removeEventListener("change", on); };
  }, []);
  return [pref, (document.documentElement.dataset.theme as "light" | "dark") || "light"];
}

// ---------- sector: which industry's apps to show (picked on first sign-in, switchable in the top bar) ----------
// ponytail: remembered per browser like the theme; move to the user profile / program if teams ask for it
export type Sector = "defense" | "maritime" | "space" | "all";
export const SECTORS: { id: Sector; name: string; blurb: string }[] = [
  { id: "defense", name: "Defense", blurb: "Drones / UAS, missiles, ground autonomy, weapons test ranges" },
  { id: "maritime", name: "Maritime", blurb: "USV / UUV, vessels, sonar, CTD, NMEA / AIS, sea trials" },
  { id: "space", name: "Space", blurb: "Launch vehicles, rocket motor static fires, avionics telemetry (Ch10, 1553, 429)" },
  { id: "all", name: "Everything", blurb: "Show every app" },
];
const SECTOR_KEY = "redline.sector";
const sectorNow = () => (localStorage.getItem(SECTOR_KEY) as Sector | null);
export function setSector(s: Sector) {
  localStorage.setItem(SECTOR_KEY, s);
  window.dispatchEvent(new Event("redline:sector"));
}
export const useSector = () => useSyncExternalStore((cb) => {
  window.addEventListener("redline:sector", cb);
  return () => window.removeEventListener("redline:sector", cb);
}, sectorNow);
/** Is a feature tagged for these sectors visible in the chosen one? Untagged features show everywhere. */
export const SECTOR_FORMATS: Record<Sector, string> = {
  defense: "PX4 ULog · MAVLink tlog · IRIG 106 Ch10 (1553 / 429) · STANAG 4609 video · CAN (.log/.blf + .dbc) · ROS 2 bags · CSV",
  maritime: "NMEA 0183 / 2000 / AIS · Sea-Bird .cnv · Triton .xtf sonar · MAVLink tlog (ArduSub / Rover) · ROS 2 bags · CSV",
  space: "Static fire DAQ CSV · RASP .eng · IRIG 106 Ch10 (1553 / 429) · CAN (.log/.blf + .dbc) · CSV",
  all: "PX4 ULog · MAVLink tlog · CSV · NMEA 0183 / 2000 / AIS · Sea-Bird .cnv · Triton .xtf · Ch10 · STANAG 4609 · ROS 2 bags · CAN (.log/.blf + .dbc)",
};
export const inSector = (s: Sector | null, tags?: Sector[]) => !tags || !s || s === "all" || tags.includes(s);
