import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";

import { api } from "./auth";
import { ago, toast } from "./lib";
import { openAuthed } from "./Verification";
import { PanelFrame } from "./Workbook";

type Row = { type: "1553" | "429"; name: string; unit?: string; rt?: number; tr?: string; sa?: number; word?: number; label?: string;
  sdi?: number; lsb?: number; msb?: number; encoding: string; scale?: number; offset?: number; range?: number };
type Icd = { id: string; name: string; rows: Row[]; created_at: string };

const where = (r: Row) => r.type === "1553"
  ? `RT${r.rt} ${r.tr} SA${r.sa} · word ${r.word}${r.lsb != null || r.msb != null ? ` · bits ${r.lsb ?? 0}–${r.msb ?? 15}` : ""}`
  : `label ${r.label}${r.sdi != null ? ` · SDI ${r.sdi}` : ""}${r.encoding === "bnr" ? ` · BNR ±${r.range}` : ` · bits ${r.lsb ?? 11}–${r.msb ?? 29}`}`;

function RowsTable({ rows }: { rows: Row[] }) {
  return (
    <div className="table-wrap"><table>
      <thead><tr><th>Bus</th><th>Parameter</th><th>Unit</th><th>Where on the bus</th><th>Encoding</th><th className="right">× scale</th><th className="right">+ offset</th></tr></thead>
      <tbody>{rows.map((r, i) => (
        <tr key={i}><td className="mono small">{r.type === "1553" ? "MIL-STD-1553" : "ARINC 429"}</td><td>{r.name}</td><td className="small">{r.unit}</td>
          <td className="mono small">{where(r)}</td><td className="small">{r.encoding}</td>
          <td className="mono small right">{r.scale ?? 1}</td><td className="mono small right">{r.offset ?? 0}</td></tr>))}
      </tbody></table></div>
  );
}

/** Avionics bus ICDs: how 1553 words / ARINC 429 labels in this program's Chapter 10 files become engineering values. */
export function IcdsTab({ programId, canWrite }: { programId: string; canWrite: boolean }) {
  const qc = useQueryClient();
  const icds = useQuery({ queryKey: ["icds", programId], queryFn: () => api<{ standard_429: Row[]; icds: Icd[] }>(`/programs/${programId}/icds`) });
  const [open, setOpen] = useState<string | null>(null);
  const up = useMutation({
    mutationFn: (fd: FormData) => api<Icd>(`/programs/${programId}/icds`, { method: "POST", body: fd }),
    onSuccess: (i) => { qc.invalidateQueries({ queryKey: ["icds", programId] }); toast(`${i.name}: ${i.rows.length} parameters. To apply it, open a Chapter 10 run → Details → Re-parse.`); },
    onError: (e) => toast(e.message, "err"),
  });
  const del = useMutation({
    mutationFn: (id: string) => api(`/programs/${programId}/icds/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["icds", programId] }),
  });
  const submit = (e: FormEvent<HTMLFormElement>) => { e.preventDefault(); up.mutate(new FormData(e.currentTarget)); e.currentTarget.reset(); };

  return (
    <>
      <p className="muted small" style={{ margin: "0 0 10px" }}>
        IRIG 106 Chapter 10 files keep every 1553 data word and every ARINC 429 label as raw channels. An ICD names and scales them;
        429 values are used only while their SSM reads “normal operation”.
      </p>
      {canWrite && (
        <PanelFrame title="Import ICD" actions={<button className="btn ghost small" onClick={() => openAuthed("/icd-template.csv", "icd-template.csv")}>Download CSV template</button>}>
          <form className="row" style={{ padding: 12, gap: 8 }} onSubmit={submit}>
            <input name="name" placeholder="ICD name, e.g. Mission computer bus A rev C" required maxLength={200} aria-label="ICD name" />
            <input name="file" type="file" accept=".csv" required aria-label="ICD CSV" />
            <button className="btn primary small" disabled={up.isPending}>Import</button>
          </form>
        </PanelFrame>
      )}
      <PanelFrame title="Program ICDs">
        <div className="table-wrap"><table>
          <tbody>
            {icds.data?.icds.map((i) => (
              <tr key={i.id} className="clickable" onClick={() => setOpen(open === i.id ? null : i.id)}>
                <td><b>{i.name}</b>{open === i.id && <div onClick={(e) => e.stopPropagation()}><RowsTable rows={i.rows} /></div>}</td>
                <td className="small muted" style={{ width: 140 }}>{i.rows.length} parameters</td>
                <td className="small muted right" style={{ width: 110 }}>{ago(i.created_at)}</td>
                {canWrite && <td style={{ width: 70 }}><button className="btn ghost small" onClick={(e) => { e.stopPropagation(); if (confirm(`Delete ${i.name}?`)) del.mutate(i.id); }}>Delete</button></td>}
              </tr>))}
            {icds.data?.icds.length === 0 && <tr><td className="muted small">No program ICDs yet: 1553 words arrive raw until one is imported.</td></tr>}
          </tbody>
        </table></div>
      </PanelFrame>
      <PanelFrame title="Built in: ARINC 429 standard labels (ARINC 429 Part 1)">
        {icds.data && <RowsTable rows={icds.data.standard_429} />}
      </PanelFrame>
    </>
  );
}
