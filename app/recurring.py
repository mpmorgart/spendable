"""Recurring business income and expenses: posting due dates and listing what's coming up."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import budget
from .models import BusinessEntry, BusinessRecurring

FREQUENCIES = {k: v for k, v in budget.BILL_FREQUENCIES.items() if k != "once"}
MAX_POST = 500       # per schedule per run, so a typo like the year 1975 can't flood the books


def due_dates(r: BusinessRecurring, start: dt.date, end: dt.date) -> list[dt.date]:
    """Dates on r's schedule in [start, end], within its start/end dates, minus skipped ones."""
    start = max(start, r.start_date)
    if r.end_date:
        end = min(end, r.end_date)
    skipped = r.skipped
    return [d for d in budget.occurrences(r.frequency, r.start_date, start, end) if d not in skipped]


def post_due(db: Session, business_id: int, today: dt.date) -> int:
    """Add an entry for every due date up to today that hasn't been posted. Safe to call often."""
    n = 0
    for r in db.scalars(select(BusinessRecurring).where(BusinessRecurring.business_id == business_id)):
        if not r.active:
            continue
        frm = r.posted_through + dt.timedelta(days=1) if r.posted_through else r.start_date
        if frm > today:
            continue
        for d in due_dates(r, frm, today)[:MAX_POST]:
            db.add(entry_for(r, d))
            n += 1
        r.posted_through = today
    return n


def entry_for(r: BusinessRecurring, d: dt.date) -> BusinessEntry:
    income = r.kind == "income"
    status = (r.status or "paid") if income else None
    return BusinessEntry(business_id=r.business_id, kind=r.kind, date=d, amount=r.amount,
                         description=r.description, party=r.party, tax_line=None if income else r.tax_line,
                         status=status, paid_on=d if status == "paid" else None, notes=r.notes,
                         recurring_id=r.id, created_by=r.created_by)


def upcoming(items: list[BusinessRecurring], today: dt.date, days: int = 30) -> list[tuple[dt.date, BusinessRecurring]]:
    """Due dates after today and within `days`, soonest first."""
    end = today + dt.timedelta(days=days)
    out = [(d, r) for r in items if r.active for d in due_dates(r, today + dt.timedelta(days=1), end)]
    return sorted(out, key=lambda x: (x[0], x[1].description.lower()))


def next_date(r: BusinessRecurring, today: dt.date) -> dt.date | None:
    if not r.active:
        return None
    dates = due_dates(r, today + dt.timedelta(days=1), today + dt.timedelta(days=800))
    return dates[0] if dates else None
