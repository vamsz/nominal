import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useState } from "react";

import { api } from "./auth";
import { toast } from "./lib";
import { Band } from "./Views";

type Step = { title: string; expected: string };
export type Procedure = { id: string; name: string; description: string; steps: Step[] };
type ExStep = Step & { result: "pass" | "fail" | "skip" | null; note: string; by: string | null; t0: number | null; t1: number | null; t0_epoch: number | null; t1_epoch: number | null };
export type Execution = { id: string; procedure: string; status: "running" | "done" | "aborted"; steps: ExStep[]; started_at: string };

const RESULT_COLOR = { pass: "#30d158", fail: "#ff453a", skip: "#8e8e93" };
const fmt = (t: number | null) => (t == null ? "—" : `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`);

export function useExecutions(runId: string | undefined, live?: boolean) {
  return useQuery({ queryKey: ["executions", runId], enabled: !!runId, queryFn: () => api<Execution[]>(`/runs/${runId}/executions`), refetchInterval: live ? 3000 : false });
}

/** Procedure steps as plot bands: run-relative seconds, or epoch seconds on live plots. */
export function stepBands(execs: Execution[] | undefined, epoch = false, now = 0): Band[] {
  return (execs ?? []).flatMap((e) => e.steps.flatMap((s, i) => {
    const a = epoch ? s.t0_epoch : s.t0;
    if (a == null) return [];
    const b = (epoch ? s.t1_epoch : s.t1) ?? (epoch ? now : a);
    return [{ t0: a, t1: b, label: `${i + 1}. ${s.title}`, color: s.result ? RESULT_COLOR[s.result] : "#64d2ff", bottom: true }];
  }));
}

/** Program tab: define reusable procedures. */
export function ProceduresTab({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["procedures", programId], queryFn: () => api<Procedure[]>(`/programs/${programId}/procedures`) });
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const create = useMutation({
    mutationFn: () => api(`/programs/${programId}/procedures`, { method: "POST", body: JSON.stringify({ name,
      steps: text.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => { const [title, ...exp] = l.split("|"); return { title: title.trim(), expected: exp.join("|").trim() }; }) }) }),
    onSuccess: () => { setName(""); setText(""); qc.invalidateQueries({ queryKey: ["procedures", programId] }); toast("Procedure saved: run it from any run or live feed"); },
    onError: (e) => toast(e.message, "err"),
  });
  const submit = (e: FormEvent) => { e.preventDefault(); create.mutate(); };
  return (
    <>
      {canWrite && (
        <section className="glass card">
          <h3>New procedure</h3>
          <form className="proc-form" onSubmit={submit}>
            <input placeholder="Name, e.g. Yard braking trial" value={name} onChange={(e) => setName(e.target.value)} required />
            <textarea rows={5} value={text} onChange={(e) => setText(e.target.value)} required
              placeholder={"One step per line: Title | expected result\nArm and idle | no warnings\nHover 30 s at 5 m | altitude ±0.5 m\nStep input roll 10° | settles < 1 s\nLand and disarm | 0 m/s"} />
            <button className="btn" disabled={create.isPending}>Save procedure</button>
          </form>
        </section>
      )}
      <section className="glass card">
        <h3>Procedures</h3>
        {!list.data?.length && <p className="muted small">No procedures yet. Each one is a checklist the test conductor runs; every step is stamped onto the data.</p>}
        {list.data?.map((p) => (
          <details key={p.id} className="proc">
            <summary><b>{p.name}</b> <span className="muted small">{p.steps.length} steps</span></summary>
            <ol className="small">{p.steps.map((s, i) => <li key={i}>{s.title}{s.expected && <span className="muted"> · {s.expected}</span>}</li>)}</ol>
          </details>
        ))}
      </section>
    </>
  );
}

