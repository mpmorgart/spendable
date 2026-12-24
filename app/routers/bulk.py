"""Adding many records at once: the quick-entry grid and CSV import.

CSV import has three steps: upload (the file is stored encrypted as an ImportDraft),
column matching (skipped for our template, and remembered per bank layout), and a
review page where each row can be edited or left out. The grid and the review page
share one row editor and one rule: if any kept row has a problem, nothing is saved.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, undefer

from .. import budget, tax
from .. import business as bz
from .. import importer as im
from ..crypto import keyring
from ..db import get_db
from ..models import (
    BusinessEntry,
    Category,
    ImportDraft,
    ImportedRef,
    ImportProfile,
    Occurrence,
    OtherIncome,
    Paycheck,
    Transaction,
    utcnow,
)
from ..permissions import FINANCE_READ
from ..security import Auth, Ledger, audit, csrf_protect, require, resolve_ledger
from ..web import FormError, clean_text, parse_date, parse_money, redirect, render
from .business import LINE_CHOICES, Access, _access, _ctx, _entry_values, _writable, parties, today_for
from .finance import parse_tags, user_today

router = APIRouter()
read_auth = require(FINANCE_READ)

GRID_ROWS = 10
MAX_FIELDS = im.MAX_ROWS * 14 + 50
DRAFT_HOURS = 24
PERSONAL = {"expenses": "/transactions", "income": "/income"}


# --------------------------------------------------------------------------
# Where the rows go
# --------------------------------------------------------------------------
@dataclass
class Scope:
    target: str                      # expenses | income | business
    auth: Auth
    ledger: Ledger | None = None
    acc: Access | None = None
    kind: str = "income"             # business grid: the starting Type

    @property
    def spec(self) -> im.Target:
        return im.TARGETS[self.target]

    @property
    def owner_id(self) -> int:
        return self.acc.business.owner_id if self.acc else self.ledger.owner_id

    @property
    def back(self) -> str:
        if self.acc:
            return f"/business/{self.acc.id}/{'expenses' if self.kind == 'expense' else 'income'}"
        return PERSONAL[self.target]

    @property
    def grid_url(self) -> str:
        return f"/business/{self.acc.id}/bulk?kind={self.kind}" if self.acc else f"/bulk/{self.target}"

    @property
    def import_url(self) -> str:
        return f"/business/{self.acc.id}/import-csv" if self.acc else f"/import/{self.target}"

    @property
    def noun(self) -> str:
        if self.acc:
            return "entries"
        return "expenses" if self.target == "expenses" else "income"


def _personal(target: str, db: Session, auth: Auth) -> Scope:
    if target not in PERSONAL:
        raise HTTPException(404)
    ledger = resolve_ledger(db, auth)
    if not ledger.can_write:
        raise HTTPException(403, detail="You have read-only access to this ledger.")
    return Scope(target, auth, ledger=ledger)


def _business(business_id: int, db: Session, auth: Auth, kind: str = "income") -> Scope:
    acc = _writable(_access(db, auth, business_id))
    return Scope("business", auth, acc=acc, kind=kind if kind in ("income", "expense") else "income")


def _today(scope: Scope) -> dt.date:
    return today_for(scope.auth) if scope.acc else user_today(scope.ledger)


def _categories(db: Session, scope: Scope) -> list[Category]:
    if scope.target != "expenses":
        return []
    return sorted(db.scalars(select(Category).where(Category.owner_id == scope.owner_id)),
                  key=lambda c: c.name.lower())


def _base_ctx(scope: Scope, db: Session, **extra) -> dict[str, Any]:
    ctx: dict[str, Any] = {"scope": scope, "spec": scope.spec, "today": _today(scope)}
    if scope.acc:
        ctx = _ctx(scope.acc, db, "expenses" if scope.kind == "expense" else "income", **ctx)
    return {**ctx, **extra}


# --------------------------------------------------------------------------
# The row editor (grid and review)
# --------------------------------------------------------------------------
# Form names per row i: k keep, d date, s description, a amount, c category, l line, t tags,
# n notes, y type, p party, st status, po paid on, b bank transaction ID (statements),
# w save as (expense imports: expense, income, or pay:<paycheck id>).
FIELDS = ("d", "s", "a", "c", "l", "t", "n", "y", "p", "st", "po", "b", "w")


# --------------------------------------------------------------------------
# Paychecks inside an expense import
# --------------------------------------------------------------------------
PAY_WORDS = re.compile(r"payroll|direct\s*dep|dir\s*dep|salary|pay\s*check|wages|net\s*pay", re.I)
PAY_WINDOW = 5          # days between the scheduled payday and the bank posting it


def _paychecks(db: Session, scope: Scope) -> dict[int, Paycheck]:
    if scope.target != "expenses":
        return {}
    return {p.id: p for p in sorted(db.scalars(select(Paycheck).where(Paycheck.owner_id == scope.owner_id)),
                                    key=lambda p: p.name.lower()) if p.active}


def _payday_near(p: Paycheck, date: dt.date) -> dt.date | None:
    days = budget.occurrences(p.frequency, p.start_date, date - dt.timedelta(days=PAY_WINDOW),
                              date + dt.timedelta(days=PAY_WINDOW), p.second_day)
    return min(days, key=lambda d: abs((d - date).days), default=None)


def _received(db: Session, scope: Scope) -> dict[tuple[int, dt.date], Occurrence]:
    # kind and due_date are encrypted, so they're matched here, not in SQL.
    return {(o.ref_id, o.due_date): o for o in db.scalars(select(Occurrence).where(Occurrence.owner_id == scope.owner_id))
            if o.kind == "income"}


def _short(d: dt.date) -> str:
    return f"{d:%b} {d.day}"


def _guess_paycheck(paychecks: dict[int, Paycheck], date: dt.date, amount: Decimal, text: str):
    """(paycheck, payday) for money in that looks like pay: payroll words, or within 15% of a
    paycheck's amount, near one of its paydays. The nearest payday wins, then the closest amount."""
    words = bool(PAY_WORDS.search(text))
    best = None
    for p in paychecks.values():
        day = _payday_near(p, date)
        if day is None:
            continue
        diff = abs(amount - Decimal(p.amount)) if p.amount else amount
        close = bool(p.amount) and diff <= Decimal(p.amount) * Decimal("0.15")
        if not (words or close):
            continue
        key = (abs((day - date).days), diff)
        if best is None or key < best[0]:
            best = (key, p, day)
    return (best[1], best[2]) if best else (None, None)


