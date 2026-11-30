"""AI Analyst: a local LLM (OpenAI-compatible: Ollama / vLLM / llama.cpp) with tool calls on our own API.

Air-gapped by design: LLM_URL points at a model server on the same network; nothing leaves the site.
Every tool runs as the asking user (same Ctx → same org scoping, membership, roles), so the model can only see
what the user could see in the UI.
"""

import json
import os
import urllib.error
import urllib.request
import uuid

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import storage
from .access import _run
from .auth import Ctx, ctx
from .db import get_db
from .models import Channel

router = APIRouter()
LLM_URL = os.environ.get("LLM_URL", "")  # e.g. http://localhost:11434/v1
LLM_MODEL = os.environ.get("LLM_MODEL", "llama3.1:8b")
MAX_STEPS = 6

SYSTEM = """You are REDline Analyst, an expert test engineer for defense hardware (drones, rocket motors, vehicles).
You answer questions about the user's test data by calling tools. Rules:
- Always use tools to get facts; never invent runs, channels, numbers, or units.
- Channel names are exact strings like "vehicle_local_position.z" or "MotorStatus.Thrust";
  find them with search or get_run.
- Quote numbers with units and say which run they came from. Times are seconds from run start.
- Be concise: short bullets, engineer-to-engineer. If data is missing, say what is missing.
- Answer the user's question directly. Never describe or summarize the raw JSON structure of tool results.
- Vehicle hardware/firmware is in get_run "info" (ver_hw = hardware); vehicle-logged messages are in "events"."""


def _fn(name, desc, props, required=()):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": list(required)}}}


S = {"type": "string"}
N = {"type": "number"}
TOOLS = [
    _fn("search", "Find programs, runs, channels and assets by text.", {"query": S}, ["query"]),
    _fn("list_programs", "List programs the user can access.", {}),
    _fn("list_runs", "List runs in a program (newest first).", {"program_id": S}, ["program_id"]),
    _fn("get_run", "Run details and its channel catalog (name, unit, min, max, mean).", {"run_id": S}, ["run_id"]),
    _fn("channel_stats", "Exact stats of one channel over all samples. Omit t0/t1 for the whole run.",
        {"run_id": S, "channel": S, "t0": N, "t1": N}, ["run_id", "channel"]),
    _fn("compare_runs", "Compare one channel between two runs (stats side by side).",
        {"run_a": S, "run_b": S, "channel": S}, ["run_a", "run_b", "channel"]),
    _fn("compute_psd", "PSD of a channel: dominant frequencies (Hz) and RMS. Omit t0/t1 for the whole run.",
        {"run_id": S, "channel": S, "t0": N, "t1": N}, ["run_id", "channel"]),
    _fn("detect_anomalies", "What changed: every channel whose recent median moved ≥3 robust σ from its baseline, "
        "or that stopped reporting. at_s = end of the recent window (s from run start; omit = latest data, use for "
        "live feeds). Windows: baseline_s before recent_s.",
        {"run_id": S, "at_s": N, "baseline_s": N, "recent_s": N}, ["run_id"]),
    _fn("fleet_trend", "Per-run min/mean/max of a channel across runs, optionally for one asset.",
        {"channel": S, "asset_id": S}, ["channel"]),
    _fn("runs_with_failed_checks", "Every recent run (all programs you can read) that has failed limit checks, "
        "with which test points failed, how, and when. Use for 'which runs failed?' questions.", {}),
    _fn("run_checks", "Pass/fail results of test-plan limit checks on a run.", {"run_id": S}, ["run_id"]),
    _fn("test_plan_status", "Test plans of a program with closure progress and verdicts.",
        {"program_id": S}, ["program_id"]),
]


# ---------- tool implementations (reuse the API's own functions → same access control) ----------

def _num(x):
    """Local models often send numbers as strings ("0") or empty strings."""
    if x is None or (isinstance(x, str) and x.strip().lower() in ("", "null", "none", "nan", "undefined")):
        return None
    return float(x)


def _samples(db, c, run_id, channel, t0=None, t1=None):
    t0, t1 = _num(t0), _num(t1)
    if t0 is not None and t1 is not None and t1 <= t0:
        t0 = t1 = None  # models often send 0/0 meaning "no window" → whole run
    r, _ = _run(db, c, uuid.UUID(str(run_id)))
    ch = db.scalar(select(Channel).where(Channel.run_id == r.id, Channel.name == channel))
    if ch is None:
        raise ValueError(f"channel {channel!r} not in run {r.name}")
    t, v = storage.fetch_channel(r.id, ch.id)
    ts = (t - r.t_start_ns) / 1e9
    m = np.ones(len(ts), bool)
    if t0 is not None:
        m &= ts >= t0
    if t1 is not None:
        m &= ts <= t1
    if not m.any():  # tell the model where the data actually is, so it can retry sensibly
        raise ValueError(f"no samples of {channel} between {t0} and {t1} s; this channel has data from "
                         f"{ts[0]:.2f} to {ts[-1]:.2f} s (omit t0/t1 for the whole run)")
    return r, ch, ts[m], v[m]


