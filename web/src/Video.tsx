import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChangeEvent, useEffect, useRef, useState } from "react";

import { api } from "./auth";
import { toast } from "./lib";
import { PanelFrame } from "./Workbook";

export type Vid = { index: number; filename: string; size: number; sha256: string; offset_s: number; source: string; url: string };

export const useVideos = (runId: string) =>
  useQuery({ queryKey: ["videos", runId], queryFn: () => api<Vid[]>(`/runs/${runId}/videos`), staleTime: 30 * 60_000 });

/** Nominal "Video player": frames follow the workbook time cursor (timeline scrub, plot hover, playback).
 * offset_s = run time of the video's first frame, so video time = cursor - offset. */
export function VideoPanel({ runId, v, cursor, canWrite, controls }: { runId: string; v: Vid; cursor: number; canWrite: boolean; controls?: boolean }) {
  const el = useRef<HTMLVideoElement>(null);
  const playing = useRef(false);
  const [outside, setOutside] = useState(false);
  const [off, setOff] = useState(String(v.offset_s));
  const qc = useQueryClient();
  useEffect(() => { setOff(String(v.offset_s)); }, [v.offset_s]);

  const seek = (t: number) => { // run time → frame; while playing only correct real drift (no stutter)
    const vid = el.current;
    if (!vid) return;
    const vt = t - v.offset_s;
    const dur = vid.duration || Infinity;
    setOutside(vt < 0 || vt > dur);
    if (vt < 0 || vt > dur) { if (!vid.paused) vid.pause(); return; }
    if (playing.current) {
      if (vid.paused) void vid.play().catch(() => {});
      if (Math.abs(vid.currentTime - vt) > 0.35) vid.currentTime = vt;
    } else if (Math.abs(vid.currentTime - vt) > 0.02) vid.currentTime = vt;
  };
  useEffect(() => { seek(cursor); }, [cursor, v.offset_s]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const onCursor = (e: Event) => { const d = (e as CustomEvent<{ t: number; live: boolean }>).detail; if (!d.live && !playing.current) seek(d.t); };
    const onPlay = (e: Event) => {
      const d = (e as CustomEvent<{ playing: boolean; speed: number }>).detail;
      playing.current = d.playing;
      const vid = el.current;
      if (!vid) return;
      vid.playbackRate = d.speed;
      if (d.playing) seek(cursor); else vid.pause();
    };
    window.addEventListener("redline:cursor", onCursor);
    window.addEventListener("redline:play", onPlay);
    return () => { window.removeEventListener("redline:cursor", onCursor); window.removeEventListener("redline:play", onPlay); };
  }); // re-bound each render so seek() sees the current offset

  const save = useMutation({
    mutationFn: (o: number) => api(`/runs/${runId}/videos/${v.index}`, { method: "PATCH", body: JSON.stringify({ offset_s: o }) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["videos", runId] }); toast("Video offset saved"); },
    onError: (e) => toast(e.message, "err"),
  });
  const commit = () => { const o = Number(off); if (Number.isFinite(o) && o !== v.offset_s) save.mutate(o); };

  return (
    <PanelFrame title="Video player" className="video-panel" actions={<>
      <span className="muted small mono" title={v.source}>{v.filename}</span>
      {canWrite
        ? <label className="small muted video-off">offset <input type="number" step="0.01" value={off} aria-label="Video offset (s)"
            onChange={(e) => setOff(e.target.value)} onBlur={commit} onKeyDown={(e) => { if (e.key === "Enter") commit(); }} /> s</label>
        : <span className="small muted">offset {v.offset_s} s</span>}
    </>}>
      <div className="video-wrap">
        <video ref={el} src={`/api${v.url}`} preload="auto" muted playsInline controls={controls} onLoadedMetadata={() => seek(cursor)} />
        {outside && !controls && <div className="video-outside">No video at this time · video covers {v.offset_s.toFixed(2)} s onward</div>}
      </div>
    </PanelFrame>
  );
}

/** Details tab: list videos, attach a range / onboard camera video (MP4 / WebM) with its offset. */
export function VideoAttach({ runId, canWrite, cursor }: { runId: string; canWrite: boolean; cursor: number }) {
  const vids = useVideos(runId);
  const qc = useQueryClient();
  const [off, setOff] = useState("0");
  const up = useMutation({
    mutationFn: (f: File) => {
      const fd = new FormData();
      fd.append("file", f);
      fd.append("offset_s", off || "0");
      return api<Vid>(`/runs/${runId}/videos`, { method: "POST", body: fd });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["videos", runId] }); toast("Video attached: it plays on the Overview tab"); },
    onError: (e) => toast(e.message, "err"),
  });
  return (
    <section className="glass card">
      <div className="section-head"><h3>Videos</h3><span className="muted small">{vids.data?.length ?? 0} on this run</span></div>
      {vids.data?.map((v) => <div key={v.index} className="small"><span className="mono">{v.filename}</span> · offset {v.offset_s} s · {v.source}</div>)}
      {canWrite && (
        <div className="row" style={{ marginTop: 8, gap: 8, alignItems: "center" }}>
          <label className="small muted">first frame at run time <input type="number" step="0.01" value={off} onChange={(e) => setOff(e.target.value)} style={{ width: 90 }} /> s</label>
          <button className="btn ghost small" onClick={() => setOff(cursor.toFixed(2))}>Use cursor</button>
          <label className="btn small">{up.isPending ? "Uploading…" : "Attach video"}
            <input type="file" accept=".mp4,.m4v,.mov,.webm,video/*" hidden aria-label="Attach video"
              onChange={(e: ChangeEvent<HTMLInputElement>) => { const f = e.target.files?.[0]; if (f) up.mutate(f); e.target.value = ""; }} /></label>
        </div>
      )}
    </section>
  );
}