def _choices(paychecks: dict[int, Paycheck]) -> list[tuple[str, str]]:
    return ([("expense", "Expense")] + [(f"pay:{p.id}", f"Paycheck: {p.name}") for p in paychecks.values()]
            + [("income", "Other income")])


def _blank(target: str, kind: str, today: dt.date) -> dict[str, str]:
    return {"d": today.isoformat(), "y": kind, "st": "paid"}


def _read_rows(form) -> list[dict[str, str]]:
    try:
        count = min(int(str(form.get("count", "0"))), im.MAX_ROWS)
    except ValueError as exc:
        raise HTTPException(400) from exc
    rows = []
    for i in range(count):
        r = {f: str(form.get(f"{f}{i}", "")).strip() for f in FIELDS}
        r["k"] = "1" if form.get(f"k{i}") else ""
        rows.append(r)
    return rows


def _is_blank(r: dict[str, str]) -> bool:
    return not any(r.get(f) for f in ("s", "a", "p", "n", "t"))


def _check(target: str, r: dict[str, str], cats: dict[int, Category],
           paychecks: dict[int, Paycheck] | None = None) -> dict:
    """Clean values for one row, or FormError with the first problem."""
    save_as = r.get("w") or "expense"
    if target == "expenses" and save_as != "expense":
        date = parse_date(r["d"], "Date")
        description = clean_text(r["s"], "Description", max_len=120)
        amount = abs(parse_money(r["a"], "Amount", allow_negative=True))
        if amount == 0:
            raise FormError("Amount can't be zero.")
        if save_as == "income":
            return {"_as": "income", "date": date, "description": description, "amount": amount,
                    "notes": clean_text(r["n"], "Notes", required=False, max_len=1000)}
        pid = save_as.removeprefix("pay:")
        p = (paychecks or {}).get(int(pid)) if save_as.startswith("pay:") and pid.isdigit() else None
        if p is None:
            raise FormError("Choose one of your paychecks, Expense or Other income.")
        day = _payday_near(p, date)
        if day is None:
            raise FormError(f"No {p.name} payday within {PAY_WINDOW} days of {_short(date)}. "
                            "Check the paycheck's schedule, or save it as Other income.")
        return {"_as": "pay", "paycheck": p, "due": day, "amount": amount, "done_on": date,
                "note": f"Imported: {description}"[:200]}
    if target == "business":
        kind = r.get("y") or "income"
        if kind not in bz.KINDS:
            raise FormError("Choose Income, Expense or Owner draw.")
        return _entry_values(kind, {"amount": r["a"], "description": r["s"], "date": r["d"], "party": r["p"],
                                    "notes": r["n"], "tax_line": r["l"], "status": r["st"] or "paid",
                                    "paid_on": r["po"]})
    v: dict[str, Any] = {
        "date": parse_date(r["d"], "Date"),
        "description": clean_text(r["s"], "Description", max_len=120),
        "notes": clean_text(r["n"], "Notes", required=False, max_len=1000),
    }
    amount = parse_money(r["a"], "Amount", allow_negative=target == "expenses")
    if target == "income" and amount <= 0:
        raise FormError("Amount must be more than zero.")
    if amount == 0:
        raise FormError("Amount can't be zero.")
    v["amount"] = amount
    if target == "expenses":
        cid = None
        if r["c"]:
            try:
                cid = int(r["c"])
            except ValueError as exc:
                raise FormError("Invalid category.") from exc
            if cid not in cats:
                raise FormError("Invalid category.")
        v["category_id"] = cid
        if r["l"] not in tax.CHOICES:
            raise FormError("Choose a valid tax category.")
        v["tax_line"] = r["l"] or None
        v["tags"] = parse_tags(r["t"])
    return v


