import { Connect } from "./Connect";
import { SharedWithMe } from "./Share";
import { AutonomyStudio } from "./Autonomy";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Component, FormEvent, ReactNode, useEffect, useRef, useState } from "react";

import { Assets } from "./Assets";
import { api, oidc } from "./auth";
import { Home } from "./Home";
import { Icon } from "./Icons";
import { PanelFrame } from "./Workbook";
import { Import } from "./Import";
import { LiveOps, LiveView } from "./Live";
import { MaritimeOps } from "./Maritime";
import { ago, go, inSector, label, Me, Sector, SECTORS, setSector, setThemePref, ThemePref, toast, useRoute, useSector, useTheme, useToasts } from "./lib";
import { Analyst, useProblems } from "./Analyst";
import { Palette } from "./Palette";
import { PlanView } from "./Plans";
import { ProgramDetail } from "./Program";
import { RunView } from "./Runs";

type Program = { id: string; name: string; description: string; created_at: string; my_role: string | null };
type Audit = { id: number; at: string; actor_email: string; action: string; target_type: string; target_id: string; ip: string; detail: object };
type OrgUser = { id: string; email: string; name: string; created_at: string };
type Invited = OrgUser & { role: string; temporary_password: string | null };
type Svc = { name: string; target: string; ok: boolean; latency_ms: number; detail: string };

const ORG_ROLES = ["analyst", "test_engineer", "program_lead", "external_viewer", "org_admin"];

const ROLE_ORDER = ["org_admin", "program_lead", "test_engineer", "analyst", "external_viewer"];
const primaryRole = (roles: string[]) => ROLE_ORDER.find((r) => roles.includes(r)) ?? "member";

export function App({ signedIn }: { signedIn: boolean }) {
  if (!signedIn) return <SignIn />;
  return <Shell />;
}

function SignIn() {
  return (
    <div className="center">
      <div className="glass card signin">
        <Logo />
        <h1>Test data, under your control.</h1>
        <p className="muted">Sovereign, air-gapped telemetry platform for defense hardware teams.</p>
        <button className="btn primary wide" onClick={() => oidc.signinRedirect()}>Sign in with SSO</button>
      </div>
    </div>
  );
}

// Classification marking colours follow common practice (green unclassified … red secret); text always says it.
const MARKING: Record<string, string> = { UNCLASSIFIED: "#0aac23", RESTRICTED: "#d28e05", CONFIDENTIAL: "#338ced", SECRET: "#dc3c3d", "TOP SECRET": "#e76624" };

function Banner({ text }: { text?: string }) {
  if (!text) return null;
  const color = MARKING[Object.keys(MARKING).sort((a, b) => b.length - a.length).find((k) => text.toUpperCase().startsWith(k)) ?? ""] ?? "#8e8e93";
  return <div className="banner" style={{ background: color }} role="note" aria-label={`Classification: ${text}`}>{text}</div>;
}

const SHORTCUTS: [string, string][] = [["/", "Search runs, channels, assets"], ["Z", "Reset zoom (run page)"], ["\u2190 \u2192", "Pan the time window"],
  ["C", "Compare with another run"], ["?", "Show this help"], ["Esc", "Close"]];

/** One broken panel must never blank the whole app: show the error where it happened, keep everything else. */
class Guard extends Component<{ children: ReactNode; label: string }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  componentDidCatch(error: Error) { console.error(`[${this.props.label}]`, error); }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="glass card guard" role="alert">
        <b>{this.props.label} hit an error</b>
        <div className="muted small mono">{this.state.error.message}</div>
        <button className="btn small" onClick={() => this.setState({ error: null })}>Try again</button>
      </div>
    );
  }
}

const SECTION: Record<string, string> = { "": "Home", connect: "Connect", import: "Import", live: "Live", programs: "Programs", autonomy: "Autonomy", assets: "Assets",
  maritime: "Sea & Maritime", people: "People", audit: "Audit log", system: "System" };
const initials = (n: string) => n.split(/[\s@.]+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase()).join("");

