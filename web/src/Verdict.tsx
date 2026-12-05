import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "./auth";
import { toast } from "./lib";

export type VerdictInfo = { verdict: "fault" | "normal"; by?: string; note?: string; at?: string; run?: string };

/** ✓ Real fault / ✗ Normal on one automatic finding. The engine learns from it at once: look-alikes on this asset's
 * other runs are relabelled, and every later run is judged with it. */
export function VerdictButtons({ runId, fid, verdict, known }: {
  runId: string; fid: string; verdict?: VerdictInfo | null; known?: VerdictInfo | null;
}) {
  const qc = useQueryClient();
  const give = useMutation({
    mutationFn: (v: { verdict: "fault" | "normal"; note: string }) =>
      api<{ other_runs_updated: number }>(`/runs/${runId}/health/verdict`, { method: "POST", body: JSON.stringify({ fid, ...v }) }),
    onSuccess: (r, v) => {
      toast(`${v.verdict === "fault" ? "Confirmed as a fault and added to findings" : "Learned as normal"}` +
        (r.other_runs_updated ? `, ${r.other_runs_updated} other run${r.other_runs_updated > 1 ? "s" : ""} updated` : ""));
      qc.invalidateQueries({ queryKey: ["analyst-problems"] });
      qc.invalidateQueries({ queryKey: ["health"] });
    },
    onError: (e) => toast(e.message, "err"),
  });
  if (verdict) {
    return <span className={`pill small ${verdict.verdict === "fault" ? "badge-warn" : "badge-ok"}`}
      title={verdict.note || undefined}>{verdict.verdict === "fault" ? "✓ fault" : "✗ normal"} · {verdict.by}</span>;
  }
  const ask = (v: "fault" | "normal") => {
    const note = prompt(v === "fault" ? "What was it? (optional, shown next time it happens)" : "Why is this normal? (optional)");
    if (note !== null) give.mutate({ verdict: v, note });
  };
  return (
    <span className="verdict">
      {known && <span className="pill small badge-sec" title={known.note || undefined}>learned from {known.run}</span>}
      <button className="btn ghost small" disabled={give.isPending} onClick={(e) => { e.stopPropagation(); ask("fault"); }}
        title="This is a real problem: record it, and flag it critical whenever it happens again">✓ Real fault</button>
      <button className="btn ghost small" disabled={give.isPending} onClick={(e) => { e.stopPropagation(); ask("normal"); }}
        title="This is normal for this asset: stop flagging it">✗ Normal</button>
    </span>
  );
}
