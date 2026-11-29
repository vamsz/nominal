import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";

import { api, oidc } from "./auth";
import { RunsSection, RunView } from "./Runs";

type Me = { id: string; email: string; name: string; org: string; roles: string[] };
type Program = { id: string; name: string; description: string; created_at: string; my_role: string | null };
type Member = { user_id: string; email: string; name: string; role: string };
type Audit = { id: number; at: string; actor_email: string; action: string; target_type: string; target_id: string; ip: string; detail: object };
type OrgUser = { id: string; email: string; name: string; created_at: string };
type Invited = OrgUser & { role: string; temporary_password: string | null };
type Svc = { name: string; target: string; ok: boolean; latency_ms: number; detail: string };
type View = { page: "programs" } | { page: "program"; id: string } | { page: "people" } | { page: "audit" } | { page: "system" } | { page: "run"; id: string; programId: string };

const MEMBER_ROLES = ["program_lead", "test_engineer", "analyst", "external_viewer"];
const ORG_ROLES = ["analyst", "test_engineer", "program_lead", "external_viewer", "org_admin"];
const label = (r: string) => r.replace(/_/g, " ");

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

function Logo() {
  return (
    <div className="logo">
      <span className="logo-mark" />
      <span><b>RED</b>line</span>
    </div>
  );
}

function Shell() {
  const [view, setView] = useState<View>({ page: "programs" });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/me") });
  const isAdmin = me.data?.roles.includes("org_admin");

  return (
    <div className="shell">
      <aside className="glass sidebar">
        <Logo />
        <nav>
          <a className={view.page === "programs" || view.page === "program" || view.page === "run" ? "active" : ""} onClick={() => setView({ page: "programs" })}>Programs</a>
          {isAdmin && <a className={view.page === "people" ? "active" : ""} onClick={() => setView({ page: "people" })}>People</a>}
          {isAdmin && <a className={view.page === "audit" ? "active" : ""} onClick={() => setView({ page: "audit" })}>Audit log</a>}
          {isAdmin && <a className={view.page === "system" ? "active" : ""} onClick={() => setView({ page: "system" })}>System</a>}
        </nav>
        <div className="me">
          <div>{me.data?.name || me.data?.email}</div>
          <div className="muted mono small">{me.data?.org} · {me.data?.roles.map(label).join(", ")}</div>
          <button className="btn ghost small" onClick={() => oidc.signoutRedirect()}>Sign out</button>
        </div>
      </aside>
      <main>
        {view.page === "programs" && <Programs me={me.data} open={(id) => setView({ page: "program", id })} />}
        {view.page === "program" && (
          <ProgramDetail id={view.id} back={() => setView({ page: "programs" })} openRun={(rid) => setView({ page: "run", id: rid, programId: view.id })} />
        )}
        {view.page === "run" && <RunView id={view.id} back={() => setView({ page: "program", id: view.programId })} />}
        {view.page === "people" && <People />}
        {view.page === "audit" && <AuditLog />}
        {view.page === "system" && <System />}
      </main>
    </div>
  );
}

function Programs({ me, open }: { me?: Me; open: (id: string) => void }) {
  const qc = useQueryClient();
  const programs = useQuery({ queryKey: ["programs"], queryFn: () => api<Program[]>("/programs") });
  const canCreate = me?.roles.some((r) => r === "org_admin" || r === "program_lead");
  const create = useMutation({
    mutationFn: (body: { name: string; description: string }) =>
      api<Program>("/programs", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["programs"] }),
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
        <span className="muted">{programs.data?.length ?? 0} total</span>
      </header>
      {canCreate && (
        <form className="glass card row" onSubmit={submit}>
          <input name="name" placeholder="Program name, e.g. UAS-7 Flight Test" required maxLength={200} />
          <input name="description" placeholder="Description (optional)" />
          <button className="btn primary" disabled={create.isPending}>Create</button>
        </form>
      )}
      {create.error && <p className="error">{create.error.message}</p>}
      {programs.isLoading && <p className="muted">Loading…</p>}
      {programs.data?.length === 0 && <p className="glass card muted">No programs yet.</p>}
      <div className="grid">
        {programs.data?.map((p) => (
          <button key={p.id} className="glass card tile" onClick={() => open(p.id)}>
            <div className="tile-title">{p.name}</div>
            <div className="muted">{p.description || "—"}</div>
            <div className="tile-foot">
              <span className="pill">{p.my_role ? label(p.my_role) : "admin view"}</span>
              <span className="muted mono small">{new Date(p.created_at).toLocaleDateString()}</span>
            </div>
          </button>
        ))}
      </div>
    </>
  );
}