def _stats(r, ch, ts, v):
    i, j = int(np.argmin(v)), int(np.argmax(v))
    return {"run": r.name, "run_id": str(r.id), "channel": ch.name, "unit": ch.unit, "samples": int(len(v)),
            "t_range_s": [round(float(ts[0]), 3), round(float(ts[-1]), 3)], "min": float(v[i]),
            "t_min_s": round(float(ts[i]), 3), "max": float(v[j]), "t_max_s": round(float(ts[j]), 3),
            "mean": float(v.mean()), "std": float(v.std()), "first": float(v[0]), "last": float(v[-1])}


def psd(ts: np.ndarray, v: np.ndarray, nseg: int = 1024) -> dict:
    """Welch PSD (Hann, 50% overlap) on a uniform resample of the signal. Pure numpy."""
    dt = float(np.median(np.diff(ts)))
    if dt <= 0 or len(v) < 16:
        raise ValueError("not enough samples for a spectrum")
    tu = np.arange(ts[0], ts[-1], dt)
    x = np.interp(tu, ts, v)
    x = x - x.mean()
    n = min(nseg, len(x))
    win = np.hanning(n)
    segs = [x[i:i + n] * win for i in range(0, len(x) - n + 1, n // 2)]
    p = np.mean([np.abs(np.fft.rfft(s)) ** 2 for s in segs], axis=0) / (win ** 2).sum() / (1 / dt)
    f = np.fft.rfftfreq(n, dt)
    p[0] = 0
    peaks = [k for k in range(1, len(p) - 1) if p[k] >= p[k - 1] and p[k] >= p[k + 1]]
    top = sorted(peaks, key=lambda k: p[k], reverse=True)[:5]
    return {"sample_rate_hz": round(1 / dt, 3), "resolution_hz": round(float(f[1]), 4), "rms": float(x.std()),
            "peaks_hz": [{"hz": round(float(f[k]), 3), "power": float(p[k])} for k in top]}


def run_tool(name: str, args: dict, c: Ctx, db: Session):
    from . import main, rangetest  # lazy: main imports this module

    if name == "search":
        return main.search(args["query"][:100], c, db)
    if name == "list_programs":
        return [{"id": str(p["id"]), "name": p["name"]} for p in main.list_programs(c, db)]
    if name == "list_runs":
        return [{k: r[k] for k in ("id", "name", "status", "format", "duration_s", "tags", "created_at")}
                for r in main.list_runs(uuid.UUID(args["program_id"]), c, db)][:30]
    if name == "get_run":
        r = main.get_run(uuid.UUID(args["run_id"]), c, db)
        chans = [{k: ch[k] for k in ("name", "unit", "v_min", "v_max", "v_mean")} for ch in r["channels"]]
        return {**{k: r[k] for k in ("id", "name", "status", "format", "duration_s", "tags", "notes", "info",
                                     "started_at_utc")}, "events": r["events"][:40],
                "channels_total": len(chans), "channels_first_40": chans[:40],
                "hint": "use search or channel_stats for channels not listed"}
    if name == "channel_stats":
        return _stats(*_samples(db, c, args["run_id"], args["channel"], args.get("t0"), args.get("t1")))
    if name == "compare_runs":
        a = _stats(*_samples(db, c, args["run_a"], args["channel"]))
        b = _stats(*_samples(db, c, args["run_b"], args["channel"]))
        return {"a": a, "b": b, "delta_max": b["max"] - a["max"], "delta_mean": b["mean"] - a["mean"]}
    if name == "compute_psd":
        r, ch, ts, v = _samples(db, c, args["run_id"], args["channel"], args.get("t0"), args.get("t1"))
        return {"run": r.name, "channel": ch.name, "unit": ch.unit, **psd(ts, v)}
    if name == "detect_anomalies":
        from . import watch
        r, _ = _run(db, c, uuid.UUID(args["run_id"]))
        return watch.scan_run_id(db, r.id, _num(args.get("at_s")), base_s=_num(args.get("baseline_s")) or 60,
                                 recent_s=_num(args.get("recent_s")) or 15)
    if name == "fleet_trend":
        aid = uuid.UUID(args["asset_id"]) if args.get("asset_id") else None
        return main.fleet_trend(args["channel"], aid, c, db)
    if name == "runs_with_failed_checks":
        out = []
        for r in main.recent_runs(200, c, db):
            if not r["checks_failed"]:
                continue
            fails = [x for x in rangetest.run_checks(r["id"], c, db) if x["passed"] is False]
            out.append({"run_id": str(r["id"]), "run": r["name"], "program": r["program_name"],
                        "failed": r["checks_failed"], "of": r["checks_total"],
                        "failures": [{"test_point": f["test_point"], "channel": f["limit"]["channel"],
                                      "detail": f["detail"], "t0_s": f["t0"]} for f in fails][:5]})
        return out or {"result": "no run has failed checks"}
    if name == "run_checks":
        return [{k: x[k] for k in ("plan", "test_point", "test_point_title", "limit", "passed", "detail", "t0", "t1")}
                for x in rangetest.run_checks(uuid.UUID(args["run_id"]), c, db)]
    if name == "test_plan_status":
        plans = rangetest.list_plans(uuid.UUID(args["program_id"]), c, db)
        out = []
        for p in plans:
            d = rangetest.get_plan(p["id"], c, db)
            latest = d["runs"][0]["id"] if d["runs"] else None
            out.append({"plan": p["name"], "summary": d["summary"], "points": [
                {"code": tp["code"], "title": tp["title"], "status": tp["status"],
                 "latest_verdict": tp["verdicts"].get(str(latest)) if latest else None} for tp in d["points"]]})
        return out
    raise ValueError(f"unknown tool {name}")


# ---------- chat loop ----------

class Msg(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=8000)


class ChatIn(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=40)
    program_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None


def _llm(messages: list[dict], tools: list[dict]) -> dict:
    body = json.dumps({"model": LLM_MODEL, "messages": messages, "tools": tools, "temperature": 0.1}).encode()
    req = urllib.request.Request(f"{LLM_URL.rstrip('/')}/chat/completions", data=body,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)["choices"][0]["message"]


def _jsonable(x):
    return json.loads(json.dumps(x, default=str))


@router.get("/analyst/status")
def analyst_status(c: Ctx = Depends(ctx)):
    if not LLM_URL:
        return {"online": False, "model": None, "reason": "LLM_URL not configured"}
    try:
        with urllib.request.urlopen(f"{LLM_URL.rstrip('/')}/models", timeout=3) as r:
            models = [m["id"] for m in json.load(r).get("data", [])]
        return {"online": LLM_MODEL in models, "model": LLM_MODEL,
                "reason": None if LLM_MODEL in models else f"model {LLM_MODEL} not loaded (have: {models})"}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"online": False, "model": LLM_MODEL, "reason": f"model server unreachable: {e}"}


@router.post("/analyst/chat")
def chat(body: ChatIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    if not LLM_URL:
        raise HTTPException(503, "AI Analyst is offline: set LLM_URL to a local model server")
    context = []
    if body.run_id:
        r, _ = _run(db, c, body.run_id)
        context.append(f"The user is looking at run {r.name!r} (run_id {r.id}, program_id {r.program_id}).")
    elif body.program_id:
        context.append(f"The user is looking at program_id {body.program_id}.")
    messages = [{"role": "system", "content": SYSTEM + ("\n" + " ".join(context) if context else "")},
                *[m.model_dump() for m in body.messages]]
    trace, run_ids = [], []
    for _ in range(MAX_STEPS):
        try:
            msg = _llm(messages, TOOLS)
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise HTTPException(503, f"AI Analyst model server unreachable: {e}") from None
        calls = msg.get("tool_calls") or _calls_in_text(msg.get("content") or "")
        if not calls:
            break
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for call in calls:
            name = call["function"]["name"]
            try:
                raw = call["function"].get("arguments") or "{}"
                args = json.loads(raw) if isinstance(raw, str) else raw
                result = _jsonable(run_tool(name, args, c, db))
                ok = True
            except (HTTPException, ValueError, KeyError, TypeError) as e:
                result, ok, args = {"error": getattr(e, "detail", None) or str(e)}, False, locals().get("args", {})
            text = json.dumps(result)
            run_ids += [rid for rid in _find_run_ids(result) if rid not in run_ids]
            trace.append({"tool": name, "args": args, "ok": ok, "preview": text[:300]})
            messages.append({"role": "tool", "tool_call_id": call.get("id", name), "name": name,
                             "content": text[:6000]})
    else:
        msg = {"content": "I needed too many steps to answer that. Try a more specific question."}
    question = body.messages[-1].content
    c.audit(db, "analyst.query", "analyst", "", question=question[:500], tools=[t["tool"] for t in trace])
    db.commit()
    return {"reply": msg.get("content") or "", "trace": trace, "run_ids": run_ids[:5], "model": LLM_MODEL}


def _find_run_ids(x, out=None):
    out = [] if out is None else out
    if isinstance(x, dict):
        for k, v in x.items():
            if k in ("run_id", "run_a", "run_b") and isinstance(v, str):
                out.append(v)
            _find_run_ids(v, out)
    elif isinstance(x, list):
        for v in x:
            _find_run_ids(v, out)
    return out


TOOL_NAMES = {t["function"]["name"] for t in TOOLS}


def _calls_in_text(content: str) -> list[dict]:
    """Some local models (e.g. Llama 3.1) emit a tool call as JSON text instead of a structured call. Accept it."""
    text = content.strip().strip("`")
    text = text[text.find("{"):] if "{" in text else ""
    try:
        obj, _ = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return []
    if not isinstance(obj, dict) or obj.get("name") not in TOOL_NAMES:
        return []
    args = obj.get("parameters", obj.get("arguments", {}))
    return [{"id": "text-call", "function": {"name": obj["name"], "arguments": json.dumps(args)}}]
