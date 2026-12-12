"""Marking scheduled items as done: bills and debt payments paid, paychecks received.

Each record matches one scheduled occurrence (kind, item id, due date). The due
date must really be on the item's schedule, and the item must belong to the
ledger being edited, so a forged form cannot attach records to other data.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import budget
from ..db import get_db
from ..models import Bill, Debt, Occurrence, Paycheck
from ..security import Ledger, audit, csrf_protect, ledger_write
from ..web import FormError, clean_text, parse_date, parse_money, redirect, render
from .finance import nice_date, user_today

router = APIRouter()

KINDS = {"income": Paycheck, "bill": Bill, "debt": Debt}
NEXT_PAGES = ("/", "/plan", "/paychecks", "/bills", "/debts")
LABELS = {
    "income": ("Paycheck received", "Amount received", "Date received", "Received"),
    "bill": ("Bill paid", "Amount paid", "Date paid", "Paid"),
    "debt": ("Payment made", "Amount paid", "Date paid", "Paid"),
}


def _target(db: Session, ledger: Ledger, kind: str, ref_id: str, due: str):
    """Validate (kind, item, due date) and return (item, due_date, scheduled_amount)."""
    model = KINDS.get(kind)
    try:
        item_id = int(ref_id)
        due_date = dt.date.fromisoformat(due)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400) from exc
    item = db.get(model, item_id) if model else None
    if item is None or item.owner_id != ledger.owner_id:
        raise HTTPException(404)
    if kind == "income":
        schedule = budget.occurrences(item.frequency, item.start_date, due_date, due_date, item.second_day)
        data = budget.load_ledger(db, ledger.owner_id)
        scheduled = data.paycheck_estimate(item) if item.variable else budget.money(item.amount)
    elif kind == "bill":
        schedule = budget.occurrences(item.frequency, item.next_due, due_date, due_date)
        scheduled = budget.money(item.amount)
    else:
        schedule = budget.occurrences("monthly", item.next_due, due_date, due_date)
        scheduled = min(budget.money(item.min_payment + (item.extra_payment or 0)), budget.money(item.balance))
    if due_date not in schedule:
        raise HTTPException(404)
    return item, due_date, scheduled


def _existing(db: Session, ledger: Ledger, kind: str, item_id: int, due: dt.date) -> Occurrence | None:
    # kind and due_date are encrypted, so match them in Python, never in SQL.
    for occ in db.scalars(select(Occurrence).where(Occurrence.owner_id == ledger.owner_id,
                                                   Occurrence.ref_id == item_id)):
        if occ.kind == kind and occ.due_date == due:
            return occ
    return None


def _apply_debt(debt: Debt, occ: Occurrence) -> None:
    """Lower the balance by the principal part of a payment (payment minus a month's interest)."""
    interest = budget.money(Decimal(debt.balance) * Decimal(debt.apr) / 100 / 12)
    principal = max(min(budget.money(occ.amount) - interest, budget.money(debt.balance)), Decimal(0))
    occ.principal = principal
    debt.balance = budget.money(debt.balance - principal)


def _undo_debt(debt: Debt, occ: Occurrence) -> None:
    if occ.principal:
        debt.balance = budget.money(debt.balance + occ.principal)


def _next(form) -> str:
    nxt = form.get("next")
    return nxt if nxt in NEXT_PAGES else "/"


@router.post("/done/toggle", dependencies=[Depends(csrf_protect)])
async def toggle(request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
    """One tap: mark at the scheduled amount, or un-mark."""
    form = await request.form()
    kind = form.get("kind", "")
    item, due, scheduled = _target(db, ledger, kind, form.get("ref", ""), form.get("due", ""))
    occ = _existing(db, ledger, kind, item.id, due)
    if occ is not None:
        if kind == "debt":
            _undo_debt(item, occ)
        db.delete(occ)
        msg = f"{item.name} marked as not {LABELS[kind][3].lower()}."
        action = "undone"
    else:
        occ = Occurrence(owner_id=ledger.owner_id, kind=kind, ref_id=item.id, due_date=due,
                         amount=scheduled, done_on=user_today(ledger))
        if kind == "debt":
            _apply_debt(item, occ)
        db.add(occ)
        msg = f"{item.name} marked {LABELS[kind][3].lower()}."
        action = "done"
    audit(db, f"occurrence.{action}", request, actor=ledger.auth.user,
          target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"{kind} id={item.id} due={due}")
    db.commit()
    return redirect(_next(form), msg)


def _form(request, item, kind, due, scheduled, occ, ledger, values=None, errors=None, nxt="/"):
    title, amount_label, date_label, _ = LABELS[kind]
    today = user_today(ledger)
    values = values or {
        "amount": f"{(occ.amount if occ else scheduled):.2f}",
        "done_on": (occ.done_on if occ else min(today, max(due, today - dt.timedelta(days=60)))).isoformat(),
        "note": (occ.note or "") if occ else "",
    }
    return render(request, "finance/occurrence.html", {
        "item": item, "kind": kind, "due": due, "due_label": nice_date(due, today), "scheduled": scheduled,
        "occ": occ, "values": values, "errors": errors or [], "next": nxt,
        "title": title, "amount_label": amount_label, "date_label": date_label,
    }, 400 if errors else 200)


@router.get("/done")
def edit(request: Request, kind: str = "", ref: str = "", due: str = "", next: str = "/",  # noqa: A002
         ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    item, due_date, scheduled = _target(db, ledger, kind, ref, due)
    occ = _existing(db, ledger, kind, item.id, due_date)
    return _form(request, item, kind, due_date, scheduled, occ, ledger, nxt=next if next in NEXT_PAGES else "/")


@router.post("/done", dependencies=[Depends(csrf_protect)])
async def save(request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    form = await request.form()
    kind = form.get("kind", "")
    item, due, scheduled = _target(db, ledger, kind, form.get("ref", ""), form.get("due", ""))
    occ = _existing(db, ledger, kind, item.id, due)
    try:
        amount = parse_money(form.get("amount", ""), LABELS[kind][1])
        done_on = parse_date(form.get("done_on", ""), LABELS[kind][2])
        note = clean_text(form.get("note", ""), "Note", max_len=200) if form.get("note", "").strip() else None
    except FormError as exc:
        return _form(request, item, kind, due, scheduled, occ, ledger, values=dict(form), errors=[str(exc)],
                     nxt=_next(form))
    if occ is None:
        occ = Occurrence(owner_id=ledger.owner_id, kind=kind, ref_id=item.id, due_date=due)
        db.add(occ)
    elif kind == "debt":
        _undo_debt(item, occ)
    occ.amount, occ.done_on, occ.note = amount, done_on, note
    if kind == "debt":
        _apply_debt(item, occ)
    audit(db, "occurrence.saved", request, actor=ledger.auth.user,
          target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"{kind} id={item.id} due={due}")
    db.commit()
    return redirect(_next(form), f"{item.name} marked {LABELS[kind][3].lower()} (${budget.money(amount):,.2f}).")


def delete_for(db: Session, owner_id: int, kind: str, item_id: int) -> None:
    """Remove the records of an item that is being deleted."""
    for occ in db.scalars(select(Occurrence).where(Occurrence.owner_id == owner_id, Occurrence.ref_id == item_id)):
        if occ.kind == kind:
            db.delete(occ)