def _validate(scope: Scope, rows: list[dict[str, str]], cats: dict[int, Category], grid: bool,
              paychecks: dict[int, Paycheck] | None = None):
    """(clean values to save, {row index: error}). Grid rows that are blank are skipped."""
    good, errors = [], {}
    paydays: dict[tuple[int, dt.date], int] = {}
    for i, r in enumerate(rows):
        if (grid and _is_blank(r)) or (not grid and not r["k"]):
            continue
        try:
            v = _check(scope.target, r, cats, paychecks)
        except FormError as exc:
            errors[i] = str(exc)
            continue
        if v.get("_as") == "pay":
            key = (v["paycheck"].id, v["due"])
            if key in paydays:
                errors[i] = (f"Rows {paydays[key] + 1} and {i + 1} are both set to the same payday "
                             f"({v['paycheck'].name}, {_short(v['due'])}). Untick one.")
                continue
            paydays[key] = i
        good.append(v)
    return good, errors


def _save(db: Session, scope: Scope, values: list[dict]) -> None:
    uid = scope.auth.user.id
    received = _received(db, scope) if any(v.get("_as") == "pay" for v in values) else {}
    for v in values:
        save_as = v.pop("_as", None)
        if save_as == "income":
            db.add(OtherIncome(owner_id=scope.owner_id, **v))
        elif save_as == "pay":
            # The same as tapping Received on that payday, with the amount the bank shows.
            p = v["paycheck"]
            occ = received.get((p.id, v["due"]))
            if occ is None:
                occ = Occurrence(owner_id=scope.owner_id, kind="income", ref_id=p.id, due_date=v["due"])
                db.add(occ)
            occ.amount, occ.done_on, occ.note = v["amount"], v["done_on"], v["note"]
        elif scope.target == "business":
            db.add(BusinessEntry(business_id=scope.acc.id, created_by=uid, **v))
        elif scope.target == "income":
            db.add(OtherIncome(owner_id=scope.owner_id, **v))
        else:
            db.add(Transaction(owner_id=scope.owner_id, created_by=uid, **v))