function ProgramDetail({ id, back, openRun }: { id: string; back: () => void; openRun: (id: string) => void }) {
  const qc = useQueryClient();
  const program = useQuery({ queryKey: ["program", id], queryFn: () => api<Program>(`/programs/${id}`) });
  const members = useQuery({ queryKey: ["members", id], queryFn: () => api<Member[]>(`/programs/${id}/members`) });
  const me = qc.getQueryData<Me>(["me"]);
  const canManage = program.data?.my_role === "program_lead" || me?.roles.includes("org_admin");
  const refresh = () => qc.invalidateQueries({ queryKey: ["members", id] });
  const add = useMutation({
    mutationFn: (body: { email: string; role: string }) =>
      api(`/programs/${id}/members`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (uid: string) => api(`/programs/${id}/members/${uid}`, { method: "DELETE" }),
    onSuccess: refresh,
  });

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    add.mutate({ email: String(f.get("email")), role: String(f.get("role")) });
    e.currentTarget.reset();
  }

  return (
    <>
      <header className="page-head">
        <button className="btn ghost small" onClick={back}>← Programs</button>
        <h2>{program.data?.name}</h2>
      </header>
      {program.data?.description && <p className="muted">{program.data.description}</p>}
      <RunsSection
        programId={id}
        canWrite={["program_lead", "test_engineer"].includes(program.data?.my_role ?? "") || !!me?.roles.includes("org_admin")}
        open={openRun}
      />
      <section className="glass card">
        <h3>Members</h3>
        {canManage && (
          <form className="row" onSubmit={submit}>
            <input name="email" type="email" placeholder="colleague@org.in" required />
            <select name="role" defaultValue="analyst">
              {MEMBER_ROLES.map((r) => <option key={r} value={r}>{label(r)}</option>)}
            </select>
            <button className="btn primary" disabled={add.isPending}>Add member</button>
          </form>
        )}
        {(add.error || remove.error) && <p className="error">{(add.error || remove.error)!.message}</p>}
        <table>
          <thead><tr><th>Name</th><th>Email</th><th>Role</th><th /></tr></thead>
          <tbody>
            {members.data?.map((m) => (
              <tr key={m.user_id}>
                <td>{m.name}</td>
                <td className="mono">{m.email}</td>
                <td><span className="pill">{label(m.role)}</span></td>
                <td className="right">
                  {canManage && <button className="btn ghost small" onClick={() => remove.mutate(m.user_id)}>Remove</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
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

  return (
    <>
      <header className="page-head">
        <h2>System</h2>
        <span className="muted">{status.data ? `${up}/${svcs.length} services up · API v${status.data.api.version}` : "checking…"}</span>
        <button className="btn ghost" onClick={() => status.refetch()}>Refresh</button>
      </header>
      <section className="glass card">
        <h3>Connections · live from the API</h3>
        <table>
          <thead><tr><th>Service</th><th>Endpoint</th><th>Status</th><th className="right">Latency</th></tr></thead>
          <tbody>
            {svcs.map((s) => (
              <tr key={s.name}>
                <td><span className={`dot ${s.ok ? "ok" : "bad"}`} />{s.name}</td>
                <td className="mono small muted">{s.target}</td>
                <td className={s.ok ? "mono small" : "mono small error"}>{s.detail}</td>
                <td className="mono small right">{s.latency_ms} ms</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="glass card">
        <h3>Consoles</h3>
        <table>
          <tbody>
            {CONSOLES.map((c) => (
              <tr key={c.name}>
                <td>{c.name}</td>
                <td className="mono small"><a href={c.url} target="_blank" rel="noreferrer">{c.url}</a></td>
                <td className="muted small">{c.note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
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
        <table>
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>IP</th></tr></thead>
          <tbody>
            {audit.data?.map((a) => (
              <tr key={a.id}>
                <td className="mono small">{new Date(a.at).toLocaleString()}</td>
                <td>{a.actor_email}</td>
                <td><span className="pill">{a.action}</span></td>
                <td className="mono small" title={JSON.stringify(a.detail)}>{a.target_type} {a.target_id.slice(0, 8)}</td>
                <td className="mono small">{a.ip}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
