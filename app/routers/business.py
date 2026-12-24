"""Business section: separate books for each business, its brand, sharing and tax exports.

Access is per business: the owner, plus anyone the owner shared that business
with. Sharing personal finances never grants access to a business.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from .. import business as bz
from .. import charts, receipts, recurring, tax, taxreport
from ..crypto import email_index
from ..db import get_db
from ..models import (
    Business,
    BusinessEntry,
    BusinessReceipt,
    BusinessRecurring,
    BusinessShare,
    Receipt,
    Transaction,
    User,
)
from ..permissions import FINANCE_READ, FINANCE_SHARE, FINANCE_WRITE
from ..receipts import INLINE_TYPES
from ..security import Auth, audit, csrf_protect, require
from ..web import FormError, clean_text, parse_date, parse_money, redirect, render

router = APIRouter()

read_auth = require(FINANCE_READ)

LINE_CHOICES: dict[str, str] = {ln.key: ln.label for ln in tax.LINES}


def today_for(auth: Auth) -> dt.date:
    try:
        return dt.datetime.now(ZoneInfo(auth.user.timezone or "UTC")).date()
    except Exception:  # noqa: BLE001
        return dt.date.today()


# --------------------------------------------------------------------------
# Access
# --------------------------------------------------------------------------
@dataclass
class Access:
    business: Business
    auth: Auth
    can_write: bool
    is_owner: bool
    owner: User

    @property
    def id(self) -> int:
        return self.business.id


def _access(db: Session, auth: Auth, business_id: int) -> Access:
    b = db.get(Business, business_id)
    if b is None:
        raise HTTPException(404)
    user = auth.user
    owner = db.get(User, b.owner_id)
    if owner is None:
        raise HTTPException(404)
    if b.owner_id == user.id:
        acc = Access(b, auth, user.can(FINANCE_WRITE), True, owner)
    else:
        share = db.scalar(select(BusinessShare).where(BusinessShare.business_id == b.id,
                                                      BusinessShare.grantee_id == user.id))
        # Same answer whether the business doesn't exist or isn't shared with you.
        if share is None or not owner.is_active:
            raise HTTPException(404)
        acc = Access(b, auth, share.level == "edit" and user.can(FINANCE_WRITE), False, owner)
    # Recurring entries due by today are posted whenever the business is opened (and daily by the scheduler).
    if recurring.post_due(db, b.id, today_for(auth)):
        db.commit()
    return acc


def _writable(acc: Access) -> Access:
    if not acc.can_write:
        raise HTTPException(403, detail="You have view-only access to this business.")
    return acc


def _owner_only(acc: Access) -> Access:
    if not acc.is_owner or not acc.auth.user.can(FINANCE_WRITE):
        raise HTTPException(403, detail="Only the owner can change this business's settings.")
    return acc


def visible_businesses(db: Session, user: User) -> tuple[list[Business], list[tuple[Business, BusinessShare]]]:
    own = sorted(db.scalars(select(Business).where(Business.owner_id == user.id)), key=lambda b: b.name.lower())
    shared = []
    for s in db.scalars(select(BusinessShare).where(BusinessShare.grantee_id == user.id)):
        b = db.get(Business, s.business_id)
        owner = db.get(User, b.owner_id) if b else None
        if b and owner and owner.is_active:
            shared.append((b, s))
    shared.sort(key=lambda bs: bs[0].name.lower())
    return own, shared


def _entries(db: Session, business_id: int) -> list[BusinessEntry]:
    return list(db.scalars(select(BusinessEntry).where(BusinessEntry.business_id == business_id)))


def _ctx(acc: Access, db: Session, tab: str, **extra) -> dict[str, Any]:
    own, shared = visible_businesses(db, acc.auth.user)
    others = [b for b in own if b.active and b.id != acc.id] + [b for b, _ in shared if b.id != acc.id]
    return {"biz": acc.business, "acc": acc, "tab": tab, "others": others,
            "brand_v": brand_version(db, acc.auth.user), "today": today_for(acc.auth), **extra}


def nice_date(d: dt.date, today: dt.date) -> str:
    return d.strftime("%a, %b %-d" if d.year == today.year else "%b %-d, %Y")


# --------------------------------------------------------------------------
# Brand assets: theme stylesheet, per-card colors, logo
# --------------------------------------------------------------------------
CSS_HEADERS = {"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"}


@router.get("/business/brands.css")
def brands_css(auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    """Brand color for each business this user can see, for cards, badges and the switcher."""
    own, shared = visible_businesses(db, auth.user)
    out = []
    for b in own + [b for b, _ in shared]:
        p = bz.palette(b.color)
        out.append(f".brand-{b.id} {{ --brand: {p.base}; --brand-text: {p.btn_text}; --brand-ink: {p.accent}; }}")
        out.append(f"@media (prefers-color-scheme: dark) {{ .brand-{b.id} {{ --brand: {p.btn_dark}; "
                   f"--brand-text: {p.btn_text_dark}; --brand-ink: {p.accent_dark}; }} }}")
    out += [f".preset-{h[1:]} {{ background: {h}; }}" for h in bz.PRESETS]
    return Response("\n".join(out) + "\n", media_type="text/css", headers=CSS_HEADERS)


@router.get("/business/{business_id:int}/theme.css")
def theme_css(business_id: int, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    return Response(bz.theme_css(acc.business.color), media_type="text/css", headers=CSS_HEADERS)


@router.get("/business/{business_id:int}/logo")
def logo(business_id: int, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    b = db.scalar(select(Business).options(undefer(Business.logo)).where(Business.id == acc.id))
    if not b or not b.logo or b.logo_type not in bz.LOGO_TYPES:
        raise HTTPException(404)
    return Response(b.logo, media_type=b.logo_type, headers={
        "Content-Disposition": "inline",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, max-age=86400",  # the URL carries the logo version
        "X-Content-Type-Options": "nosniff",
    })


# --------------------------------------------------------------------------
# All businesses
# --------------------------------------------------------------------------
@router.get("/quick/business-expense")
def quick_expense(auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    """Home Screen shortcut: straight to a new business expense when there's only one place for it."""
    own, shared = visible_businesses(db, auth.user)
    if not own and not shared:
        return redirect("/business/new")
    writable = [a for a in (_access(db, auth, b.id) for b in [b for b in own if b.active] + [b for b, _ in shared])
                if a.can_write]
    if len(writable) == 1:
        return redirect(f"/business/{writable[0].id}/entries/new?kind=expense")
    return redirect("/business")


