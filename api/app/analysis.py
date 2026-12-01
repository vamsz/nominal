"""Derived-channel formulas + workbook templates (program level, applied to every run automatically)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import _can_write, _deny_external, _program
from .auth import Ctx, ctx
from .db import get_db
from .formulas import FormulaError, compile_formula
from .models import Formula, Workbook
from .rangetest import _refresh_program

router = APIRouter()


class FormulaIn(BaseModel):
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^\s].*$")
    unit: str = Field("", max_length=32)
    expression: str = Field(min_length=1, max_length=1000)


class WorkbookIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    channels: list[str] = Field(min_length=1, max_length=20)


def _member(db, c, program_id):
    p, role = _program(db, c, program_id)
    _deny_external(c, role)
    return p, role


def _formula_out(f: Formula):
    return {"id": f.id, "name": f.name, "unit": f.unit, "expression": f.expression,
            "inputs": compile_formula(f.expression).inputs, "created_at": f.created_at}


@router.get("/programs/{program_id}/formulas")
def list_formulas(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    return [_formula_out(f) for f in db.scalars(select(Formula).where(Formula.program_id == p.id)
                                                 .order_by(Formula.created_at))]


@router.post("/programs/{program_id}/formulas", status_code=201)
def create_formula(program_id: uuid.UUID, body: FormulaIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, role = _member(db, c, program_id)
    _can_write(c, role)
    try:
        compile_formula(body.expression)
    except FormulaError as e:
        raise HTTPException(422, str(e)) from None
    f = Formula(org_id=c.org.id, program_id=p.id, created_by=c.user.id, **body.model_dump())
    db.add(f)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "a formula with this name already exists") from None
    c.audit(db, "formula.create", "formula", f.id, name=f.name, expression=f.expression)
    db.commit()
    _refresh_program(db, p.id)  # computed for every existing run, and for every future upload
    return _formula_out(f)


@router.delete("/formulas/{formula_id}", status_code=204)
def delete_formula(formula_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    f = db.scalar(select(Formula).where(Formula.id == formula_id, Formula.org_id == c.org.id))
    if f is None:
        raise HTTPException(404, "formula not found")
    _, role = _member(db, c, f.program_id)
    _can_write(c, role)
    db.delete(f)
    c.audit(db, "formula.delete", "formula", formula_id, name=f.name)
    db.commit()
    _refresh_program(db, f.program_id)


@router.get("/programs/{program_id}/workbooks")
def list_workbooks(program_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)
    return [{"id": w.id, "name": w.name, "channels": w.spec.get("channels", []), "created_at": w.created_at}
            for w in db.scalars(select(Workbook).where(Workbook.program_id == p.id).order_by(Workbook.name))]


@router.post("/programs/{program_id}/workbooks", status_code=201)
def create_workbook(program_id: uuid.UUID, body: WorkbookIn, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    p, _ = _member(db, c, program_id)  # any member can save a view
    w = Workbook(org_id=c.org.id, program_id=p.id, name=body.name, spec={"channels": body.channels},
                 created_by=c.user.id)
    db.add(w)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "a workbook with this name already exists") from None
    c.audit(db, "workbook.create", "workbook", w.id, name=w.name)
    db.commit()
    return {"id": w.id, "name": w.name, "channels": body.channels, "created_at": w.created_at}


@router.delete("/workbooks/{workbook_id}", status_code=204)
def delete_workbook(workbook_id: uuid.UUID, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    w = db.scalar(select(Workbook).where(Workbook.id == workbook_id, Workbook.org_id == c.org.id))
    if w is None:
        raise HTTPException(404, "workbook not found")
    _, role = _member(db, c, w.program_id)
    if w.created_by != c.user.id:  # anyone saves their own views; only writers remove someone else's
        _can_write(c, role)
    db.delete(w)
    c.audit(db, "workbook.delete", "workbook", workbook_id, name=w.name)
    db.commit()