/** Avatar → profile, appearance (light / dark / system), sign out. */
function SettingsMenu({ me }: { me?: Me }) {
  const [open, setOpen] = useState(false);
  const [pref] = useTheme();
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!(e.target as HTMLElement).closest(".me-menu")) setOpen(false); };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <div className="me-menu">
      <button className="avatar avatar-btn" onClick={() => setOpen((o) => !o)} aria-label="Settings and profile" aria-expanded={open}>{initials(me?.name || me?.email || "")}</button>
      {open && (
        <div className="menu" role="menu">
          <div className="menu-who"><b>{me?.name || me?.email}</b><span className="muted small">{me?.email} · {me?.org} · {label(primaryRole(me?.roles ?? []))}</span></div>
          <div>
            <div className="menu-label">Appearance</div>
            <div className="seg" role="radiogroup" aria-label="Appearance">
              {(["light", "dark", "system"] as ThemePref[]).map((p) => (
                <button key={p} role="radio" aria-checked={pref === p} className={pref === p ? "on" : ""} onClick={() => setThemePref(p)}>{p === "light" ? "Light" : p === "dark" ? "Dark" : "System"}</button>
              ))}
            </div>
          </div>
          <button className="btn ghost small" onClick={() => oidc.signoutRedirect()}>Sign out</button>
        </div>
      )}
    </div>
  );
}

