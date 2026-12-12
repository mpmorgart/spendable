"""Spending trends."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import charts, trends
from ..db import get_db
from ..models import Category, Transaction
from ..security import Ledger, ledger_read
from ..web import render
from .finance import user_today

router = APIRouter()


@router.get("/trends")
def trends_page(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today = user_today(ledger)
    cats = list(db.scalars(select(Category).where(Category.owner_id == ledger.owner_id)))
    txns = list(db.scalars(select(Transaction).where(Transaction.owner_id == ledger.owner_id)))
    t = trends.spending_trends(txns, {c.id: c.name for c in cats}, charts.color_map([c.id for c in cats]), today)
    return render(request, "finance/trends.html", {"t": t, "today": today, "has_data": any(m.total for m in t.months)})
