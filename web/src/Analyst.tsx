import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api } from "./auth";
import { useRoute } from "./lib";

type Trace = { tool: string; args: Record<string, unknown>; ok: boolean; preview: string };
type Reply = { reply: string; trace: Trace[]; run_ids: string[]; model: string };
type Turn = { role: "user" | "assistant"; content: string; trace?: Trace[]; run_ids?: string[] };

const SUGGEST_RUN = ["Summarize this run: anything abnormal?", "Did any limit check fail? Where?", "What are the dominant vibration frequencies on the gyro?"];
const SUGGEST_LIVE = ["What changed in the last minute?", "Is anything abnormal on this feed right now?", "Which channels stopped reporting?"];
const SUGGEST_ANY = ["Which runs failed checks?", "Compare the last two runs on altitude", "Show the battery voltage trend across runs"];

/** Slide-over AI analyst. Runs on the site's local model; every tool call is done as the signed-in user. */
export function Analyst() {
  const [open, setOpen] = useState(false);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const route = useRoute();
  const runId = route[0] === "runs" || route[0] === "live" ? route[1] : undefined;
  const programId = route[0] === "programs" ? route[1] : undefined;
  const status = useQuery({ queryKey: ["analyst-status"], enabled: open, queryFn: () => api<{ online: boolean; model: string | null; reason: string | null }>("/analyst/status"), refetchInterval: open ? 30000 : false });
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth" }); }, [turns]); // braces: never return the Promise

  const ask = useMutation({
    mutationFn: (history: Turn[]) => api<Reply>("/analyst/chat", { method: "POST", body: JSON.stringify({
      messages: history.map(({ role, content }) => ({ role, content })), run_id: runId ?? null, program_id: programId ?? null }) }),
    onSuccess: (r) => setTurns((t) => [...t, { role: "assistant", content: r.reply || "(no answer)", trace: r.trace, run_ids: r.run_ids }]),
    onError: (e) => setTurns((t) => [...t, { role: "assistant", content: `⚠ ${e.message}` }]),
  });
  const send = (text: string) => {
    if (!text.trim() || ask.isPending) return;
    const history = [...turns, { role: "user" as const, content: text.trim() }];
    setTurns(history); setInput(""); ask.mutate(history);
  };
  const sendRef = useRef(send);
  sendRef.current = send;
  useEffect(() => { // the top bar's Ask AI button opens / closes the panel
    const toggle = () => setOpen((o) => !o);
    window.addEventListener("redline:ai", toggle);
    return () => window.removeEventListener("redline:ai", toggle);
  }, []);
  useEffect(() => { // other screens can hand the analyst a question ("Ask AI what changed")
    const onAsk = (e: Event) => { setOpen(true); sendRef.current((e as CustomEvent<string>).detail); };
    window.addEventListener("redline:ask", onAsk);
    return () => window.removeEventListener("redline:ask", onAsk);
  }, []);

  return (
    <>
      {open && (
        <aside className="glass analyst">
          <div className="analyst-head">
            <div><b>AI Analyst</b> <span className="muted small">{status.data?.online ? `local · ${status.data.model}` : "offline"}</span></div>
            <div className="row">
              {turns.length > 0 && <button className="btn ghost small" onClick={() => setTurns([])}>New</button>}
              <button className="btn ghost small" onClick={() => setOpen(false)}>✕</button>
            </div>
          </div>
          {status.data && !status.data.online && <div className="notice small" style={{ padding: "8px 12px" }}>Model offline: {status.data.reason}</div>}
          <div className="analyst-body">
            {turns.length === 0 && (
              <div className="muted small">
                <p>Ask about your test data in plain language. Answers come from your data via tools, computed on this site's local model. Nothing leaves your network.</p>
                <p>{runId ? "Context: this run." : programId ? "Context: this program." : "Context: all programs you can access."}</p>
                {(route[0] === "live" && runId ? SUGGEST_LIVE : runId ? SUGGEST_RUN : SUGGEST_ANY).map((s) => <button key={s} className="suggest" onClick={() => send(s)}>{s}</button>)}
              </div>
            )}
            {turns.map((t, i) => (
              <div key={i} className={`turn ${t.role}`}>
                <div className="turn-text">{t.content}</div>
                {t.trace && t.trace.length > 0 && (
                  <details className="trace small"><summary>{t.trace.length} tool call{t.trace.length > 1 ? "s" : ""}: {t.trace.map((x) => x.tool).join(", ")}</summary>
                    {t.trace.map((x, j) => <div key={j} className="mono"><span className={x.ok ? "ok" : "error"}>{x.ok ? "✓" : "✗"}</span> {x.tool}({JSON.stringify(x.args)})<div className="muted">{x.preview}</div></div>)}
                  </details>
                )}
                {t.run_ids && t.run_ids.length > 0 && <div className="small run-links">{t.run_ids.map((r, i) => <a key={r} href={`#/runs/${r}`} className="tag">open run {t.run_ids!.length > 1 ? i + 1 : ""}</a>)}</div>}
              </div>
            ))}
            {ask.isPending && <div className="turn assistant muted small">Analyzing your data…</div>}
            <div ref={end} />
          </div>
          <form className="analyst-input" onSubmit={(e) => { e.preventDefault(); send(input); }}>
            <input value={input} onChange={(e) => setInput(e.target.value)} placeholder="e.g. What was the max vertical speed?" maxLength={4000} />
            <button className="btn primary" disabled={ask.isPending}>Ask</button>
          </form>
        </aside>
      )}
    </>
  );
}