/** First sign-in: pick the industry, so only its apps show. Changeable any time from the top bar. */
function SectorPicker() {
  return (
    <div className="help-overlay" role="dialog" aria-modal="true" aria-label="Choose your sector">
      <div className="glass card sector-pick">
        <h2>What are you testing?</h2>
        <p className="muted small">REDline shows only the apps for your sector. You can switch any time from the top bar.</p>
        <div className="sector-grid">
          {SECTORS.map((s) => (
            <button key={s.id} className="sector-opt" onClick={() => setSector(s.id)}>
              <b>{s.name}</b><span className="muted small">{s.blurb}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

function Logo() {
  return (
    <a className="logo" href="#/">REDline</a>
  );
}

/** Ask AI button with a count of runs whose problems nobody has reviewed yet; a new one raises a toast. */
function AiButton() {
  const p = useProblems();
  const open = p.data?.needs_attention.filter((r) => !r.reviewed) ?? [];
  const seen = useRef<Set<string> | null>(null);
  useEffect(() => {
    if (!p.data) return;
    const ids = new Set(open.map((r) => r.run_id));
    if (seen.current) {
      const fresh = open.filter((r) => !seen.current!.has(r.run_id));
      if (fresh.length) toast(`AI found problems in ${fresh.map((r) => r.run).join(", ")} - see Ask AI > Problems`, "err");
    }
    seen.current = ids;
  }, [p.data]); // ponytail: open is derived from p.data
  return (
    <button className="btn ghost small ai-btn" onClick={() => window.dispatchEvent(new Event("redline:ai"))}
      title={open.length ? `${open.length} runs with unreviewed problems` : "Ask the AI analyst"}>
      ✦ Ask AI{open.length > 0 && <span className="ai-count">{open.length}</span>}
    </button>
  );
}

function Toasts() {
  const toasts = useToasts();
  return (
    <div className="toasts">
      {toasts.map((t) => <div key={t.id} className={`glass toast ${t.kind}`}>{t.text}</div>)}
    </div>
  );
}

function Shell() {
  const route = useRoute();
  const me = useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/me") });
  const programs = useQuery({ queryKey: ["programs"], queryFn: () => api<Program[]>("/programs") });
  const isAdmin = !!me.data?.roles.includes("org_admin");
  const [page, id, sub] = route;
  const section = page === "runs" || page === "plans" ? "programs" : page ?? "";
  const qc = useQueryClient();
  const refetched = useRef(new Set<string>());
  const canWriteFor = (pid: string) => {
    const p = programs.data?.find((x) => x.id === pid);
    if (programs.data && pid && !p && !refetched.current.has(pid)) { // created since login (other tab, API, colleague)
      refetched.current.add(pid);
      queueMicrotask(() => qc.invalidateQueries({ queryKey: ["programs"] }));
    }
    return isAdmin || ["program_lead", "test_engineer"].includes(p?.my_role ?? "");
  };
  const sector = useSector();
  const RailLink = ({ to, icon, label: text, only }: { to: string; icon: string; label: string; only?: Sector[] }) => !inSector(sector, only) ? null :
    <a href={`#/${to}`} className={section === to ? "active" : ""} aria-label={text} title={text}><Icon name={icon} size={19} /></a>;

  const [help, setHelp] = useState(false);
  const [, theme] = useTheme(); // pages remount so plots and the map redraw in the new palette
  useEffect(() => { // global shortcuts (ignored while typing)
    const on = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (el.closest("input, textarea, select, [contenteditable]") || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "/") { e.preventDefault(); window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true })); }
      if (e.key === "?") setHelp((h) => !h);
      if (e.key === "Escape") setHelp(false);
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);
  const currentProgram = page === "programs" && id ? id : "";

  return (
    <div className="app">
    <Banner text={me.data?.classification} />
    {!sector && <SectorPicker />}
    <header className="appbar">
      <a className="mark" href="#/" aria-label="REDline home" title="REDline"><span /></a>
      <div className="crumbs-top">
        <span className="crumb-section">{SECTION[section] ?? "Home"}</span>
        {(page === "programs" || page === "runs" || page === "plans") && <>
          <span className="crumb-sep">/</span>
          <select className="prog-switch" value={currentProgram} onChange={(e) => e.target.value && go(`/programs/${e.target.value}`)} aria-label="Switch program">
            <option value="">All programs</option>
            {programs.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </>}
      </div>
      <button className="cmd search-btn" onClick={() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }))}>
        <Icon name="search" size={16} /><span>Search or type a command</span><kbd>/</kbd>
      </button>
      <div className="appbar-right">
        <select className="sector-switch" value={sector ?? "all"} onChange={(e) => setSector(e.target.value as Sector)} aria-label="Sector" title="Which sector's apps to show">
          {SECTORS.map((s) => <option key={s.id} value={s.id}>{s.id === "all" ? "All sectors" : s.name}</option>)}
        </select>
        <AiButton />
        <button className="icon-btn" onClick={() => setHelp(true)} title="Keyboard shortcuts (?)" aria-label="Keyboard shortcuts">?</button>
        <SettingsMenu me={me.data} />
      </div>
    </header>
    <div className="shell">
      <aside className="rail">
        <nav>
          <RailLink to="" icon="home" label="Home" />
          <RailLink to="connect" icon="plug" label="Connect" />
          <RailLink to="import" icon="import" label="Import" />
          <RailLink to="live" icon="live" label="Live" />
          <RailLink to="programs" icon="programs" label="Programs" />
          <RailLink to="autonomy" icon="autonomy" label="Autonomy" only={["defense", "maritime"]} />
          <RailLink to="maritime" icon="maritime" label="Sea & Maritime" only={["maritime"]} />
          <RailLink to="assets" icon="assets" label="Assets & fleet" />
          <RailLink to="shared" icon="share" label="Shared with me" />
          {isAdmin && <>
            <span className="rail-sep" />
            <RailLink to="people" icon="people" label="People" />
            <RailLink to="audit" icon="audit" label="Audit log" />
            <RailLink to="system" icon="system" label="System" />
          </>}
        </nav>
      </aside>
      <div className="main-col">
      <main key={route.join("/") + theme}>
        <Guard label="This page">
        {!page && <Home me={me.data} />}
        {page === "programs" && !id && <Programs me={me.data} programs={programs.data} loading={programs.isLoading} />}
        {page === "programs" && id && <ProgramDetail id={id} tab={sub} me={me.data} />}
        {page === "plans" && id && <PlanView id={id} me={me.data} />}
        {page === "runs" && id && <RunView id={id} canWriteFor={canWriteFor} me={me.data} />}
        {page === "shared" && <SharedWithMe id={id} />}
        {page === "autonomy" && <AutonomyStudio />}
        {page === "assets" && <Assets me={me.data} />}
        {page === "maritime" && <MaritimeOps me={me.data} />}
        {page === "connect" && <Connect />}
        {page === "import" && <Import />}
        {page === "live" && !id && <LiveOps />}
        {page === "live" && id && <LiveView id={id} />}
        {page === "people" && isAdmin && <People />}
        {page === "audit" && isAdmin && <AuditLog />}
        {page === "system" && isAdmin && <System />}
        {page && !["connect", "import", "live", "programs", "runs", "plans", "autonomy", "assets", "maritime", "people", "audit", "system", "shared"].includes(page) && (
          <div className="empty glass card"><h2>Not found</h2><p className="muted">No page at #/{route.join("/")}. <a href="#/">Go home</a></p></div>
        )}
        </Guard>
      </main>
      </div>
      <Palette />
      <Guard label="AI Analyst"><Analyst /></Guard>
      <Toasts />
      {help && (
        <div className="help-overlay" onClick={() => setHelp(false)}>
          <div className="glass card help" onClick={(e) => e.stopPropagation()}>
            <h3>Keyboard shortcuts</h3>
            {SHORTCUTS.map(([k, d]) => <div key={k} className="help-row"><kbd>{k}</kbd><span>{d}</span></div>)}
          </div>
        </div>
      )}
    </div>
    </div>
  );
}

function Programs({ me, programs, loading }: { me?: Me; programs?: Program[]; loading: boolean }) {
  const qc = useQueryClient();
  const canCreate = me?.roles.some((r) => r === "org_admin" || r === "program_lead");
  const create = useMutation({
    mutationFn: (body: { name: string; description: string }) =>
      api<Program>("/programs", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: (p) => { qc.invalidateQueries({ queryKey: ["programs"] }); toast(`Program ${p.name} created`); go(`/programs/${p.id}`); },
    onError: (e) => toast(e.message, "err"),
  });

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    create.mutate({ name: String(f.get("name")), description: String(f.get("description")) });
    e.currentTarget.reset();
  }

  return (
    <>
      <header className="page-head">
        <h2>Programs</h2>
        <span className="muted">{programs?.length ?? 0} total</span>
      </header>
      {canCreate && (
        <form className="glass card row" onSubmit={submit}>
          <input name="name" placeholder="Program name, e.g. UAS-7 Flight Test" required maxLength={200} />
          <input name="description" placeholder="Description (optional)" />
          <button className="btn primary" disabled={create.isPending}>Create program</button>
        </form>
      )}
      {loading && <div className="grid">{[0, 1, 2].map((i) => <div key={i} className="glass card tile skeleton" />)}</div>}
      {programs?.length === 0 && (
        <div className="glass card empty">
          <p>No programs yet.</p>
          <p className="muted">{canCreate ? "Create one above to start uploading test data." : "Ask a program lead to add you to a program."}</p>
        </div>
      )}
      <div className="grid">
        {programs?.map((p) => (
          <a key={p.id} className="glass card tile" href={`#/programs/${p.id}`}>
            <div className="tile-title">{p.name}</div>
            <div className="muted">{p.description || "—"}</div>
            <div className="tile-foot">
              <span className="pill">{p.my_role ? label(p.my_role) : "admin view"}</span>
              <span className="muted mono small">{ago(p.created_at)}</span>
            </div>
          </a>
        ))}
      </div>
    </>
  );
}

function People() {
  const qc = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: () => api<OrgUser[]>("/users") });
  const invite = useMutation({
    mutationFn: (body: Record<string, string>) => api<Invited>("/users/invite", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["users"] }),
  });

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    invite.mutate(Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>);
    e.currentTarget.reset();
  }

  const done = invite.data;
  return (
    <>
      <header className="page-head">
        <h2>People</h2>
        <span className="muted">Invite-only · no public sign-up</span>
      </header>
      <form className="glass card row" onSubmit={submit}>
        <input name="email" type="email" placeholder="name@org.in" required />
        <input name="first_name" placeholder="First name" required maxLength={100} />
        <input name="last_name" placeholder="Last name" maxLength={100} />
        <select name="role" defaultValue="analyst">
          {ORG_ROLES.map((r) => <option key={r} value={r}>{label(r)}</option>)}
        </select>
        <button className="btn primary" disabled={invite.isPending}>Invite</button>
      </form>
      {invite.error && <p className="error">{invite.error.message}</p>}
      {done && (
        <div className="glass card notice">
          <strong>{done.email} invited as {label(done.role)}.</strong>
          {done.temporary_password ? (
            <>
              <p className="muted">One-time password — share it securely. Shown only once; they must set a new password at first sign-in.</p>
              <div className="row">
                <code className="secret">{done.temporary_password}</code>
                <button className="btn ghost small" onClick={() => navigator.clipboard.writeText(done.temporary_password!)}>Copy</button>
              </div>
            </>
          ) : (
            <p className="muted">They've been emailed a link to set their password (valid 72 h).</p>
          )}
        </div>
      )}
      <section className="glass card">
        <table>
          <thead><tr><th>Name</th><th>Email</th><th>Added</th></tr></thead>
          <tbody>
            {users.data?.map((u) => (
              <tr key={u.id}>
                <td>{u.name}</td>
                <td className="mono">{u.email}</td>
                <td className="mono small">{new Date(u.created_at).toLocaleDateString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

// Browser-facing endpoints of the local stack (see deploy/docker-compose.yml).
const CONSOLES = [
  { name: "REDline app", url: "http://localhost:3000", note: "this UI (nginx → API)" },
  { name: "API docs (OpenAPI)", url: "http://localhost:3000/api/docs", note: "every endpoint, try-it-out" },
  { name: "Keycloak admin", url: "http://localhost:8080/admin/master/console/#/redline", note: "users, roles, SSO, MFA · admin / KEYCLOAK_ADMIN_PASSWORD" },
  { name: "MinIO console", url: "http://localhost:9001", note: "raw file storage · MINIO_ROOT_USER / PASSWORD" },
];

function System() {
  const status = useQuery({
    queryKey: ["system"],
    queryFn: () => api<{ api: { version: string }; services: Svc[] }>("/system/status"),
    refetchInterval: 10_000,
  });
  const svcs = status.data?.services ?? [];
  const up = svcs.filter((s) => s.ok).length;
  const slowest = svcs.reduce((m, s) => Math.max(m, s.latency_ms ?? 0), 0);

  return (
    <>
      <header className="page-head">
        <h2>System</h2>
        <span className="muted small">Live from the API · refreshes every 10 s</span>
        <div className="head-actions"><button className="btn ghost small" onClick={() => status.refetch()}>Refresh</button></div>
      </header>
      <div className="tiles sys-tiles">
        <div className="tile"><div className="tile-label">Services</div>
          <div className="tile-value">{status.data && <span className={`stat-icon ${up === svcs.length ? "s-good" : "s-critical"}`}>{up === svcs.length ? "\u2713" : "\u2715"}</span>}{status.data ? `${up} / ${svcs.length} up` : "checking…"}</div></div>
        <div className="tile"><div className="tile-label">API version</div><div className="tile-value">{status.data?.api.version ?? "—"}</div></div>
        <div className="tile"><div className="tile-label">Slowest check</div><div className="tile-value">{status.data ? `${slowest} ms` : "—"}</div></div>
      </div>
      <PanelFrame title="Services">
        <div className="table-wrap"><table className="sys-table">
          <colgroup><col style={{ width: 120 }} /><col style={{ width: 170 }} /><col /><col /><col style={{ width: 90 }} /></colgroup>
          <thead><tr><th>Status</th><th>Service</th><th>Endpoint</th><th>Detail</th><th className="right">Latency</th></tr></thead>
          <tbody>
            {svcs.map((s) => (
              <tr key={s.name}>
                <td className={s.ok ? "s-good-text" : "s-critical-text"}>{s.ok ? "\u2713 up" : "\u2715 down"}</td>
                <td><b>{s.name}</b></td>
                <td className="mono small muted">{s.target}</td>
                <td className={s.ok ? "mono small" : "mono small error"}>{s.detail}</td>
                <td className="mono small right">{s.latency_ms} ms</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      </PanelFrame>
      <PanelFrame title="Consoles">
        <div className="console-grid">
          {CONSOLES.map((c) => (
            <a key={c.name} className="console" href={c.url} target="_blank" rel="noreferrer">
              <span className="console-name">{c.name}</span>
              <span className="mono small">{c.url}</span>
              <span className="muted small">{c.note}</span>
            </a>
          ))}
        </div>
      </PanelFrame>
    </>
  );
}

function AuditLog() {
  const audit = useQuery({ queryKey: ["audit"], queryFn: () => api<Audit[]>("/audit") });

  async function exportCsv() {
    const user = await oidc.getUser();
    const res = await fetch("/api/audit/export.csv", { headers: { authorization: `Bearer ${user?.access_token}` } });
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(await res.blob()), download: "audit.csv" });
    a.click();
    audit.refetch();
  }

  return (
    <>
      <header className="page-head">
        <h2>Audit log</h2>
        <span className="muted">Append-only · every write, login and export</span>
        <button className="btn ghost" onClick={exportCsv}>Export CSV</button>
      </header>
      <section className="glass card">
        <div className="table-wrap"><table>
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>IP</th></tr></thead>
          <tbody>
            {audit.data?.map((a) => (
              <tr key={a.id}>
                <td className="mono small">{new Date(a.at).toLocaleString()}</td>
                <td className="small">{a.actor_email}</td>
                <td><span className="pill">{a.action}</span></td>
                <td className="mono small" title={JSON.stringify(a.detail)}>{a.target_type} {a.target_id.slice(0, 8)}</td>
                <td className="mono small">{a.ip}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      </section>
    </>
  );
}
