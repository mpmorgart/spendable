"""Tax-time exports: Schedule C summary, business expense and full transaction CSVs, receipts ZIP."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from .. import taxreport
from ..db import get_db
from ..models import Bill, Category, Occurrence, Receipt, Transaction
from ..security import Ledger, audit, ledger_read
from ..web import render
from .finance import user_today

router = APIRouter()


def _groups(txns: list[Transaction]) -> dict[int, list[int]]:
    """Transaction id -> ids of every part of its split (receipts are shared by all parts)."""
    by_group: dict[int, list[int]] = {}
    for t in txns:
        if t.split_group:
            by_group.setdefault(t.split_group, []).append(t.id)
    return {t.id: by_group.get(t.split_group, [t.id]) if t.split_group else [t.id] for t in txns}


def _load(db: Session, ledger: Ledger, year: int):
    if not 1900 <= year <= 2200:
        raise HTTPException(404)
    oid = ledger.owner_id
    txns = list(db.scalars(select(Transaction).where(Transaction.owner_id == oid)))
    cats = {c.id: c.name for c in db.scalars(select(Category).where(Category.owner_id == oid))}
    bills = list(db.scalars(select(Bill).where(Bill.owner_id == oid)))
    occs = list(db.scalars(select(Occurrence).where(Occurrence.owner_id == oid)))
    groups = _groups(txns)
    receipt_txn = list(db.execute(select(Receipt.id, Receipt.transaction_id).where(Receipt.owner_id == oid)))
    counts: dict[int, int] = {}
    for _, tid in receipt_txn:
        for part in groups.get(tid, [tid]):
            counts[part] = counts.get(part, 0) + 1
    report = taxreport.build(year, txns, bills, occs, cats, counts)
    return report, txns, cats, groups


def _download(request: Request, db: Session, ledger: Ledger, body: bytes, filename: str, media: str,
              what: str) -> Response:
    audit(db, "export.download", request, actor=ledger.auth.user, detail=what)
    db.commit()
    return Response(body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


@router.get("/tax")
def tax_page(request: Request, year: int | None = None, ledger: Ledger = Depends(ledger_read),
             db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today = user_today(ledger)
    year = year or today.year
    report, *_ = _load(db, ledger, year)
    return render(request, "finance/tax.html", {"r": report, "today": today})


@router.get("/tax/{year}/print")
def tax_print(request: Request, year: int, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    report, *_ = _load(db, ledger, year)
    audit(db, "export.print", request, actor=ledger.auth.user, detail=f"Schedule C summary {year}")
    db.commit()
    return render(request, "finance/tax_print.html", {"r": report, "today": user_today(ledger),
                                                      "owner": ledger.owner})


@router.get("/tax/{year}/schedule-c.csv")
def schedule_c_csv(request: Request, year: int, ledger: Ledger = Depends(ledger_read),
                   db: Session = Depends(get_db)):
    report, *_ = _load(db, ledger, year)
    return _download(request, db, ledger, taxreport.schedule_c_csv(report), f"schedule-c-{year}.csv",
                     "text/csv; charset=utf-8", f"Schedule C summary {year}")


@router.get("/tax/{year}/business.csv")
def business_csv(request: Request, year: int, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    report, *_ = _load(db, ledger, year)
    return _download(request, db, ledger, taxreport.business_csv(report), f"business-expenses-{year}.csv",
                     "text/csv; charset=utf-8", f"Business expenses {year}")


@router.get("/tax/{year}/receipts.zip")
def receipts_zip(request: Request, year: int, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    report, _, _, groups = _load(db, ledger, year)
    wanted = {i.ref_id for i in report.items if i.source == "Expense" and i.receipts}
    rows = db.scalars(select(Receipt).options(undefer(Receipt.data)).where(Receipt.owner_id == ledger.owner_id))
    pairs = [(rc, groups.get(rc.transaction_id, [rc.transaction_id])) for rc in rows
             if wanted.intersection(groups.get(rc.transaction_id, [rc.transaction_id]))]
    return _download(request, db, ledger, taxreport.receipts_zip(report, pairs), f"receipts-{year}.zip",
                     "application/zip", f"Receipts {year} ({len(pairs)})")


@router.get("/transactions.csv")
def transactions_csv(request: Request, year: int | None = None, ledger: Ledger = Depends(ledger_read),
                     db: Session = Depends(get_db)):
    _, txns, cats, _ = _load(db, ledger, year or user_today(ledger).year)
    if year:
        txns = [t for t in txns if t.date and t.date.year == year]
    name = f"expenses-{year}.csv" if year else "expenses-all.csv"
    return _download(request, db, ledger, taxreport.transactions_csv(txns, cats), name,
                     "text/csv; charset=utf-8", f"Expenses {year or 'all years'}")
