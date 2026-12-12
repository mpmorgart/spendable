"""Dashboard, plan, and CRUD pages for paychecks, bills, debts, categories and expenses."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import budget
from ..db import get_db
from ..models import Bill, Category, Debt, Paycheck, Transaction
from ..security import Ledger, audit, csrf_protect, ledger_read, ledger_write
from ..web import FormError, clean_text, parse_date, parse_money, redirect, render

router = APIRouter()


def user_today(ledger: Ledger) -> dt.date:
    try:
        return dt.datetime.now(ZoneInfo(ledger.auth.user.timezone or "UTC")).date()
    except Exception:  # noqa: BLE001
        return dt.date.today()


# --------------------------------------------------------------------------
# Field specs
# --------------------------------------------------------------------------
@dataclass
class F:
    name: str
    label: str
    kind: str = "text"  # text | textarea | money | signed_money | decimal | date | select | bool | int | category
    required: bool = True
    options: dict[str, str] = field(default_factory=dict)
    help: str = ""
    default: Any = None
    min: Decimal | int | None = None
    max: Decimal | int | None = None


@dataclass
class Spec:
    key: str
    model: Any
    title: str
    singular: str
    fields: list[F]
    columns: list[tuple[str, Callable[[Any, dict], Any]]]
    sort: Callable[[Any], Any]
    intro: str = ""
    validate: Callable[[dict], None] | None = None


def _yn(v: bool) -> str:
    return "Yes" if v else "No"


def _validate_category(values: dict) -> None:
    if values["alloc_type"] == "percent" and values["alloc_value"] > 100:
        raise FormError("A percentage allocation cannot exceed 100.")


SPECS: dict[str, Spec] = {
    "paychecks": Spec(
        key="paychecks", model=Paycheck, title="Paychecks", singular="Paycheck",
        intro="Your take-home pay. Pay periods are built from these dates.",
        fields=[
            F("name", "Name", help="e.g. Main job"),
            F("amount", "Take-home amount", "money"),
            F("frequency", "How often", "select", options=budget.PAYCHECK_FREQUENCIES, default="biweekly"),
            F("start_date", "A pay date", "date", help="Any past or upcoming pay date on this schedule."),
            F("second_day", "Second pay day of month", "int", required=False, min=1, max=31,
              help="Only for twice-a-month pay. Leave blank for 15 days after the first."),
            F("active", "Active", "bool", default=True),
        ],
        columns=[("Name", lambda o, c: o.name), ("Amount", lambda o, c: budget.money(o.amount)),
                 ("Frequency", lambda o, c: budget.PAYCHECK_FREQUENCIES.get(o.frequency, o.frequency)),
                 ("Pay date", lambda o, c: o.start_date), ("Active", lambda o, c: _yn(o.active))],
        sort=lambda o: o.name.lower(),
    ),
    "bills": Spec(
        key="bills", model=Bill, title="Bills", singular="Bill",
        intro="Recurring and one-time bills. Each is deducted from the pay period it falls in.",
        fields=[
            F("name", "Name"),
            F("amount", "Amount", "money"),
            F("frequency", "How often", "select", options=budget.BILL_FREQUENCIES, default="monthly"),
            F("next_due", "Due date", "date", help="Any due date on this schedule (past or upcoming)."),
            F("category", "Category", required=False, help="e.g. Housing, Utilities"),
            F("autopay", "Autopay", "bool", default=False),
            F("notes", "Notes", "textarea", required=False),
            F("active", "Active", "bool", default=True),
        ],
        columns=[("Name", lambda o, c: o.name), ("Amount", lambda o, c: budget.money(o.amount)),
                 ("Frequency", lambda o, c: budget.BILL_FREQUENCIES.get(o.frequency, o.frequency)),
                 ("Due", lambda o, c: o.next_due), ("Category", lambda o, c: o.category or ""),
                 ("Autopay", lambda o, c: _yn(o.autopay)), ("Active", lambda o, c: _yn(o.active))],
        sort=lambda o: o.next_due.day,
    ),
    "debts": Spec(
        key="debts", model=Debt, title="Debts", singular="Debt",
        intro="Loans and credit cards. Monthly payments are deducted from the pay period they fall in.",
        fields=[
            F("name", "Name"),
            F("balance", "Current balance", "money"),
            F("apr", "Interest rate (APR %)", "decimal", min=Decimal(0), max=Decimal(100)),
            F("min_payment", "Minimum monthly payment", "money"),
            F("extra_payment", "Extra monthly payment", "money", required=False, default=Decimal("0")),
            F("next_due", "Payment due date", "date"),
            F("notes", "Notes", "textarea", required=False),
            F("active", "Active", "bool", default=True),
        ],
        columns=[("Name", lambda o, c: o.name), ("Balance", lambda o, c: budget.money(o.balance)),
                 ("APR", lambda o, c: f"{o.apr}%"),
                 ("Monthly payment", lambda o, c: budget.money(o.min_payment + (o.extra_payment or 0))),
                 ("Paid off", lambda o, c: c["payoff"].get(o.id, "")),
                 ("Active", lambda o, c: _yn(o.active))],
        sort=lambda o: -o.apr,
    ),
    "categories": Spec(
        key="categories", model=Category, title="Budget categories", singular="Category",
        intro="Envelopes funded from each paycheck. Spending envelopes count toward money available "
              "to spend; savings envelopes are set aside.",
        fields=[
            F("name", "Name", help="e.g. Groceries, Gas, Emergency fund"),
            F("kind", "Type", "select", options={"spending": "Spending", "savings": "Savings"}, default="spending"),
            F("alloc_type", "Allocation", "select",
              options={"fixed": "Fixed amount per paycheck", "percent": "Percent of income"}, default="fixed"),
            F("alloc_value", "Amount or percent", "decimal", min=Decimal(0), max=Decimal(1000000)),
            F("active", "Active", "bool", default=True),
        ],
        columns=[("Name", lambda o, c: o.name), ("Type", lambda o, c: o.kind.title()),
                 ("Allocation", lambda o, c: f"{o.alloc_value}% of income" if o.alloc_type == "percent"
                  else f"${budget.money(o.alloc_value):,.2f} per paycheck"),
                 ("Active", lambda o, c: _yn(o.active))],
        sort=lambda o: (o.kind, o.name.lower()),
        validate=_validate_category,
    ),
    "transactions": Spec(
        key="transactions", model=Transaction, title="Expenses", singular="Expense",
        intro="Spending you log is subtracted from what's available this pay period. "
              "Enter a negative amount for a refund.",
        fields=[
            F("date", "Date", "date"),
            F("amount", "Amount", "signed_money"),
            F("description", "Description"),
            F("category_id", "Category", "category", required=False),
        ],
        columns=[("Date", lambda o, c: o.date), ("Description", lambda o, c: o.description),
                 ("Category", lambda o, c: c["cat_names"].get(o.category_id, "Uncategorized")),
                 ("Amount", lambda o, c: budget.money(o.amount))],
        sort=lambda o: (-o.date.toordinal(), -o.id),
    ),
}


def _categories(db: Session, owner_id: int) -> list[Category]:
    return sorted(db.scalars(select(Category).where(Category.owner_id == owner_id)), key=lambda c: c.name.lower())


def parse_form(spec: Spec, form, db: Session, owner_id: int) -> dict:
    values: dict[str, Any] = {}
    for f in spec.fields:
        raw = form.get(f.name, "")
        raw = raw if isinstance(raw, str) else ""
        if f.kind == "bool":
            values[f.name] = raw == "on"
            continue
        if not raw.strip():
            if f.required:
                raise FormError(f"{f.label} is required.")
            values[f.name] = f.default if f.kind in ("money", "decimal") else None
            continue
        if f.kind in ("text", "textarea"):
            values[f.name] = clean_text(raw, f.label, max_len=1000 if f.kind == "textarea" else 120)
        elif f.kind == "money":
            values[f.name] = parse_money(raw, f.label)
        elif f.kind == "signed_money":
            values[f.name] = parse_money(raw, f.label, allow_negative=True)
        elif f.kind == "decimal":
            v = parse_money(raw, f.label)
            if (f.min is not None and v < f.min) or (f.max is not None and v > f.max):
                raise FormError(f"{f.label} must be between {f.min} and {f.max}.")
            values[f.name] = v
        elif f.kind == "date":
            values[f.name] = parse_date(raw, f.label)
        elif f.kind == "int":
            try:
                v = int(raw)
            except ValueError as exc:
                raise FormError(f"{f.label} must be a whole number.") from exc
            if (f.min is not None and v < f.min) or (f.max is not None and v > f.max):
                raise FormError(f"{f.label} must be between {f.min} and {f.max}.")
            values[f.name] = v
        elif f.kind == "select":
            if raw not in f.options:
                raise FormError(f"Choose a valid {f.label.lower()}.")
            values[f.name] = raw
        elif f.kind == "category":
            try:
                cid = int(raw)
            except ValueError as exc:
                raise FormError("Invalid category.") from exc
            cat = db.get(Category, cid)
            if not cat or cat.owner_id != owner_id:  # never trust a foreign category id
                raise FormError("Invalid category.")
            values[f.name] = cid
    if spec.validate:
        spec.validate(values)
    return values


def _get_owned(db: Session, spec: Spec, obj_id: int, ledger: Ledger):
    obj = db.get(spec.model, obj_id)
    if obj is None or obj.owner_id != ledger.owner_id:
        raise HTTPException(404)
    return obj


def _form_ctx(spec: Spec, db: Session, ledger: Ledger, obj=None, values=None, errors=None):
    if values is None:
        values = {}
        for f in spec.fields:
            if obj is not None:
                values[f.name] = getattr(obj, f.name)
            elif f.kind == "date":
                values[f.name] = user_today(ledger)
            else:
                values[f.name] = f.default
    return {"spec": spec, "obj": obj, "values": values, "errors": errors or [],
            "categories": _categories(db, ledger.owner_id)}


def _register(spec: Spec) -> None:
    base = f"/{spec.key}"

    @router.get(base, name=f"{spec.key}_list")
    def list_view(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
        request.state.ledger = ledger
        items = sorted(db.scalars(select(spec.model).where(spec.model.owner_id == ledger.owner_id)), key=spec.sort)
        ctx: dict[str, Any] = {"cat_names": {c.id: c.name for c in _categories(db, ledger.owner_id)}, "payoff": {}}
        extra: dict[str, Any] = {}
        today = user_today(ledger)
        if spec.key == "debts":
            for d in items:
                r = budget.payoff_single(d.balance, d.apr, d.min_payment + (d.extra_payment or 0), today)
                ctx["payoff"][d.id] = f"{r.payoff_date:%b %Y} ({r.months} mo)" if r.months else "Never at this payment"
            extra["strategies"] = {
                "Avalanche (highest APR first)": budget.payoff_plan(items, "avalanche", today),
                "Snowball (smallest balance first)": budget.payoff_plan(items, "snowball", today),
            }
            extra["total_debt"] = sum((d.balance for d in items if d.active), Decimal(0))
        if spec.key == "transactions":
            month = request.query_params.get("month", "")
            if month:
                try:
                    y, m = (int(x) for x in month.split("-"))
                    items = [t for t in items if t.date.year == y and t.date.month == m]
                except ValueError:
                    month = ""
            extra["month"] = month
            extra["total"] = sum((t.amount for t in items), Decimal(0))
            items = items[:500]
        rows = [(o, [fn(o, ctx) for _, fn in spec.columns]) for o in items]
        return render(request, "finance/list.html", {"spec": spec, "rows": rows, **extra})

    @router.get(base + "/new")
    def new_form(request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
        request.state.ledger = ledger
        return render(request, "finance/form.html", _form_ctx(spec, db, ledger))

    @router.post(base + "/new", dependencies=[Depends(csrf_protect)])
    async def create(request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
        request.state.ledger = ledger
        form = await request.form()
        try:
            values = parse_form(spec, form, db, ledger.owner_id)
        except FormError as exc:
            return render(request, "finance/form.html",
                          _form_ctx(spec, db, ledger, values=dict(form), errors=[str(exc)]), 400)
        obj = spec.model(owner_id=ledger.owner_id, **values)
        if spec.key == "transactions":
            obj.created_by = ledger.auth.user.id
        db.add(obj)
        db.flush()
        audit(db, f"{spec.key}.created", request, actor=ledger.auth.user,
              target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"id={obj.id}")
        db.commit()
        nxt = form.get("next")
        dest = nxt if nxt in ("/", base) else base
        return redirect(dest, f"{spec.singular} added.")

    @router.get(base + "/{obj_id}/edit")
    def edit_form(obj_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
        request.state.ledger = ledger
        obj = _get_owned(db, spec, obj_id, ledger)
        return render(request, "finance/form.html", _form_ctx(spec, db, ledger, obj=obj))

    @router.post(base + "/{obj_id}/edit", dependencies=[Depends(csrf_protect)])
    async def update(obj_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
        request.state.ledger = ledger
        obj = _get_owned(db, spec, obj_id, ledger)
        form = await request.form()
        try:
            values = parse_form(spec, form, db, ledger.owner_id)
        except FormError as exc:
            return render(request, "finance/form.html",
                          _form_ctx(spec, db, ledger, obj=obj, values=dict(form), errors=[str(exc)]), 400)
        for k, v in values.items():
            setattr(obj, k, v)
        audit(db, f"{spec.key}.updated", request, actor=ledger.auth.user,
              target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"id={obj.id}")
        db.commit()
        return redirect(base, f"{spec.singular} saved.")

    @router.post(base + "/{obj_id}/delete", dependencies=[Depends(csrf_protect)])
    def delete(obj_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
        obj = _get_owned(db, spec, obj_id, ledger)
        db.delete(obj)
        audit(db, f"{spec.key}.deleted", request, actor=ledger.auth.user,
              target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"id={obj_id}")
        db.commit()
        return redirect(base, f"{spec.singular} deleted.")


for _spec in SPECS.values():
    _register(_spec)


# --------------------------------------------------------------------------
# Dashboard and plan
# --------------------------------------------------------------------------
@router.get("/")
def dashboard(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today = user_today(ledger)
    data = budget.load_ledger(db, ledger.owner_id)
    period = budget.current_period(data, today)
    recent = sorted([t for t in data.transactions if period.start <= t.date <= period.end],
                    key=lambda t: (t.date, t.id), reverse=True)[:10]
    return render(request, "finance/dashboard.html", {
        "period": period, "recent": recent, "today": today,
        "categories": _categories(db, ledger.owner_id),
        "cat_names": {c.id: c.name for c in data.categories},
        "has_paychecks": bool(data.paychecks),
        "total_debt": sum((d.balance for d in data.debts if d.active), Decimal(0)),
    })


@router.get("/plan")
def plan(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today = user_today(ledger)
    data = budget.load_ledger(db, ledger.owner_id)
    try:
        count = max(1, min(int(request.query_params.get("periods", 6)), 26))
    except ValueError:
        count = 6
    return render(request, "finance/plan.html", {"periods": budget.forecast(data, today, count), "count": count})