def _editor_ctx(scope: Scope, db: Session, rows: list[dict], mode: str, errors: dict | None = None,
                notes: dict | None = None, **extra) -> dict:
    cats = _categories(db, scope)
    save_as = _choices(_paychecks(db, scope)) if scope.target == "expenses" and mode == "review" else []
    return _base_ctx(scope, db, rows=rows, mode=mode, row_errors=errors or {}, notes=notes or {}, categories=cats,
                     save_as=save_as,
                     tax_choices=tax.CHOICES, lines=LINE_CHOICES, kinds=bz.KINDS,
                     parties=parties(db, scope.acc.id) if scope.acc else [], **extra)


def _error_summary(errors: dict) -> str:
    n = len(errors)
    return f"{n} row{'s' if n != 1 else ''} need{'s' if n == 1 else ''} a fix. Nothing was saved yet."


# --------------------------------------------------------------------------
# Quick-entry grid
# --------------------------------------------------------------------------
def _grid_get(request: Request, scope: Scope, db: Session):
    today = _today(scope)
    rows = [_blank(scope.target, scope.kind, today) for _ in range(GRID_ROWS)]
    return render(request, "bulk/rows.html", _editor_ctx(scope, db, rows, "grid"))


async def _grid_post(request: Request, scope: Scope, db: Session):
    form = await request.form(max_fields=MAX_FIELDS)
    rows = _read_rows(form)
    cats = {c.id: c for c in _categories(db, scope)}
    good, errors = _validate(scope, rows, cats, grid=True)
    if errors or not good:
        msg = _error_summary(errors) if errors else "Fill in at least one row."
        return render(request, "bulk/rows.html", _editor_ctx(scope, db, rows, "grid", errors, problem=msg), 400)
    _save(db, scope, good)
    audit(db, "bulk.saved", request, actor=scope.auth.user,
          detail=f"target={scope.target} count={len(good)}" + (f" business={scope.acc.id}" if scope.acc else ""))
    db.commit()
    return redirect(scope.back, f"Added {len(good)} {scope.noun if len(good) != 1 else 'entry'}.")


