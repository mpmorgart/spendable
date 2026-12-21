"""Recurring business income and expenses: list, add, edit, skip a date, pause and delete."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import budget
from .. import business as bz
from .. import recurring as rc
from ..db import get_db
from ..models import BusinessRecurring
from ..permissions import FINANCE_READ
from ..security import Auth, audit, csrf_protect, require
from ..web import FormError, clean_text, parse_date, parse_money, redirect, render
from .business import LINE_CHOICES, Access, _access, _ctx, _writable, nice_date, parties, today_for

router = APIRouter()
read_auth = require(FINANCE_READ)
KINDS = {"income": "Income", "expense": "Expense"}


def _owned(db: Session, acc: Access, rid: int) -> BusinessRecurring:
    r = db.get(BusinessRecurring, rid)
    if r is None or r.business_id != acc.id:
        raise HTTPException(404)
    return r


def _values(form) -> dict[str, Any]:
    kind = str(form.get("kind", ""))
    if kind not in KINDS:
        raise FormError("Choose income or expense.")
    v: dict[str, Any] = {"kind": kind}
    v["amount"] = parse_money(str(form.get("amount", "")), "Amount")
    if v["amount"] <= 0:
        raise FormError("Amount must be more than zero.")
    v["description"] = clean_text(str(form.get("description", "")), "Description", max_len=120)
    v["party"] = clean_text(str(form.get("party", "")), "Client" if kind == "income" else "Vendor",
                            required=False, max_len=80)
    freq = str(form.get("frequency", ""))
    if freq not in rc.FREQUENCIES:
        raise FormError("Choose how often it repeats.")
    v["frequency"] = freq
    v["start_date"] = parse_date(str(form.get("start_date", "")), "First date")
    raw_end = str(form.get("end_date", "")).strip()
    v["end_date"] = parse_date(raw_end, "End date") if raw_end else None
    if v["end_date"] and v["end_date"] < v["start_date"]:
        raise FormError("The end date is before the first date.")
    v["notes"] = clean_text(str(form.get("notes", "")), "Notes", required=False, max_len=1000)
    v["tax_line"], v["status"] = None, None
    if kind == "expense":
        line = str(form.get("tax_line", ""))
        if line not in LINE_CHOICES:
            raise FormError("Choose the Schedule C line this expense goes on.")
        v["tax_line"] = line
    else:
        status = str(form.get("status", "paid"))
        if status not in ("paid", "pending"):
            raise FormError("Choose whether it's added as paid or waiting.")
        v["status"] = status
    return v


def _form_ctx(acc: Access, db: Session, r: BusinessRecurring | None, values: dict | None = None,
              errors: list[str] | None = None, kind: str = "expense") -> dict:
    today = today_for(acc.auth)
    if values is None:
        if r:
            values = {k: getattr(r, k) for k in ("kind", "amount", "description", "party", "frequency", "start_date",
                                                 "end_date", "tax_line", "status", "notes")}
        else:
            values = {"kind": kind if kind in KINDS else "expense", "frequency": "monthly", "start_date": today,
                      "status": "paid"}
    return _ctx(acc, db, "recurring", rec=r, values=values, errors=errors or [], kinds=KINDS,
                frequencies=rc.FREQUENCIES, lines=LINE_CHOICES, parties=parties(db, acc.id))


@router.get("/business/{business_id:int}/recurring")
def recurring_list(business_id: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    today = today_for(auth)
    items = list(db.scalars(select(BusinessRecurring).where(BusinessRecurring.business_id == acc.id)))
    rows = []
    for r in sorted(items, key=lambda r: (not r.active, r.kind != "income", r.description.lower())):
        nxt = rc.next_date(r, today)
        rows.append({"r": r, "next": nxt, "next_label": nice_date(nxt, today) if nxt else None,
                     "freq": rc.FREQUENCIES.get(r.frequency, r.frequency),
                     "line": LINE_CHOICES.get(r.tax_line or "", "")})
    monthly = {k: sum((budget.monthly_equivalent(r.amount, r.frequency) for r in items
                       if r.active and r.kind == k and not (r.end_date and r.end_date < today)), Decimal(0))
               for k in KINDS}
    return render(request, "business/recurring.html", _ctx(
        acc, db, "recurring", rows=rows, monthly=monthly, coming=rc.upcoming(items, today),
        kinds=bz.KINDS))


@router.get("/business/{business_id:int}/recurring/new")
def recurring_new(business_id: int, request: Request, kind: str = "expense", auth: Auth = Depends(read_auth),
                  db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    return render(request, "business/recurring_form.html", _form_ctx(acc, db, None, kind=kind))


@router.post("/business/{business_id:int}/recurring/new", dependencies=[Depends(csrf_protect)])
async def recurring_create(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                           db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    form = await request.form()
    try:
        values = _values(form)
    except FormError as exc:
        vals = {k: v for k, v in form.items() if isinstance(v, str)}
        return render(request, "business/recurring_form.html", _form_ctx(acc, db, None, vals, [str(exc)]), 400)
    r = BusinessRecurring(business_id=acc.id, created_by=auth.user.id, active=True, **values)
    db.add(r)
    db.flush()
    posted = rc.post_due(db, acc.id, today_for(auth))
    audit(db, "business_recurring.created", request, actor=auth.user, detail=f"business={acc.id} id={r.id}")
    db.commit()
    msg = "Recurring entry added." + (f" {posted} past date{'s' if posted != 1 else ''} added to your books."
                                      if posted else "")
    return redirect(f"/business/{acc.id}/recurring", msg)


@router.get("/business/{business_id:int}/recurring/{rid:int}/edit")
def recurring_edit(business_id: int, rid: int, request: Request, auth: Auth = Depends(read_auth),
                   db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    return render(request, "business/recurring_form.html", _form_ctx(acc, db, _owned(db, acc, rid)))


@router.post("/business/{business_id:int}/recurring/{rid:int}/edit", dependencies=[Depends(csrf_protect)])
async def recurring_update(business_id: int, rid: int, request: Request, auth: Auth = Depends(read_auth),
                           db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    r = _owned(db, acc, rid)
    form = await request.form()
    try:
        values = _values(form)
    except FormError as exc:
        vals = {k: v for k, v in form.items() if isinstance(v, str)}
        return render(request, "business/recurring_form.html", _form_ctx(acc, db, r, vals, [str(exc)]), 400)
    for k, v in values.items():
        setattr(r, k, v)
    audit(db, "business_recurring.updated", request, actor=auth.user, detail=f"business={acc.id} id={r.id}")
    db.commit()
    return redirect(f"/business/{acc.id}/recurring", "Saved. Changes apply to dates not added yet.")


@router.post("/business/{business_id:int}/recurring/{rid:int}/skip", dependencies=[Depends(csrf_protect)])
async def recurring_skip(business_id: int, rid: int, request: Request, auth: Auth = Depends(read_auth),
                         db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    r = _owned(db, acc, rid)
    form = await request.form()
    try:
        d = parse_date(str(form.get("date", "")), "Date")
    except FormError as exc:
        raise HTTPException(400) from exc
    skipped = r.skipped
    if d in skipped:
        skipped.discard(d)
        msg = f"{d.strftime('%b %-d')} will be added again."
    else:
        skipped.add(d)
        msg = f"Skipping {d.strftime('%b %-d')}."
    today = today_for(auth)
    r.skip_dates = ",".join(sorted(x.isoformat() for x in skipped if x > today - dt.timedelta(days=400))) or None
    db.commit()
    return redirect(f"/business/{acc.id}/recurring", msg)


@router.post("/business/{business_id:int}/recurring/{rid:int}/pause", dependencies=[Depends(csrf_protect)])
def recurring_pause(business_id: int, rid: int, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    r = _owned(db, acc, rid)
    r.active = not r.active
    if r.active:
        r.posted_through = today_for(auth)    # dates while paused aren't filled in
    db.commit()
    return redirect(f"/business/{acc.id}/recurring", "Resumed." if r.active else "Paused. Nothing is added until you resume.")


@router.post("/business/{business_id:int}/recurring/{rid:int}/delete", dependencies=[Depends(csrf_protect)])
def recurring_delete(business_id: int, rid: int, request: Request, auth: Auth = Depends(read_auth),
                     db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    r = _owned(db, acc, rid)
    db.delete(r)
    audit(db, "business_recurring.deleted", request, actor=auth.user, detail=f"business={acc.id} id={rid}")
    db.commit()
    return redirect(f"/business/{acc.id}/recurring", "Deleted. Entries already added stay in your books.")
