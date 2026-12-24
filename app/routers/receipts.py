"""Viewing and removing receipt files, and reading a new receipt photo to fill in a form."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import receipt_scan, receipts
from ..db import get_db
from ..models import Receipt
from ..permissions import FINANCE_READ
from ..receipts import INLINE_TYPES
from ..security import Auth, Ledger, RateLimiter, audit, csrf_protect, ledger_read, ledger_write, require
from ..web import FormError, redirect
from .business import today_for

router = APIRouter()
scan_limiter = RateLimiter(limit=20, window_seconds=600)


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


@router.post("/receipts/scan", dependencies=[Depends(csrf_protect)])
async def scan(request: Request, auth: Auth = Depends(require(FINANCE_READ))):
    """Read a receipt photo and suggest the amount, date and store. Nothing is saved:
    the photo is attached to the expense only when the form itself is saved."""
    def fail(msg: str, status: int = 400) -> JSONResponse:
        return JSONResponse({"error": msg}, status_code=status, headers={"Cache-Control": "no-store"})

    if not scan_limiter.hit(f"scan:{auth.user.id}"):
        return fail("That's a lot of scans. Wait a few minutes, or fill it in by hand.", 429)
    form = await request.form()
    upload = form.get("receipt")
    if upload is None or isinstance(upload, str):
        return fail("Take or choose a photo of the receipt.")
    try:
        data, ctype, _ = receipts.validate(upload)
    except FormError as exc:
        return fail(str(exc))
    if ctype not in ("image/jpeg", "image/png", "image/webp"):
        return fail("Only a photo can be read (not a PDF or HEIC file). It's still attached if you save.")
    try:
        found = await run_in_threadpool(receipt_scan.scan, data, today_for(auth))
    except receipt_scan.ScanError as exc:
        return fail(str(exc))
    return JSONResponse({
        "amount": f"{found['amount']:.2f}" if found["amount"] is not None else None,
        "date": found["date"].isoformat() if found["date"] else None,
        "vendor": found["vendor"],
        "found": any(v is not None for v in found.values()),
    }, headers={"Cache-Control": "no-store"})