/** Conduct a procedure on a run. Live: steps are stamped "now". Recorded: at the plot cursor. */
export function ProcedurePanel({ runId, programId, live, canWrite }: { runId: string; programId: string; live: boolean; canWrite: boolean }) {
  const qc = useQueryClient();
  const procs = useQuery({ queryKey: ["procedures", programId], queryFn: () => api<Procedure[]>(`/programs/${programId}/procedures`) });
  const execs = useExecutions(runId, live);
  const [pick, setPick] = useState("");
  const [cursor, setCursor] = useState<number | null>(null);
  const [note, setNote] = useState("");
  useEffect(() => {
    if (live) return;
    const on = (e: Event) => { const d = (e as CustomEvent<{ t: number; live: boolean }>).detail; if (!d.live) setCursor(d.t); };
    window.addEventListener("redline:cursor", on);
    return () => window.removeEventListener("redline:cursor", on);
  }, [live]);
  const refresh = () => { qc.invalidateQueries({ queryKey: ["executions", runId] }); qc.invalidateQueries({ queryKey: ["run", runId] }); };
  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body: object }) => api(path, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: refresh, onError: (e) => toast(e.message, "err"),
  });
  const at = live ? {} : { t_s: cursor };
  const current = execs.data?.find((e) => e.status === "running");
  const shown = current ?? execs.data?.[execs.data.length - 1];
  if (!procs.data?.length && !execs.data?.length) return null;
  const active = current ? current.steps.findIndex((s) => s.t0 == null || s.result == null) : -1;

  return (
    <section className="glass card proc-panel">
      <div className="proc-head">
        <h3>Procedure{shown ? `: ${shown.procedure}` : ""}</h3>
        {!live && current && <span className="muted small">marks at plot cursor: <span className="mono">{cursor == null ? "hover a plot" : fmt(cursor)}</span></span>}
        {canWrite && !current && (
          <div className="row">
            <select value={pick} onChange={(e) => setPick(e.target.value)} aria-label="Procedure">
              <option value="">Run a procedure…</option>
              {procs.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
            <button className="btn small" disabled={!pick} onClick={() => act.mutate({ path: `/runs/${runId}/executions`, body: { procedure_id: pick } })}>Start</button>
          </div>
        )}
        {canWrite && current && (
          <div className="row">
            <button className="btn ghost small" onClick={() => act.mutate({ path: `/executions/${current.id}/finish`, body: { status: "aborted" } })}>Abort</button>
            <button className="btn small" disabled={current.steps.some((s) => !s.result)} onClick={() => act.mutate({ path: `/executions/${current.id}/finish`, body: { status: "done" } })}>Complete</button>
          </div>
        )}
      </div>
      {shown && (
        <ol className="steps">
          {shown.steps.map((s, i) => (
            <li key={i} className={`step ${i === active ? "now" : ""} ${s.result ?? ""}`}>
              <div className="step-main">
                <span className="step-n">{i + 1}</span>
                <div><div>{s.title}</div>{s.expected && <div className="muted small">expect: {s.expected}</div>}{s.note && <div className="small">note: {s.note}</div>}</div>
              </div>
              <span className="mono small muted">{fmt(s.t0)} → {fmt(s.t1)}</span>
              {s.result && <span className={`pill small res-${s.result}`}>{s.result}</span>}
              {canWrite && current && i === active && (s.t0 == null ? (
                <button className="btn small" disabled={!live && cursor == null} onClick={() => act.mutate({ path: `/executions/${current.id}/steps/${i}/start`, body: at })}>Start step</button>
              ) : (
                <div className="row step-actions">
                  <input className="small" placeholder="note" value={note} onChange={(e) => setNote(e.target.value)} />
                  {(["pass", "fail", "skip"] as const).map((r) => (
                    <button key={r} className={`btn small res-${r}`} disabled={!live && cursor == null}
                      onClick={() => { act.mutate({ path: `/executions/${current.id}/steps/${i}/finish`, body: { ...at, result: r, note } }); setNote(""); }}>{r}</button>
                  ))}
                </div>
              ))}
            </li>
          ))}
        </ol>
      )}
      {shown && shown.status !== "running" && <p className="muted small">{shown.status === "done" ? "Completed" : "Aborted"} · {shown.steps.filter((s) => s.result === "pass").length} pass · {shown.steps.filter((s) => s.result === "fail").length} fail · {shown.steps.filter((s) => s.result === "skip").length} skip</p>}
    </section>
  );
}
