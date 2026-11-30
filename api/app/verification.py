"""Requirement Verification Matrix / GSQR Trial Tracker.

Every requirement (a GSQR/QR parameter: essential or desirable, with its reference and target) maps to the test
points that verify it, each test point's latest verdict, its closure sign-off, and the raw-data evidence (run +
SHA-256 of the immutable source file). Status per requirement:
  verified     every linked test point closed (closure requires a passing run)
  failed       a linked open test point fails on its latest run
  in_progress  linked test points exist, not all closed, none failing
  not_covered  no test point verifies it yet
"""

import csv
import html
import io
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import security
from .auth import Ctx, ctx
from .db import get_db
from .models import CheckResult, Requirement, Run, TestPlan, TestPoint, User
from .pipeline import verdict
from .rangetest import _member

router = APIRouter()
ORDER = {"failed": 0, "not_covered": 1, "in_progress": 2, "verified": 3}


def matrix(db: Session, program_id: uuid.UUID) -> dict:
    reqs = list(db.scalars(select(Requirement).where(Requirement.program_id == program_id).order_by(Requirement.code)))
    tps = db.execute(select(TestPoint, TestPlan.name).join(TestPlan, TestPlan.id == TestPoint.plan_id)
                     .where(TestPlan.program_id == program_id)).all()
    tp_ids = [tp.id for tp, _ in tps]
    results: dict[uuid.UUID, dict[uuid.UUID, list]] = {}
    for cr in db.scalars(select(CheckResult).where(CheckResult.test_point_id.in_(tp_ids))):
        results.setdefault(cr.test_point_id, {}).setdefault(cr.run_id, []).append(cr.passed)
    run_ids = ({rid for per in results.values() for rid in per}
               | {tp.closure_run_id for tp, _ in tps if tp.closure_run_id})
    runs = {r.id: r for r in db.scalars(select(Run).where(Run.id.in_(run_ids)))}
    users = dict(db.execute(select(User.id, User.email)).all()) if tps else {}

    def tp_out(tp: TestPoint, plan: str) -> dict:
        per = results.get(tp.id, {})
        latest = max(per, key=lambda rid: runs[rid].created_at, default=None) if per else None
        v = verdict(per[latest]) if latest else "no_data"
        ev = runs.get(tp.closure_run_id) if tp.status == "closed" else runs.get(latest) if latest else None
        return {"code": tp.code, "title": tp.title, "plan": plan, "status": tp.status, "latest_verdict": v,
                "closed_by": users.get(tp.closed_by), "closed_at": tp.closed_at, "closure_note": tp.closure_note,
                "evidence": ({"run_id": ev.id, "run": ev.name, "sha256": ev.sha256, "filename": ev.filename}
                             if ev else None)}

    rows, summary = [], {}
    for r in reqs:
        linked = [tp_out(tp, plan) for tp, plan in tps if tp.requirement_id == r.id]
        if not linked:
            status = "not_covered"
        elif all(t["status"] == "closed" for t in linked):
            status = "verified"
        elif any(t["status"] != "closed" and t["latest_verdict"] == "fail" for t in linked):
            status = "failed"
        else:
            status = "in_progress"
        rows.append({"id": r.id, "code": r.code, "title": r.title, "text": r.text, "category": r.category,
                     "reference": r.reference, "target": r.target, "status": status, "test_points": linked})
        s = summary.setdefault(r.category, {"total": 0, "verified": 0, "failed": 0, "in_progress": 0, "not_covered": 0})
        s["total"] += 1
        s[status] += 1
    rows.sort(key=lambda x: (x["category"] != "essential", ORDER[x["status"]], x["code"]))
    return {"summary": summary, "rows": rows,
            "untraced_points": [f"{tp.code} {tp.title}" for tp, _ in tps if tp.requirement_id is None]}


@router.get("/programs/{program_id}/verification")
def verification(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    return matrix(db, p.id)


@router.get("/programs/{program_id}/verification.csv")
def verification_csv(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    m = matrix(db, p.id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["requirement", "category", "reference", "target", "status", "test_point", "verdict", "closed_by",
                "evidence_run", "evidence_sha256"])
    for r in m["rows"]:
        for t in r["test_points"] or [None]:
            ev = (t or {}).get("evidence") or {}
            row_vals = [f"{r['code']} {r['title']}", r["category"], r["reference"], r["target"], r["status"],
                        f"{t['code']} {t['title']}" if t else "", (t or {}).get("latest_verdict", ""),
                        (t or {}).get("closed_by") or "", ev.get("run", ""), ev.get("sha256", "")]
            w.writerow([security.sanitize_csv_cell(x) for x in row_vals])
    c.audit(db, "verification.export", "program", p.id, format="csv")
    db.commit()
    fname = security.safe_filename(f"verification-{p.name}", "verification") + ".csv"
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"content-disposition": f'attachment; filename="{fname}"'})


@router.get("/programs/{program_id}/verification/report", response_class=HTMLResponse)
def verification_report(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Printable compliance matrix (browser → Save as PDF); every verdict traceable to a raw-file SHA-256."""
    p, _ = _member(db, c, program_id)
    m = matrix(db, p.id)
    e = html.escape
    label = {"verified": "VERIFIED", "failed": "FAILED", "in_progress": "IN PROGRESS", "not_covered": "NOT COVERED"}
    rows = []
    for r in m["rows"]:
        tps = "<br>".join(
            f"{e(t['code'])} {e(t['title'])} — {e(t['status'])}, latest {e(t['latest_verdict'])}"
            + (f", signed {e(t['closed_by'] or '')}" if t["status"] == "closed" else "")
            + (f"<br><span class=mono>{e(t['evidence']['run'])} · sha256 {t['evidence']['sha256']}</span>"
               if t["evidence"] else "") for t in r["test_points"]) or "—"
        rows.append(f"<tr class={r['status']}><td><b>{e(r['code'])}</b> {e(r['title'])}"
                    f"<br><small>{e(r['reference'])}"
                    f"</small></td><td>{e(r['category'])}</td><td>{e(r['target'])}</td><td>{tps}</td>"
                    f"<td><b>{label[r['status']]}</b></td></tr>")
    summ = " · ".join(f"{k}: {v['verified']}/{v['total']} verified, {v['failed']} failed"
                      for k, v in m["summary"].items())
    c.audit(db, "verification.report", "program", p.id)
    db.commit()
    return f"""<!doctype html><meta charset=utf-8><title>Verification matrix · {e(p.name)}</title>
<style>body{{font:12px system-ui,sans-serif;margin:24px;color:#111}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #bbb;padding:6px;vertical-align:top;text-align:left}}th{{background:#eee}}
.mono{{font:10px ui-monospace,monospace;color:#555}}.verified td:last-child{{color:#0a7d1c}}
.failed td:last-child{{color:#b3261e}}.in_progress td:last-child,.not_covered td:last-child{{color:#8a6100}}</style>
<h1>Requirement verification matrix</h1><p><b>{e(p.name)}</b> · generated {datetime.now(UTC):%Y-%m-%d %H:%M UTC}
 by {e(c.user.email)}<br>{e(summ)}</p>
<table><tr><th>Requirement</th><th>Category</th><th>Target</th><th>Verified by (test point · evidence)</th>
<th>Status</th></tr>{''.join(rows)}</table>
<p class=mono>Evidence hashes are SHA-256 of the immutable raw files as uploaded;
re-hash the archived file to verify.</p>"""
