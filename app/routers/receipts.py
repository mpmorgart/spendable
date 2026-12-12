"""Viewing and removing receipt files."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Receipt
from ..receipts import INLINE_TYPES
from ..security import Ledger, audit, csrf_protect, ledger_read, ledger_write
from ..web import redirect

router = APIRouter()


def _owned(db: Session, ledger: Ledger, receipt_id: int) -> Receipt:
    r = db.get(Receipt, receipt_id)
    if r is None or r.owner_id != ledger.owner_id:
        raise HTTPException(404)
    return r


@router.get("/receipts/{receipt_id}")
def view(receipt_id: int, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    r = _owned(db, ledger, receipt_id)
    disposition = "inline" if r.content_type in INLINE_TYPES else "attachment"
    return Response(r.data, media_type=r.content_type, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(r.filename)}",
        # Served files never run anything, even if a browser is talked into rendering one.
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox",
        "Cache-Control": "private, no-store",
    })


@router.post("/receipts/{receipt_id}/delete", dependencies=[Depends(csrf_protect)])
def delete(receipt_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
    r = _owned(db, ledger, receipt_id)
    txn = r.transaction_id
    db.delete(r)
    audit(db, "receipts.deleted", request, actor=ledger.auth.user,
          target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"transaction={txn}")
    db.commit()
    return redirect(f"/transactions/{txn}/edit", "Receipt removed.")