@router.get("/business")
def index(request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    today = today_for(auth)
    own, shared = visible_businesses(db, auth.user)
    cards = []
    for b in [b for b in own if b.active] + [b for b, _ in shared]:
        s = bz.summarize(_entries(db, b.id), today)
        share = next((sh for bb, sh in shared if bb.id == b.id), None)
        cards.append({"b": b, "s": s, "share": share,
                      "owner": db.get(User, b.owner_id).display_name if share else None})
    total = bz.combine(c["s"] for c in cards)
    personal = _personal_business_count(db, auth.user.id)
    return render(request, "business/index.html", {
        "cards": cards, "archived": [b for b in own if not b.active], "total": total, "today": today,
        "brand_v": brand_version(db, auth.user), "can_create": auth.user.can(FINANCE_WRITE),
        "personal_count": personal, "owns_active": any(b.active for b in own),
    })


def _personal_business_count(db: Session, user_id: int) -> int:
    return sum(1 for t in db.scalars(select(Transaction).where(Transaction.owner_id == user_id)) if t.tax_line)


# --------------------------------------------------------------------------
# Create and settings
# --------------------------------------------------------------------------
def _brand_form(form, b: Business | None) -> dict:
    name = clean_text(form.get("name", ""), "Business name", max_len=80)
    short = clean_text(form.get("short_name", ""), "Short name", required=False, max_len=24)
    color = form.get("color_custom") if form.get("color") == "custom" else form.get("color")
    return {"name": name, "short_name": short, "color": bz.clean_color(str(color or ""))}


def _apply_logo(b: Business, form) -> None:
    if form.get("remove_logo") == "on":
        b.logo, b.logo_type = None, None
        b.logo_version = (b.logo_version or 0) + 1
    upload = form.get("logo")
    if upload is not None and not isinstance(upload, str) and upload.filename:
        data, ctype = bz.validate_logo(upload)
        b.logo, b.logo_type = data, ctype
        b.logo_version = (b.logo_version or 0) + 1


def _settings_ctx(acc: Access | None, db: Session, auth: Auth, values: dict | None = None,
                  errors: list[str] | None = None) -> dict:
    b = acc.business if acc else None
    values = values or ({"name": b.name, "short_name": b.short_name or "", "color": b.color} if b
                        else {"name": "", "short_name": "", "color": bz.DEFAULT_COLOR})
    shares = []
    if acc:
        shares = list(db.scalars(select(BusinessShare).where(BusinessShare.business_id == b.id)))
    ctx = {"values": values, "errors": errors or [], "presets": bz.PRESETS, "shares": shares,
           "can_share": auth.user.can(FINANCE_SHARE), "today": today_for(auth)}
    if acc:
        ctx = _ctx(acc, db, "settings", **ctx)
    else:
        ctx["brand_v"] = brand_version(db, auth.user)
    return ctx


@router.get("/business/new")
def new_business(request: Request, auth: Auth = Depends(require(FINANCE_READ, FINANCE_WRITE)),
                 db: Session = Depends(get_db)):
    return render(request, "business/settings.html", _settings_ctx(None, db, auth))


@router.post("/business/new", dependencies=[Depends(csrf_protect)])
async def create_business(request: Request, auth: Auth = Depends(require(FINANCE_READ, FINANCE_WRITE)),
                          db: Session = Depends(get_db)):
    form = await request.form()
    try:
        values = _brand_form(form, None)
        b = Business(owner_id=auth.user.id, active=True, logo_version=0, **values)
        _apply_logo(b, form)
    except FormError as exc:
        return render(request, "business/settings.html",
                      _settings_ctx(None, db, auth, {k: form.get(k, "") for k in ("name", "short_name", "color")},
                                    [str(exc)]), 400)
    db.add(b)
    db.flush()
    audit(db, "business.created", request, actor=auth.user, detail=f"id={b.id}")
    db.commit()
    return redirect(f"/business/{b.id}", f"{b.name} added.")


@router.get("/business/{business_id:int}/settings")
def settings_page(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                  db: Session = Depends(get_db)):
    acc = _owner_only(_access(db, auth, business_id))
    return render(request, "business/settings.html", _settings_ctx(acc, db, auth))


@router.post("/business/{business_id:int}/settings", dependencies=[Depends(csrf_protect)])
async def save_settings(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                        db: Session = Depends(get_db)):
    acc = _owner_only(_access(db, auth, business_id))
    form = await request.form()
    b = acc.business
    try:
        values = _brand_form(form, b)
        for k, v in values.items():
            setattr(b, k, v)
        b.active = form.get("archived") != "on"
        _apply_logo(b, form)
    except FormError as exc:
        db.rollback()
        acc = _access(db, auth, business_id)
        return render(request, "business/settings.html",
                      _settings_ctx(acc, db, auth, {k: form.get(k, "") for k in ("name", "short_name", "color")},
                                    [str(exc)]), 400)
    audit(db, "business.updated", request, actor=auth.user, detail=f"id={b.id}")
    db.commit()
    return redirect(f"/business/{b.id}/settings", "Business saved.")


@router.post("/business/{business_id:int}/delete", dependencies=[Depends(csrf_protect)])
async def delete_business(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                          db: Session = Depends(get_db)):
    acc = _owner_only(_access(db, auth, business_id))
    form = await request.form()
    if (form.get("confirm_name") or "").strip().lower() != acc.business.name.strip().lower():
        return redirect(f"/business/{acc.id}/settings",
                        "Type the business name exactly to delete it.", "error")
    name = acc.business.name
    for model in (BusinessReceipt, BusinessEntry, BusinessShare):
        for row in db.scalars(select(model).where(model.business_id == acc.id)):
            db.delete(row)
    db.flush()
    db.delete(acc.business)
    audit(db, "business.deleted", request, actor=auth.user, detail=f"id={business_id}")
    db.commit()
    return redirect("/business", f"{name} and all of its records were deleted.")


@router.post("/business/{business_id:int}/shares", dependencies=[Depends(csrf_protect)])
async def add_share(business_id: int, request: Request, auth: Auth = Depends(require(FINANCE_READ, FINANCE_SHARE)),
                    db: Session = Depends(get_db)):
    acc = _owner_only(_access(db, auth, business_id))
    form = await request.form()
    level = form.get("level", "view")
    if level not in ("view", "edit"):
        raise HTTPException(400)
    email = str(form.get("email", "")).strip().lower()
    target = db.scalar(select(User).where(User.email_bidx == email_index(email))) if email else None
    if not target or target.id == auth.user.id or not target.is_active:
        return redirect(f"/business/{acc.id}/settings",
                        "Could not share with that address. Check it belongs to another active user.", "error")
    share = db.scalar(select(BusinessShare).where(BusinessShare.business_id == acc.id,
                                                  BusinessShare.grantee_id == target.id))
    if share:
        share.level = level
    else:
        db.add(BusinessShare(business_id=acc.id, grantee_id=target.id, level=level))
    audit(db, "business.share.granted", request, actor=auth.user, target_user_id=target.id,
          detail=f"business={acc.id} {level}")
    db.commit()
    return redirect(f"/business/{acc.id}/settings", "Access granted.")


@router.post("/business/{business_id:int}/shares/{share_id}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_share(business_id: int, share_id: int, request: Request, auth: Auth = Depends(read_auth),
                 db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    share = db.get(BusinessShare, share_id)
    # The owner can remove anyone; someone it was shared with can remove themselves.
    if not share or share.business_id != acc.id or not (acc.is_owner or share.grantee_id == auth.user.id):
        raise HTTPException(404)
    audit(db, "business.share.revoked", request, actor=auth.user, target_user_id=share.grantee_id,
          detail=f"business={acc.id}")
    db.delete(share)
    db.commit()
    if acc.is_owner:
        return redirect(f"/business/{acc.id}/settings", "Access removed.")
    return redirect("/business", "You no longer have access to that business.")


# --------------------------------------------------------------------------
# Overview
# --------------------------------------------------------------------------
@router.get("/business/{business_id:int}")
def overview(business_id: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    today = today_for(auth)
    entries = _entries(db, acc.id)
    s = bz.summarize(entries, today)
    colors = {ln.key: charts.SLOTS[i] if i < len(charts.SLOTS) else "other"
              for i, (ln, _) in enumerate(s.lines)}
    donut = charts.donut([(ln.name, v, colors[ln.key]) for ln, v in s.lines], "Spent")
    recent = sorted((e for e in entries if not e.pending), key=lambda e: (e.cash_date, e.id), reverse=True)[:8]
    return render(request, "business/overview.html", _ctx(
        acc, db, "overview", s=s, donut=donut, recent=[(e, nice_date(e.cash_date, today)) for e in recent],
        personal_count=_personal_business_count(db, auth.user.id) if acc.is_owner and acc.can_write else 0,
        kinds=bz.KINDS, coming=recurring.upcoming(_recurring(db, acc.id), today)[:8]))


def _recurring(db: Session, business_id: int) -> list[BusinessRecurring]:
    return list(db.scalars(select(BusinessRecurring).where(BusinessRecurring.business_id == business_id)))


# --------------------------------------------------------------------------
# Income, expenses and owner draws
# --------------------------------------------------------------------------
LIST_KINDS = {"income": "Income", "expenses": "Expenses", "draws": "Owner draws"}
KIND_OF = {"income": "income", "expenses": "expense", "draws": "draw"}


def _row(e: BusinessEntry, today: dt.date, receipt_ids: set[int]) -> dict:
    parts = []
    if e.party:
        parts.append(e.party)
    if e.kind == "expense":
        ln = tax.line(e.tax_line)
        parts.append(ln.name if ln else "No tax line")
    if e.pending:
        parts.append(f"sent {nice_date(e.date, today)}")
    else:
        parts.append(nice_date(e.cash_date, today))
    if e.id in receipt_ids:
        parts.append("receipt" if e.kind == "expense" else "attachment")
    return {"title": e.description, "subtitle": " · ".join(parts), "amount": e.amount,
            "refund": e.kind == "income" and not e.pending, "badge": "Waiting" if e.pending else ("Auto" if e.recurring_id else None)}


def entries_page(business_id: int, which: str, request: Request, year: int | None, auth: Auth, db: Session):
    acc = _access(db, auth, business_id)
    today = today_for(auth)
    kind = KIND_OF[which]
    items = [e for e in _entries(db, acc.id) if e.kind == kind]
    years = sorted({e.cash_date.year for e in items if not e.pending} | {today.year}, reverse=True)
    year = year if year in years else today.year
    receipt_ids = set(db.scalars(select(BusinessReceipt.entry_id).where(BusinessReceipt.business_id == acc.id)))
    pending = sorted((e for e in items if e.pending), key=lambda e: e.date)
    done = sorted((e for e in items if not e.pending and e.cash_date.year == year),
                  key=lambda e: (e.cash_date, e.id), reverse=True)
    groups: list[tuple[str, list]] = []
    for e in done:
        label = e.cash_date.strftime("%B %Y")
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append((e, _row(e, today, receipt_ids)))
    total = sum((e.amount for e in done), Decimal(0))
    chart = None
    if kind == "expense":
        by: dict[str, Decimal] = {}
        for e in done:
            by[e.tax_line or ""] = by.get(e.tax_line or "", Decimal(0)) + e.amount
        ordered = sorted(by.items(), key=lambda kv: -kv[1])
        chart = charts.donut([((tax.line(k) or bz.OTHER_LINE).name, v,
                               charts.SLOTS[i] if i < len(charts.SLOTS) else "other")
                              for i, (k, v) in enumerate(ordered)], "Spent")
    elif kind == "income":
        by = {}
        for e in done:
            name = (e.party or "").strip() or "No client"
            by[name] = by.get(name, Decimal(0)) + e.amount
        ordered = sorted(by.items(), key=lambda kv: -kv[1])
        chart = charts.donut([(k, v, charts.SLOTS[i] if i < len(charts.SLOTS) else "other")
                              for i, (k, v) in enumerate(ordered)], "Received")
    return render(request, "business/entries.html", _ctx(
        acc, db, which, which=which, kind=kind, title=LIST_KINDS[which], year=year, years=years[:6],
        groups=groups, total=total, chart=chart,
        pending=[(e, _row(e, today, receipt_ids)) for e in pending],
        pending_total=sum((e.amount for e in pending), Decimal(0))))


@router.get("/business/{business_id:int}/income")
def income_page(business_id: int, request: Request, year: int | None = None, auth: Auth = Depends(read_auth),
                db: Session = Depends(get_db)):
    return entries_page(business_id, "income", request, year, auth, db)


@router.get("/business/{business_id:int}/expenses")
def expenses_page(business_id: int, request: Request, year: int | None = None, auth: Auth = Depends(read_auth),
                  db: Session = Depends(get_db)):
    return entries_page(business_id, "expenses", request, year, auth, db)


@router.get("/business/{business_id:int}/draws")
def draws_page(business_id: int, request: Request, year: int | None = None, auth: Auth = Depends(read_auth),
               db: Session = Depends(get_db)):
    return entries_page(business_id, "draws", request, year, auth, db)


def _entry_values(kind: str, form) -> dict:
    v: dict[str, Any] = {"kind": kind}
    if kind == "expense":
        v["amount"] = parse_money(str(form.get("amount", "")), "Amount", allow_negative=True)
    else:
        v["amount"] = parse_money(str(form.get("amount", "")), "Amount")
        if v["amount"] <= 0:
            raise FormError("Amount must be more than zero.")
    default_desc = "Owner draw" if kind == "draw" else ""
    v["description"] = clean_text(str(form.get("description", "")) or default_desc, "Description", max_len=120)
    v["date"] = parse_date(str(form.get("date", "")), "Date")
    v["party"] = clean_text(str(form.get("party", "")), "Client" if kind == "income" else "Vendor",
                            required=False, max_len=80) if kind != "draw" else None
    v["notes"] = clean_text(str(form.get("notes", "")), "Notes", required=False, max_len=1000)
    v["tax_line"], v["status"], v["paid_on"] = None, None, None
    if kind == "expense":
        line = str(form.get("tax_line", ""))
        if line not in LINE_CHOICES:
            raise FormError("Choose the Schedule C line this expense goes on.")
        v["tax_line"] = line
    if kind == "income":
        status = str(form.get("status", "paid"))
        if status not in ("paid", "pending"):
            raise FormError("Choose whether this has been paid.")
        v["status"] = status
        if status == "paid":
            raw = str(form.get("paid_on", "")).strip()
            v["paid_on"] = parse_date(raw, "Paid on") if raw else v["date"]
            if v["paid_on"] < v["date"] - dt.timedelta(days=366):
                raise FormError("Paid on is more than a year before the invoice date.")
    return v


def _attach(db: Session, acc: Access, entry: BusinessEntry, form) -> None:
    upload = form.get("receipt")
    if upload is not None and not isinstance(upload, str) and upload.filename:
        data, ctype, name = receipts.validate(upload)
        db.add(BusinessReceipt(business_id=acc.id, entry_id=entry.id, filename=name, content_type=ctype,
                               size=len(data), data=data))


def _entry_ctx(acc: Access, db: Session, kind: str, entry: BusinessEntry | None, values: dict | None = None,
               errors: list[str] | None = None) -> dict:
    today = today_for(acc.auth)
    if values is None:
        if entry:
            values = {k: getattr(entry, k) for k in ("amount", "description", "date", "party", "tax_line",
                                                     "status", "paid_on", "notes")}
        else:
            values = {"date": today, "status": "paid", "description": "Owner draw" if kind == "draw" else ""}
    files = []
    if entry:
        files = list(db.scalars(select(BusinessReceipt).where(BusinessReceipt.entry_id == entry.id,
                                                             BusinessReceipt.business_id == acc.id)))
    back = {"income": "income", "expense": "expenses", "draw": "draws"}[kind]
    return _ctx(acc, db, back, kind=kind, kind_label=bz.KINDS[kind], entry=entry, values=values,
                errors=errors or [], lines=LINE_CHOICES, files=files, back=back,
                parties=parties(db, acc.id, kind) if kind != "draw" else [])


MAX_PARTIES = 300


def parties(db: Session, business_id: int, kind: str | None = None) -> list[str]:
    """Clients and vendors this business has used, for type-ahead: names used with `kind`
    first (clients for income, vendors for expenses), then by how often, then A-Z.
    Spelling differences in case and spacing are merged under the most recent spelling."""
    seen: dict[str, dict] = {}
    rows = [(e.party, e.kind, e.date) for e in _entries(db, business_id)]
    rows += [(r.party, r.kind, r.start_date) for r in
             db.scalars(select(BusinessRecurring).where(BusinessRecurring.business_id == business_id))]
    for name, k, d in rows:
        name = " ".join((name or "").split())
        if not name:
            continue
        key = name.casefold()
        x = seen.setdefault(key, {"name": name, "last": d, "n": 0, "match": 0})
        x["n"] += 1
        x["match"] += k == kind
        if d >= x["last"]:
            x["name"], x["last"] = name, d
    ordered = sorted(seen.values(), key=lambda x: (-(x["match"] > 0), -x["n"], x["name"].casefold()))
    return [x["name"] for x in ordered[:MAX_PARTIES]]


def _form_values(form) -> dict:
    return {k: v for k, v in form.items() if isinstance(v, str)}


@router.get("/business/{business_id:int}/entries/new")
def new_entry(business_id: int, request: Request, kind: str = "income", auth: Auth = Depends(read_auth),
              db: Session = Depends(get_db)):
    if kind not in bz.KINDS:
        raise HTTPException(404)
    acc = _writable(_access(db, auth, business_id))
    return render(request, "business/entry_form.html", _entry_ctx(acc, db, kind, None))


@router.post("/business/{business_id:int}/entries/new", dependencies=[Depends(csrf_protect)])
async def create_entry(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                       db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    form = await request.form()
    kind = str(form.get("kind", ""))
    if kind not in bz.KINDS:
        raise HTTPException(400)
    try:
        entry = BusinessEntry(business_id=acc.id, created_by=auth.user.id, **_entry_values(kind, form))
        db.add(entry)
        db.flush()
        _attach(db, acc, entry, form)
    except FormError as exc:
        db.rollback()
        acc = _access(db, auth, business_id)
        return render(request, "business/entry_form.html",
                      _entry_ctx(acc, db, kind, None, _form_values(form), [str(exc)]), 400)
    audit(db, "business_entry.created", request, actor=auth.user, detail=f"business={acc.id} id={entry.id}")
    db.commit()
    dest = {"income": "income", "expense": "expenses", "draw": "draws"}[kind]
    nxt = form.get("next")
    return redirect(f"/business/{acc.id}" if nxt == "overview" else f"/business/{acc.id}/{dest}",
                    f"{bz.KINDS[kind]} added.")


def _owned_entry(db: Session, acc: Access, entry_id: int) -> BusinessEntry:
    e = db.get(BusinessEntry, entry_id)
    if e is None or e.business_id != acc.id:
        raise HTTPException(404)
    return e


@router.get("/business/{business_id:int}/entries/{entry_id}/edit")
def edit_entry(business_id: int, entry_id: int, request: Request, auth: Auth = Depends(read_auth),
               db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    e = _owned_entry(db, acc, entry_id)
    return render(request, "business/entry_form.html", _entry_ctx(acc, db, e.kind, e))


@router.post("/business/{business_id:int}/entries/{entry_id}/edit", dependencies=[Depends(csrf_protect)])
async def update_entry(business_id: int, entry_id: int, request: Request, auth: Auth = Depends(read_auth),
                       db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    e = _owned_entry(db, acc, entry_id)
    form = await request.form()
    try:
        for k, v in _entry_values(e.kind, form).items():
            setattr(e, k, v)
        db.flush()
        _attach(db, acc, e, form)
    except FormError as exc:
        db.rollback()
        acc = _access(db, auth, business_id)
        e = _owned_entry(db, acc, entry_id)
        return render(request, "business/entry_form.html",
                      _entry_ctx(acc, db, e.kind, e, _form_values(form), [str(exc)]), 400)
    audit(db, "business_entry.updated", request, actor=auth.user, detail=f"business={acc.id} id={e.id}")
    db.commit()
    dest = {"income": "income", "expense": "expenses", "draw": "draws"}[e.kind]
    return redirect(f"/business/{acc.id}/{dest}", f"{bz.KINDS[e.kind]} saved.")


@router.post("/business/{business_id:int}/entries/{entry_id}/paid", dependencies=[Depends(csrf_protect)])
def mark_paid(business_id: int, entry_id: int, request: Request, auth: Auth = Depends(read_auth),
              db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    e = _owned_entry(db, acc, entry_id)
    if e.kind != "income":
        raise HTTPException(400)
    e.status, e.paid_on = "paid", today_for(auth)
    audit(db, "business_entry.paid", request, actor=auth.user, detail=f"business={acc.id} id={e.id}")
    db.commit()
    return redirect(f"/business/{acc.id}/income", f"Marked {e.description} as paid.")


@router.post("/business/{business_id:int}/entries/{entry_id}/delete", dependencies=[Depends(csrf_protect)])
def delete_entry(business_id: int, entry_id: int, request: Request, auth: Auth = Depends(read_auth),
                 db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    e = _owned_entry(db, acc, entry_id)
    dest = {"income": "income", "expense": "expenses", "draw": "draws"}[e.kind]
    label = bz.KINDS[e.kind]
    for r in db.scalars(select(BusinessReceipt).where(BusinessReceipt.entry_id == e.id)):
        db.delete(r)
    db.delete(e)
    audit(db, "business_entry.deleted", request, actor=auth.user, detail=f"business={acc.id} id={entry_id}")
    db.commit()
    return redirect(f"/business/{acc.id}/{dest}", f"{label} deleted.")


@router.get("/business/{business_id:int}/receipts/{receipt_id}")
def view_receipt(business_id: int, receipt_id: int, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    r = db.get(BusinessReceipt, receipt_id)
    if r is None or r.business_id != acc.id:
        raise HTTPException(404)
    disposition = "inline" if r.content_type in INLINE_TYPES else "attachment"
    return Response(r.data, media_type=r.content_type, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(r.filename)}",
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox",
        "Cache-Control": "private, no-store",
    })


@router.post("/business/{business_id:int}/receipts/{receipt_id}/delete", dependencies=[Depends(csrf_protect)])
def delete_receipt(business_id: int, receipt_id: int, request: Request, auth: Auth = Depends(read_auth),
                   db: Session = Depends(get_db)):
    acc = _writable(_access(db, auth, business_id))
    r = db.get(BusinessReceipt, receipt_id)
    if r is None or r.business_id != acc.id:
        raise HTTPException(404)
    entry_id = r.entry_id
    db.delete(r)
    audit(db, "business_receipt.deleted", request, actor=auth.user, detail=f"business={acc.id} entry={entry_id}")
    db.commit()
    return redirect(f"/business/{acc.id}/entries/{entry_id}/edit", "Receipt removed.")


# --------------------------------------------------------------------------
# Move business expenses out of the personal expense list
# --------------------------------------------------------------------------
@router.get("/business/{business_id:int}/import")
def import_page(business_id: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    acc = _owner_only(_access(db, auth, business_id))
    today = today_for(auth)
    txns = sorted((t for t in db.scalars(select(Transaction).where(Transaction.owner_id == auth.user.id))
                   if t.tax_line), key=lambda t: (t.date, t.id), reverse=True)
    rows = [(t, tax.line(t.tax_line), nice_date(t.date, today)) for t in txns]
    return render(request, "business/import.html", _ctx(acc, db, "overview", rows=rows))


@router.post("/business/{business_id:int}/import", dependencies=[Depends(csrf_protect)])
async def import_expenses(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                          db: Session = Depends(get_db)):
    acc = _owner_only(_access(db, auth, business_id))
    form = await request.form()
    try:
        wanted = {int(x) for x in form.getlist("txn")}
    except ValueError as exc:
        raise HTTPException(400) from exc
    txns = [t for t in db.scalars(select(Transaction).where(Transaction.owner_id == auth.user.id))
            if t.id in wanted and t.tax_line]
    moved = 0
    for t in txns:
        entry = BusinessEntry(business_id=acc.id, kind="expense", date=t.date, amount=t.amount,
                              description=t.description, party=None, tax_line=t.tax_line, notes=t.notes,
                              created_by=t.created_by or auth.user.id)
        db.add(entry)
        db.flush()
        group = [t.id]
        if t.split_group:
            group = list(db.scalars(select(Transaction.id).where(Transaction.owner_id == auth.user.id,
                                                                 Transaction.split_group == t.split_group)))
        # A split purchase shares its receipts: copy them; the other parts keep theirs.
        stay = [i for i in group if i not in wanted]
        for rc in db.scalars(select(Receipt).options(undefer(Receipt.data))
                             .where(Receipt.owner_id == auth.user.id, Receipt.transaction_id.in_(group))):
            db.add(BusinessReceipt(business_id=acc.id, entry_id=entry.id, filename=rc.filename,
                                   content_type=rc.content_type, size=rc.size, data=rc.data))
            if rc.transaction_id == t.id and stay:
                rc.transaction_id = stay[0]
        db.flush()
        for rc in db.scalars(select(Receipt).where(Receipt.transaction_id == t.id)):
            db.delete(rc)
        db.delete(t)
        moved += 1
    audit(db, "business.import", request, actor=auth.user, detail=f"business={acc.id} moved={moved}")
    db.commit()
    return redirect(f"/business/{acc.id}/expenses",
                    f"Moved {moved} expense{'' if moved == 1 else 's'} into {acc.business.name}.")


# --------------------------------------------------------------------------
# Taxes
# --------------------------------------------------------------------------
def _report(db: Session, acc: Access, year: int) -> tuple[taxreport.Report, list[BusinessEntry], dict[int, int]]:
    if not 1900 <= year <= 2200:
        raise HTTPException(404)
    entries = _entries(db, acc.id)
    counts: dict[int, int] = {}
    for eid in db.scalars(select(BusinessReceipt.entry_id).where(BusinessReceipt.business_id == acc.id)):
        counts[eid] = counts.get(eid, 0) + 1
    expenses = [SimpleNamespace(id=e.id, date=e.date, amount=e.amount, tax_line=e.tax_line,
                                description=e.description, category_id=e.party, tags="", notes=e.notes)
                for e in entries if e.kind == "expense"]
    parties = {e.party: e.party for e in entries if e.party}
    r = taxreport.build(year, expenses, [], [], parties, counts)
    r.business = True
    for e in entries:
        if e.kind == "income" and not e.pending and e.cash_date:
            if e.cash_date.year not in r.years:
                r.years.append(e.cash_date.year)
            if e.cash_date.year == year:
                r.income += e.amount
                r.income_count += 1
    r.years.sort(reverse=True)
    return r, entries, counts


def _year(year: int | None, auth: Auth) -> int:
    return year or today_for(auth).year


def _download(request: Request, db: Session, acc: Access, body: bytes, filename: str, media: str, what: str):
    audit(db, "export.download", request, actor=acc.auth.user, detail=f"{acc.business.name}: {what}")
    db.commit()
    return Response(body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


def _slug(acc: Access) -> str:
    return taxreport._slug(acc.business.short_name or acc.business.name, 30).lower() or "business"


@router.get("/business/{business_id:int}/tax")
def tax_page(business_id: int, request: Request, year: int | None = None, auth: Auth = Depends(read_auth),
             db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    r, *_ = _report(db, acc, _year(year, auth))
    return render(request, "business/tax.html", _ctx(acc, db, "tax", r=r))


@router.get("/business/{business_id:int}/tax/{year}/print")
def tax_print(business_id: int, year: int, request: Request, auth: Auth = Depends(read_auth),
              db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    r, *_ = _report(db, acc, year)
    audit(db, "export.print", request, actor=auth.user, detail=f"{acc.business.name}: Schedule C {year}")
    db.commit()
    return render(request, "business/tax_print.html", {"reports": [(acc.business, r)], "year": year,
                                                        "today": today_for(auth), "owner": acc.owner,
                                                        "back": f"/business/{acc.id}/tax?year={year}"})


@router.get("/business/tax/{year}/print")
def tax_print_all(year: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    """One printout with a Schedule C summary for each of your businesses."""
    own, _ = visible_businesses(db, auth.user)
    reports = []
    for b in own:
        acc = _access(db, auth, b.id)
        r, *_ = _report(db, acc, year)
        if b.active or r.items or r.income:
            reports.append((b, r))
    audit(db, "export.print", request, actor=auth.user, detail=f"All businesses: Schedule C {year}")
    db.commit()
    return render(request, "business/tax_print.html", {"reports": reports, "year": year, "today": today_for(auth),
                                                        "owner": auth.user, "back": "/business"})


@router.get("/business/{business_id:int}/tax/{year}/schedule-c.csv")
def schedule_c_csv(business_id: int, year: int, request: Request, auth: Auth = Depends(read_auth),
                   db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    r, *_ = _report(db, acc, year)
    return _download(request, db, acc, taxreport.schedule_c_csv(r), f"{_slug(acc)}-schedule-c-{year}.csv",
                     "text/csv; charset=utf-8", f"Schedule C summary {year}")


@router.get("/business/{business_id:int}/tax/{year}/entries.csv")
def entries_csv(business_id: int, year: int, request: Request, auth: Auth = Depends(read_auth),
                db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    _, entries, counts = _report(db, acc, year)
    rows = [e for e in entries if e.cash_date and e.cash_date.year == year or e.pending]
    return _download(request, db, acc, taxreport.entries_csv(rows, counts), f"{_slug(acc)}-{year}.csv",
                     "text/csv; charset=utf-8", f"Income and expenses {year}")


@router.get("/business/{business_id:int}/tax/{year}/receipts.zip")
def receipts_zip(business_id: int, year: int, request: Request, auth: Auth = Depends(read_auth),
                 db: Session = Depends(get_db)):
    acc = _access(db, auth, business_id)
    r, _, _ = _report(db, acc, year)
    wanted = {i.ref_id for i in r.items if i.receipts}
    rows = db.scalars(select(BusinessReceipt).options(undefer(BusinessReceipt.data))
                      .where(BusinessReceipt.business_id == acc.id))
    pairs = [(rc, [rc.entry_id]) for rc in rows if rc.entry_id in wanted]
    return _download(request, db, acc, taxreport.receipts_zip(r, pairs), f"{_slug(acc)}-receipts-{year}.zip",
                     "application/zip", f"Receipts {year} ({len(pairs)})")


def brand_version(db: Session, user: User) -> str:
    """Changes when any visible business's brand changes, so brands.css is fetched again."""
    own, shared = visible_businesses(db, user)
    raw = "|".join(f"{b.id}:{b.color}" for b in own + [b for b, _ in shared])
    return hashlib.sha256(raw.encode()).hexdigest()[:10]