@router.get("/bulk/{target}")
def grid_page(target: str, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    return _grid_get(request, _personal(target, db, auth), db)


@router.post("/bulk/{target}", dependencies=[Depends(csrf_protect)])
async def grid_save(target: str, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    return await _grid_post(request, _personal(target, db, auth), db)


@router.get("/business/{business_id:int}/bulk")
def biz_grid_page(business_id: int, request: Request, kind: str = "income", auth: Auth = Depends(read_auth),
                  db: Session = Depends(get_db)):
    return _grid_get(request, _business(business_id, db, auth, kind), db)


@router.post("/business/{business_id:int}/bulk", dependencies=[Depends(csrf_protect)])
async def biz_grid_save(business_id: int, request: Request, kind: str = "income", auth: Auth = Depends(read_auth),
                        db: Session = Depends(get_db)):
    return await _grid_post(request, _business(business_id, db, auth, kind), db)


# --------------------------------------------------------------------------
# CSV: template and upload
# --------------------------------------------------------------------------
def _template(target: str) -> Response:
    name = {"expenses": "expenses", "income": "other-income", "business": "business"}[target]
    return Response(im.template_csv(im.TARGETS[target]), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="spendable-{name}-template.csv"',
                             "Cache-Control": "no-store"})


def _upload_page(request: Request, scope: Scope, db: Session, error: str | None = None, status: int = 200):
    return render(request, "bulk/import.html", _base_ctx(scope, db, error=error), status)


async def _upload(request: Request, scope: Scope, db: Session):
    form = await request.form()
    upload = form.get("file")
    if upload is None or isinstance(upload, str) or not upload.filename:
        return _upload_page(request, scope, db, "Choose a CSV or bank statement file to upload.", 400)
    data = await upload.read(im.MAX_BYTES + 1)
    try:
        header, _ = im.read_file(data)
    except FormError as exc:
        return _upload_page(request, scope, db, str(exc), 400)
    _purge(db, scope.auth.user.id)
    filename = (upload.filename or "upload.csv").replace("\\", "/").rsplit("/", 1)[-1][:120]
    settings = im.OFX_SETTINGS if im.is_ofx(data) else _known_settings(db, scope, header)
    draft = ImportDraft(user_id=scope.auth.user.id, target=scope.target, business_id=scope.acc.id if scope.acc else None,
                        ledger_id=scope.owner_id, filename=filename, data=data,
                        settings=json.dumps(settings) if settings else None)
    db.add(draft)
    db.flush()
    audit(db, "import.uploaded", request, actor=scope.auth.user,
          detail=f"target={scope.target} draft={draft.id}" + (f" business={scope.acc.id}" if scope.acc else ""))
    db.commit()
    return redirect(f"/import/draft/{draft.id}" + ("" if settings else "/map"))


def _layout_index(header: list[str]) -> str:
    return keyring().blind_index(im.signature(header), "import.layout")


def _known_settings(db: Session, scope: Scope, header: list[str]) -> dict | None:
    """Our template maps itself; a bank layout matched before is remembered."""
    mapping = im.auto_mapping(scope.spec, header)
    if mapping is not None:
        return {"mapping": mapping, "date_fmt": "mdy", "amount_mode": "template", "auto": "template"}
    prof = db.scalar(select(ImportProfile).where(ImportProfile.user_id == scope.auth.user.id,
                                                 ImportProfile.layout_bidx == _layout_index(header)))
    if prof:
        s = json.loads(prof.settings)
        if s.get("target") == scope.target and all(i < len(header) for i in s["mapping"].values()):
            return {**s, "auto": "remembered"}
    return None


@router.get("/import/{target}/template.csv")
def template(target: str, auth: Auth = Depends(read_auth)):
    if target not in PERSONAL:
        raise HTTPException(404)
    return _template(target)


@router.get("/business/{business_id:int}/import-csv/template.csv")
def biz_template(business_id: int, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    _access(db, auth, business_id)
    return _template("business")


@router.get("/import/{target}")
def upload_page(target: str, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    return _upload_page(request, _personal(target, db, auth), db)


@router.post("/import/{target}", dependencies=[Depends(csrf_protect)])
async def upload(target: str, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    return await _upload(request, _personal(target, db, auth), db)


@router.get("/business/{business_id:int}/import-csv")
def biz_upload_page(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                    db: Session = Depends(get_db)):
    return _upload_page(request, _business(business_id, db, auth), db)


@router.post("/business/{business_id:int}/import-csv", dependencies=[Depends(csrf_protect)])
async def biz_upload(business_id: int, request: Request, auth: Auth = Depends(read_auth),
                     db: Session = Depends(get_db)):
    return await _upload(request, _business(business_id, db, auth), db)


# --------------------------------------------------------------------------
# Drafts: column matching and review
# --------------------------------------------------------------------------
def _purge(db: Session, user_id: int | None = None) -> int:
    cutoff = utcnow() - dt.timedelta(hours=DRAFT_HOURS)
    q = delete(ImportDraft).where(ImportDraft.created_at < cutoff)
    if user_id is not None:
        q = q.where(ImportDraft.user_id == user_id)
    return db.execute(q).rowcount or 0


def purge_drafts(db: Session) -> int:
    """Scheduler: drafts nobody finished are deleted after a day."""
    n = _purge(db)
    db.commit()
    return n


def _draft(db: Session, auth: Auth, draft_id: int) -> tuple[ImportDraft, Scope]:
    d = db.scalar(select(ImportDraft).options(undefer(ImportDraft.data)).where(ImportDraft.id == draft_id))
    if d is None or d.user_id != auth.user.id or d.created_at < utcnow() - dt.timedelta(hours=DRAFT_HOURS):
        raise HTTPException(404)
    if d.target == "business":
        scope = _business(d.business_id, db, auth)
    else:
        scope = _personal(d.target, db, auth)
        if scope.owner_id != d.ledger_id:     # switched to another ledger since uploading
            raise HTTPException(404)
    return d, scope


def _settings(d: ImportDraft) -> dict:
    return json.loads(d.settings) if d.settings else {}


def _map_ctx(scope: Scope, db: Session, d: ImportDraft, header: list[str], rows: list[list[str]],
             s: dict, error: str | None = None) -> dict:
    sample = rows[0] if rows else []
    columns = [(i, h or f"Column {i + 1}", sample[i] if i < len(sample) else "") for i, h in enumerate(header)]
    return _base_ctx(scope, db, draft=d, columns=columns, fields=im.MAP_FIELDS[scope.target],
                     mapping=s.get("mapping") or im.guess_mapping(scope.spec, header),
                     date_fmt=s.get("date_fmt", "mdy"), amount_mode=s.get("amount_mode", "spend_negative"),
                     date_formats=im.DATE_FORMATS, amount_modes=im.AMOUNT_MODES, error=error)


@router.get("/import/draft/{draft_id:int}/map")
def map_page(draft_id: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    d, scope = _draft(db, auth, draft_id)
    s = _settings(d)
    if s.get("auto") == "bank":                 # statements need no column matching
        return redirect(f"/import/draft/{d.id}")
    header, rows = im.read_csv(d.data)
    if s.get("amount_mode") == "template":
        s = {}
    return render(request, "bulk/map.html", _map_ctx(scope, db, d, header, rows, s))


@router.post("/import/draft/{draft_id:int}/map", dependencies=[Depends(csrf_protect)])
async def map_save(draft_id: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    d, scope = _draft(db, auth, draft_id)
    if _settings(d).get("auto") == "bank":
        return redirect(f"/import/draft/{d.id}")
    header, rows = im.read_csv(d.data)
    form = await request.form()
    mapping: dict[str, int] = {}
    for f in im.MAP_FIELDS[scope.target]:
        raw = str(form.get(f"m_{f.key}", ""))
        if raw.isdigit() and int(raw) < len(header):
            mapping[f.key] = int(raw)
    date_fmt = str(form.get("date_fmt", "mdy"))
    mode = str(form.get("amount_mode", "spend_negative"))
    s = {"mapping": mapping, "date_fmt": date_fmt, "amount_mode": mode}
    error = None
    if date_fmt not in im.DATE_FORMATS or mode not in im.AMOUNT_MODES:
        error = "Choose a date format and how amounts are shown."
    elif "date" not in mapping or "description" not in mapping:
        error = "Choose the columns with the date and the description."
    elif mode == "debit_credit" and not ("debit" in mapping or "credit" in mapping):
        error = "Choose the money out and money in columns."
    elif mode != "debit_credit" and "amount" not in mapping:
        error = "Choose the column with the amount."
    if error:
        return render(request, "bulk/map.html", _map_ctx(scope, db, d, header, rows, s, error), 400)
    d.settings = json.dumps(s)
    if form.get("remember"):
        bidx = _layout_index(header)
        prof = db.scalar(select(ImportProfile).where(ImportProfile.user_id == auth.user.id,
                                                     ImportProfile.layout_bidx == bidx))
        if prof is None:
            prof = ImportProfile(user_id=auth.user.id, layout_bidx=bidx, settings="")
            db.add(prof)
        prof.settings = json.dumps({**s, "target": scope.target})
    db.commit()
    return redirect(f"/import/draft/{d.id}")


def _existing(db: Session, scope: Scope) -> list:
    if scope.target == "business":
        return list(db.scalars(select(BusinessEntry).where(BusinessEntry.business_id == scope.acc.id)))
    if scope.target == "income":
        return list(db.scalars(select(OtherIncome).where(OtherIncome.owner_id == scope.owner_id)))
    return list(db.scalars(select(Transaction).where(Transaction.owner_id == scope.owner_id)))


def _ref_index(scope: Scope, ref: str) -> str:
    """Keyed hash of where a bank transaction went and its bank ID."""
    where = f"business:{scope.acc.id}" if scope.acc else f"{scope.target}:{scope.owner_id}"
    return keyring().blind_index(f"{where}|{ref}", "import.ref")


def _known_refs(db: Session, scope: Scope, refs: list[str]) -> set[str]:
    by_index = {_ref_index(scope, r): r for r in refs if r}
    if not by_index:
        return set()
    found = db.scalars(select(ImportedRef.ref_bidx).where(ImportedRef.ref_bidx.in_(list(by_index))))
    return {by_index[b] for b in found}


def _initial_rows(db: Session, scope: Scope, d: ImportDraft) -> tuple[list[dict], dict, dict, dict]:
    """Rows for the review page from the file: (rows, errors, notes, counts)."""
    s = _settings(d)
    _, raw = im.read_file(d.data)
    parsed = im.apply_mapping(scope.spec, raw, {k: int(v) for k, v in s["mapping"].items()},
                              s.get("date_fmt", "mdy"), s.get("amount_mode", "template"))
    existing = _existing(db, scope)
    im.mark_duplicates(parsed, {im.dup_key(x.date, x.amount, x.description) for x in existing},
                       _known_refs(db, scope, [p.values.get("ref", "") for p in parsed]))
    if s.get("amount_mode") != "template":     # bank data: also look for things typed in by hand
        im.match_entered(parsed, [(x.date, x.amount, x.description) for x in existing])
    by_name = {c.name.strip().lower(): c for c in _categories(db, scope)}
    paychecks = _paychecks(db, scope)
    received = _received(db, scope) if paychecks else {}
    rows, errors, notes = [], {}, {}
    for i, p in enumerate(parsed):
        v = p.values
        r = {"k": "1" if p.keep and not p.errors else "", "d": v["date"].isoformat() if v.get("date") else "",
             "s": v.get("description", ""), "a": f"{v['amount']:.2f}" if v.get("amount") is not None else "",
             "n": v.get("notes") or "", "l": v.get("tax_line") or "", "t": "", "c": "",
             "y": v.get("kind", ""), "p": v.get("party") or "", "st": v.get("status") or "paid",
             "po": v["paid_on"].isoformat() if v.get("paid_on") else "", "b": v.get("ref") or ""}
        note = p.note
        if scope.target == "expenses":
            r["t"] = v.get("tags", "")
            name = (v.get("category") or "").strip()
            if name:
                cat = by_name.get(name.lower())
                if cat:
                    r["c"] = str(cat.id)
                else:
                    note = (note + " " if note else "") + f"No category named “{name}”; pick one."
            r["w"] = "expense"
            amount = v.get("amount")
            if paychecks and amount is not None and amount < 0 and v.get("date") and not p.duplicate:
                pay, day = _guess_paycheck(paychecks, v["date"], -amount, f"{v.get('description', '')} {v.get('notes') or ''}")
                if pay is not None:
                    r["w"], r["a"], r["c"] = f"pay:{pay.id}", f"{-amount:.2f}", ""
                    if (pay.id, day) in received:
                        r["k"], note = "", f"{pay.name}’s {_short(day)} payday is already marked received."
                    else:
                        r["k"] = "" if p.errors else "1"
                        note = f"Logs {pay.name}’s {_short(day)} payday as received."
        if p.errors:
            errors[i] = f"Line {p.n}: " + "; ".join(p.errors) + ". Fix it or leave it unticked."
        elif note:
            notes[i] = note
        rows.append(r)
    counts = {"rows": len(rows), "kept": sum(1 for r in rows if r["k"]),
              "dups": sum(1 for p in parsed if p.duplicate), "bad": len(errors)}
    return rows, errors, notes, counts


@router.get("/import/draft/{draft_id:int}")
def review_page(draft_id: int, request: Request, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    d, scope = _draft(db, auth, draft_id)
    s = _settings(d)
    if not s.get("mapping"):
        return redirect(f"/import/draft/{d.id}/map")
    rows, errors, notes, counts = _initial_rows(db, scope, d)
    return render(request, "bulk/rows.html", _editor_ctx(scope, db, rows, "review", errors, notes, draft=d,
                                                         counts=counts, auto=s.get("auto")))


@router.post("/import/draft/{draft_id:int}", dependencies=[Depends(csrf_protect)])
async def review_save(draft_id: int, request: Request, auth: Auth = Depends(read_auth),
                      db: Session = Depends(get_db)):
    d, scope = _draft(db, auth, draft_id)
    form = await request.form(max_fields=MAX_FIELDS)
    rows = _read_rows(form)
    cats = {c.id: c for c in _categories(db, scope)}
    good, errors = _validate(scope, rows, cats, grid=False, paychecks=_paychecks(db, scope))
    if errors or not good:
        msg = _error_summary(errors) if errors else "Tick at least one row to import."
        return render(request, "bulk/rows.html", _editor_ctx(scope, db, rows, "review", errors, draft=d,
                                                             problem=msg), 400)
    kinds = [v.get("_as") for v in good]
    _save(db, scope, good)
    owner = scope.acc.business.owner_id if scope.acc else scope.owner_id
    for ref in {r["b"][:80] for r in rows if r["k"] and r.get("b")}:
        bidx = _ref_index(scope, ref)
        if db.scalar(select(ImportedRef.id).where(ImportedRef.ref_bidx == bidx)) is None:
            db.add(ImportedRef(user_id=owner, ref_bidx=bidx))
    audit(db, "import.saved", request, actor=auth.user,
          detail=f"target={scope.target} count={len(good)}" + (f" business={scope.acc.id}" if scope.acc else ""))
    db.delete(d)
    db.commit()
    plain = [v for v, k in zip(good, kinds, strict=True) if k is None]
    total = sum((v["amount"] for v in plain), Decimal(0))
    msg = f"Imported {len(plain)} {scope.noun if len(plain) != 1 else 'entry'} (${total:,.2f})" if plain else "Imported"
    if scope.target == "expenses":
        msg = (f"Imported {len(plain)} expense{'s' if len(plain) != 1 else ''} (${total:,.2f})" if plain
               else "Imported")
        extra = []
        for kind, word in (("pay", "paycheck"), ("income", "other income")):
            items = [v for v, k in zip(good, kinds, strict=True) if k == kind]
            if items:
                amt = sum((v["amount"] for v in items), Decimal(0))
                plural = "s" if len(items) != 1 and word == "paycheck" else ""
                extra.append(f"{len(items)} {word}{plural} (${amt:,.2f})")
        if extra:
            msg += (", " if plain else " ") + " and ".join(extra)
    return redirect(scope.back, msg + ".")


@router.post("/import/draft/{draft_id:int}/cancel", dependencies=[Depends(csrf_protect)])
def cancel(draft_id: int, auth: Auth = Depends(read_auth), db: Session = Depends(get_db)):
    d, scope = _draft(db, auth, draft_id)
    db.delete(d)
    db.commit()
    return redirect(scope.import_url, "Import cancelled. The uploaded file was deleted.")
