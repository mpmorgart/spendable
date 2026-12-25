"""Dashboard, plan, and CRUD pages for paychecks, bills, debts, categories and expenses."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import budget, charts, receipts, tax, trends
from ..db import get_db
from ..models import Account, Bill, Category, Debt, Goal, NetWorthSnapshot, OtherIncome, Paycheck, Receipt, Transaction
from ..security import Ledger, audit, csrf_protect, ledger_read, ledger_write
from ..web import FormError, clean_text, parse_date, parse_money, redirect, render

router = APIRouter()


def user_today(ledger: Ledger) -> dt.date:
    try:
        return dt.datetime.now(ZoneInfo(ledger.auth.user.timezone or "UTC")).date()
    except Exception:  # noqa: BLE001
        return dt.date.today()


def nice_date(d: dt.date, today: dt.date) -> str:
    delta = (d - today).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Tomorrow"
    if delta == -1:
        return "Yesterday"
    fmt = "%a, %b %-d" if d.year == today.year else "%b %-d, %Y"
    return d.strftime(fmt)


# --------------------------------------------------------------------------
# Field specs
# --------------------------------------------------------------------------
@dataclass
class F:
    name: str
    label: str
    kind: str = "text"  # text | textarea | money | signed_money | decimal | date | select | bool | int | category | goal | tags
    required: bool = True
    options: dict[str, str] = field(default_factory=dict)
    help: str = ""
    default: Any = None
    min: Decimal | int | None = None
    max: Decimal | int | None = None
    placeholder: str = ""


@dataclass
class Spec:
    key: str
    model: Any
    title: str
    singular: str
    icon: str
    fields: list[F]
    row: Callable[[Any, dict], dict]
    sort: Callable[[Any], Any]
    intro: str = ""
    validate: Callable[[dict], None] | None = None
    on_save: Callable[[Any, dict, Session, Ledger], None] | None = None
    # Runs after the row is flushed (so it has an id) with the raw form: uploads, splits.
    on_form: Callable[[Any, Any, Session, Ledger], None] | None = None
    multipart: bool = False


def _validate_category(values: dict) -> None:
    if values["alloc_type"] == "percent" and values["alloc_value"] > 100:
        raise FormError("A percentage allocation cannot exceed 100.")


def _rollover_start(obj, values: dict, db: Session, ledger: Ledger) -> None:
    """Rollover counts from the pay period in which it was switched on."""
    if values.get("rollover") and not obj.rollover_since:
        data = budget.load_ledger(db, ledger.owner_id)
        (start, _), = budget.period_bounds(data, user_today(ledger), 1)
        obj.rollover_since = start
    elif not values.get("rollover"):
        obj.rollover_since = None


def _goal_linked(obj, values: dict, db: Session, ledger: Ledger) -> None:
    """A linked savings envelope counts toward the goal from the pay period it was linked in."""
    if values.get("saved") is None:
        obj.saved = Decimal(0)
    if not obj.category_id:
        obj.funded_since = None
    elif sa_inspect(obj).attrs.category_id.history.has_changes() or not obj.funded_since:
        data = budget.load_ledger(db, ledger.owner_id)
        (start, _), = budget.period_bounds(data, user_today(ledger), 1)
        obj.funded_since = start


def _positive(amount) -> None:
    if amount <= 0:
        raise FormError("Amount must be more than zero.")


def _validate_goal(values: dict) -> None:
    if values["target"] <= 0:
        raise FormError("Target amount must be more than zero.")


def _paycheck_row(o, c):
    amount = c["estimates"].get(o.id, budget.money(o.amount))
    sub = f"{budget.PAYCHECK_FREQUENCIES.get(o.frequency, o.frequency)} · next {nice_date(c['next'].get(o.id, o.start_date), c['today'])}"
    if o.variable:
        sub = f"Varies · about ${amount:,.2f} · " + sub.split(" · ", 1)[1]
    return {"title": o.name, "amount": amount, "subtitle": sub,
            "badge": "Varies" if o.variable else None, "muted": not o.active, "dot": c["colors"].get(o.id)}


def _bill_row(o, c):
    parts = [budget.BILL_FREQUENCIES.get(o.frequency, o.frequency), f"due {nice_date(c['next'].get(o.id, o.next_due), c['today'])}"]
    if o.category:
        parts.append(o.category)
    if o.tax_line:
        parts.append("Business")
    return {"title": o.name, "amount": budget.money(o.amount), "subtitle": " · ".join(parts),
            "badge": "Subscription" if o.subscription else "Autopay" if o.autopay else None,
            "muted": not o.active, "dot": c["colors"].get(o.category or "")}


def _debt_row(o, c):
    pay = budget.money(o.min_payment + (o.extra_payment or 0))
    return {"title": o.name, "amount": budget.money(o.balance),
            "subtitle": f"{o.apr}% APR · ${pay:,.2f}/mo · {c['payoff'].get(o.id, '')}",
            "muted": not o.active, "dot": c["colors"].get(o.id)}


def _category_row(o, c):
    if o.alloc_type == "percent":
        alloc = f"{o.alloc_value}% of income"
    elif o.alloc_type == "monthly":
        alloc = f"${budget.money(o.alloc_value):,.2f} a month"
        days = c.get("period_days")
        if days:
            alloc += f" (≈ ${budget.monthly_share(o.alloc_value, days):,.2f} per pay period)"
    else:
        alloc = f"${budget.money(o.alloc_value):,.2f} per paycheck"
    if o.rollover:
        goal = c["goal_names"].get(o.rollover_goal_id)
        alloc += f" · leftovers to {goal}" if goal else " · rolls over"
    return {"title": o.name, "amount": None, "subtitle": f"{o.kind.title()} · {alloc}",
            "badge": "Savings" if o.kind == "savings" else None, "muted": not o.active,
            "dot": c["colors"].get(o.id)}


def _txn_row(o, c):
    parts = [c["cat_names"].get(o.category_id, "Uncategorized")]
    if c.get("show_dates"):
        parts.append(nice_date(o.date, c["today"]))
    if o.split_group:
        parts.append("split")
    if o.id in c.get("with_receipts", ()):
        parts.append("receipt")
    parts += [f"#{t}" for t in o.tag_list]
    line = tax.line(o.tax_line)
    return {"title": o.description, "amount": budget.money(o.amount), "subtitle": " · ".join(parts),
            "badge": "Business" if line else None, "dot": c["colors"].get(o.category_id, "other"),
            "refund": o.amount < 0}


MAX_SPLITS = 4


def _txn_form(obj: Transaction, form, db: Session, ledger: Ledger) -> None:
    """Split parts off the expense and attach a receipt."""
    parts = []
    for amount, cat, line in zip(form.getlist("split_amount"), form.getlist("split_category"),
                                 form.getlist("split_tax"), strict=False):
        if not str(amount).strip():
            continue
        value = parse_money(str(amount), "Split amount")
        if value <= 0:
            raise FormError("Split amounts must be more than zero.")
        cid = None
        if str(cat).strip():
            try:
                c = db.get(Category, int(cat))
            except ValueError as exc:
                raise FormError("Invalid category.") from exc
            if not c or c.owner_id != ledger.owner_id:
                raise FormError("Invalid category.")
            cid = c.id
        if str(line) not in tax.CHOICES:
            raise FormError("Choose a valid tax category.")
        parts.append((value, cid, str(line) or None))
    if len(parts) > MAX_SPLITS:
        raise FormError(f"An expense can be split at most {MAX_SPLITS} ways.")
    if parts:
        total = sum(v for v, _, _ in parts)
        if obj.amount <= 0 or total >= obj.amount:
            raise FormError(f"The split parts add up to ${total:,.2f}; they must be less than the expense "
                            f"(${obj.amount:,.2f}) so part of it stays here.")
        group = obj.split_group or obj.id
        obj.split_group = group
        obj.amount = obj.amount - total
        for value, cid, line in parts:
            db.add(Transaction(owner_id=ledger.owner_id, category_id=cid, date=obj.date, amount=value,
                               description=obj.description, tags=obj.tags, tax_line=line, split_group=group,
                               created_by=ledger.auth.user.id))
    upload = form.get("receipt")
    if upload is not None and not isinstance(upload, str) and upload.filename:
        data, ctype, name = receipts.validate(upload)
        db.add(Receipt(owner_id=ledger.owner_id, transaction_id=obj.id, filename=name, content_type=ctype,
                       size=len(data), data=data))


SPECS: dict[str, Spec] = {
    "paychecks": Spec(
        key="paychecks", model=Paycheck, title="Paychecks", singular="Paycheck", icon="income",
        intro="Your take-home pay. Pay periods are built from these dates.",
        fields=[
            F("name", "Name", placeholder="Main job"),
            F("amount", "Take-home amount", "money", placeholder="0.00"),
            F("frequency", "How often", "select", options=budget.PAYCHECK_FREQUENCIES, default="biweekly"),
            F("start_date", "A pay date", "date", help="Any past or upcoming pay date on this schedule."),
            F("second_day", "Second pay day of month", "int", required=False, min=1, max=31,
              help="Only for twice-a-month pay. Leave blank for 15 days after the first."),
            F("variable", "Amount varies", "bool", default=False,
              help="For hourly, overtime or commission pay. Log each payday's actual amount; until you do, "
                   "it's estimated from your last three paydays."),
            F("active", "Active", "bool", default=True),
        ],
        row=_paycheck_row, sort=lambda o: (not o.active, o.name.lower()),
    ),
    "income": Spec(
        key="income", model=OtherIncome, title="Other income", singular="Income", icon="income",
        intro="One-off money in, like a refund, a gift or side cash. It's added to the pay period it lands in, "
              "so it raises what you have to spend.",
        fields=[
            F("amount", "Amount", "money", placeholder="0.00"),
            F("description", "Description", placeholder="Tax refund"),
            F("date", "Date", "date"),
            F("notes", "Notes", "textarea", required=False),
        ],
        row=lambda o, c: {"title": o.description, "amount": budget.money(o.amount), "refund": True,
                          "subtitle": nice_date(o.date, c["today"])},
        sort=lambda o: (-o.date.toordinal(), -o.id),
        validate=lambda v: _positive(v["amount"]),
    ),
    "bills": Spec(
        key="bills", model=Bill, title="Bills", singular="Bill", icon="bill",
        intro="Recurring and one-time bills. Each is taken from the pay period it falls in.",
        fields=[
            F("name", "Name", placeholder="Rent"),
            F("amount", "Amount", "money", placeholder="0.00"),
            F("frequency", "How often", "select", options=budget.BILL_FREQUENCIES, default="monthly"),
            F("next_due", "Due date", "date", help="Any due date on this schedule (past or upcoming)."),
            F("category", "Category", required=False, placeholder="Housing, Utilities…"),
            F("autopay", "Autopay", "bool", default=False),
            F("subscription", "Subscription", "bool", default=False,
              help="Streaming, apps, memberships and other services you could cancel. They're listed together "
                   "under Subscriptions."),
            F("tax_line", "Tax category", "select", required=False, options=tax.CHOICES,
              help="For a business bill, the Schedule C line it goes on. Paid amounts show up in the tax export."),
            F("notes", "Notes", "textarea", required=False),
            F("active", "Active", "bool", default=True),
        ],
        row=_bill_row, sort=lambda o: (not o.active, o.next_due.day),
    ),
    "debts": Spec(
        key="debts", model=Debt, title="Debts", singular="Debt", icon="debt",
        intro="Loans and credit cards. Monthly payments are taken from the pay period they fall in.",
        fields=[
            F("name", "Name", placeholder="Visa card"),
            F("balance", "Current balance", "money", placeholder="0.00"),
            F("apr", "Interest rate (APR %)", "decimal", min=Decimal(0), max=Decimal(100), placeholder="0.0"),
            F("min_payment", "Minimum monthly payment", "money", placeholder="0.00"),
            F("extra_payment", "Extra monthly payment", "money", required=False, default=Decimal("0"), placeholder="0.00"),
            F("next_due", "Payment due date", "date"),
            F("notes", "Notes", "textarea", required=False),
            F("active", "Active", "bool", default=True),
        ],
        row=_debt_row, sort=lambda o: (not o.active, -o.apr),
    ),
    "categories": Spec(
        key="categories", model=Category, title="Budget", singular="Category", icon="budget",
        intro="Envelopes funded from each paycheck. Spending envelopes count toward money available "
              "to spend; savings envelopes are set aside.",
        fields=[
            F("name", "Name", placeholder="Groceries"),
            F("kind", "Type", "select", options={"spending": "Spending", "savings": "Savings"}, default="spending"),
            F("alloc_type", "Allocation", "select",
              options={"fixed": "Per paycheck", "monthly": "Per month", "percent": "% of income"}, default="fixed"),
            F("alloc_value", "Amount or percent", "decimal", min=Decimal(0), max=Decimal(1000000), placeholder="0",
              help="Per month: each pay period gets its share by days, so a two-week period gets about "
                   "46% of the monthly amount."),
            F("rollover", "Roll over leftovers", "bool", default=False,
              help="Money left at the end of a pay period carries into the next one; overspending is taken "
                   "out of the next one."),
            F("rollover_goal_id", "Send leftovers to", "goal", required=False,
              help="With rollover on, leftovers can go to a savings goal instead. Overspending still comes out "
                   "of the next pay period."),
            F("active", "Active", "bool", default=True),
        ],
        row=_category_row, sort=lambda o: (not o.active, o.kind, o.name.lower()),
        validate=_validate_category, on_save=_rollover_start,
    ),
    "transactions": Spec(
        key="transactions", model=Transaction, title="Expenses", singular="Expense", icon="card",
        intro="Spending you log comes out of what's available this pay period. Enter a negative amount for a refund.",
        fields=[
            F("amount", "Amount", "signed_money", placeholder="0.00"),
            F("description", "Description", placeholder="What was it?"),
            F("category_id", "Category", "category", required=False),
            F("date", "Date", "date"),
            F("tax_line", "Tax category", "select", required=False, options=tax.CHOICES,
              help="Business expenses are grouped by Schedule C line for your tax export."),
            F("tags", "Tags", "tags", required=False, placeholder="trip, kids, client-acme",
              help="Separate tags with commas."),
            F("notes", "Notes", "textarea", required=False),
        ],
        row=_txn_row, sort=lambda o: (-o.date.toordinal(), -o.id),
        on_form=_txn_form, multipart=True,
    ),
    "accounts": Spec(
        key="accounts", model=Account, title="Net Worth", singular="Account", icon="networth",
        intro="What you own minus what you owe. Your debts are included automatically; add accounts and "
              "update their balances now and then.",
        fields=[
            F("name", "Name", placeholder="Checking, 401(k), House…"),
            F("kind", "Type", "select", options={"asset": "I own it", "liability": "I owe it"}, default="asset"),
            F("type", "Kind of account", "select", options=trends.ACCOUNT_TYPES, default="cash"),
            F("balance", "Balance or value", "money", placeholder="0.00",
              help="For a loan or mortgage, what you still owe. Add loans you pay through Debts there instead, "
                   "so they aren't counted twice."),
            F("notes", "Notes", "textarea", required=False),
            F("active", "Active", "bool", default=True),
        ],
        row=lambda o, c: {"title": o.name, "amount": budget.money(o.balance) * (-1 if o.kind == "liability" else 1),
                          "subtitle": trends.ACCOUNT_TYPES.get(o.type, o.type), "muted": not o.active,
                          "dot": c["colors"].get(o.id), "refund": False},
        sort=lambda o: (not o.active, o.kind, -o.balance),
    ),
    "goals": Spec(
        key="goals", model=Goal, title="Goals", singular="Goal", icon="goal",
        intro="Things you're saving for. Link a savings envelope and every paycheck moves you closer.",
        fields=[
            F("name", "Name", placeholder="Emergency fund"),
            F("target", "Target amount", "money", placeholder="0.00"),
            F("target_date", "Target date", "date", required=False,
              help="Optional. With a date, you'll see how much to set aside each payday."),
            F("saved", "Already saved", "money", required=False, default=Decimal("0"), placeholder="0.00"),
            F("category_id", "Savings envelope", "category", required=False, placeholder="None",
              help="Money budgeted to this envelope counts toward the goal, from this pay period on."),
            F("active", "Active", "bool", default=True),
        ],
        row=lambda o, c: {"title": o.name, "amount": budget.money(o.target)},
        sort=lambda o: (not o.active, o.target_date or dt.date.max, o.name.lower()),
        validate=_validate_goal, on_save=_goal_linked,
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
        elif f.kind == "tags":
            values[f.name] = parse_tags(raw)
        elif f.kind == "goal":
            try:
                gid = int(raw)
            except ValueError as exc:
                raise FormError("Invalid goal.") from exc
            goal = db.get(Goal, gid)
            if not goal or goal.owner_id != owner_id:
                raise FormError("Invalid goal.")
            values[f.name] = gid
    if spec.validate:
        spec.validate(values)
    return values


TAG_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-_ ")


def parse_tags(raw: str) -> str | None:
    tags: list[str] = []
    for t in raw.replace("#", ",").split(","):
        t = " ".join(t.strip().lower().split())
        if not t:
            continue
        if len(t) > 24 or not set(t) <= TAG_CHARS:
            raise FormError("Tags can use letters, numbers, spaces, - and _, up to 24 characters each.")
        if t not in tags:
            tags.append(t)
    if len(tags) > 10:
        raise FormError("Use at most 10 tags.")
    return ",".join(tags) or None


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
            elif f.kind == "date" and f.required:
                values[f.name] = user_today(ledger)
            else:
                values[f.name] = f.default
        if obj is not None and spec.key == "transactions":
            values["tags"] = ", ".join(obj.tag_list)
    goals = sorted(db.scalars(select(Goal).where(Goal.owner_id == ledger.owner_id)), key=lambda g: g.name.lower())
    ctx = {"spec": spec, "obj": obj, "values": values, "errors": errors or [],
           "categories": _categories(db, ledger.owner_id), "goals": [g for g in goals if g.active],
           "tax_choices": tax.CHOICES, "max_splits": MAX_SPLITS, "receipts": [], "split_parts": []}
    if spec.key == "transactions" and obj is not None and obj.id:
        ids = [obj.id]
        if obj.split_group:
            ids = list(db.scalars(select(Transaction.id).where(Transaction.owner_id == ledger.owner_id)
                                  .where(Transaction.split_group == obj.split_group)))
        # A split purchase shares one receipt: show it on every part.
        ctx["receipts"] = list(db.scalars(select(Receipt).where(Receipt.transaction_id.in_(ids))
                                          .where(Receipt.owner_id == ledger.owner_id)))
        if obj.split_group:
            names = {c.id: c.name for c in ctx["categories"]}
            ctx["split_parts"] = [(t, names.get(t.category_id, "Uncategorized")) for t in db.scalars(
                select(Transaction).where(Transaction.owner_id == ledger.owner_id)
                .where(Transaction.split_group == obj.split_group)) if t.id != obj.id]
    return ctx


def form_values(form) -> dict:
    """Submitted values for re-showing a form after an error (split rows included)."""
    values = {k: v for k, v in form.items() if isinstance(v, str)}
    values["_splits"] = list(zip(form.getlist("split_amount"), form.getlist("split_category"),
                                 form.getlist("split_tax"), strict=False))
    return values


def _next_dates(items, attr: str, freq_of, today: dt.date) -> dict[int, dt.date]:
    out = {}
    for o in items:
        occ = budget.occurrences(freq_of(o), getattr(o, attr), today, today + dt.timedelta(days=400),
                                 getattr(o, "second_day", None))
        out[o.id] = occ[0] if occ else getattr(o, attr)
    return out


def _list_page(spec: Spec, request: Request, ledger: Ledger, db: Session) -> dict:
    today = user_today(ledger)
    items = sorted(db.scalars(select(spec.model).where(spec.model.owner_id == ledger.owner_id)), key=spec.sort)
    cats = _categories(db, ledger.owner_id)
    cat_colors = charts.color_map([c.id for c in cats])
    ctx: dict[str, Any] = {"today": today, "cat_names": {c.id: c.name for c in cats}, "colors": {},
                           "payoff": {}, "next": {}, "estimates": {}, "goal_names": {}}
    extra: dict[str, Any] = {}
    active = [o for o in items if getattr(o, "active", True)]

    if spec.key == "paychecks":
        ctx["colors"] = charts.color_map([o.id for o in items])
        ctx["next"] = _next_dates(items, "start_date", lambda o: o.frequency, today)
        data = budget.load_ledger(db, ledger.owner_id)
        ctx["estimates"] = {o.id: data.paycheck_estimate(o) for o in items if o.variable}
        monthly = [(o.name, budget.monthly_equivalent(ctx["estimates"].get(o.id, o.amount), o.frequency),
                    ctx["colors"][o.id]) for o in active]
        extra["chart"] = charts.donut(monthly, "Per month")
        extra["chart_title"] = "Monthly income by source"
    elif spec.key == "bills":
        names = sorted({(o.category or "") for o in items}, key=lambda n: (n == "", n.lower()))
        ctx["colors"] = {n: (charts.SLOTS[i] if i < len(charts.SLOTS) and n else "other") for i, n in enumerate(names)}
        ctx["next"] = _next_dates(items, "next_due", lambda o: o.frequency, today)
        by_cat: dict[str, Decimal] = {}
        for o in active:
            by_cat[o.category or ""] = by_cat.get(o.category or "", Decimal(0)) + budget.monthly_equivalent(o.amount, o.frequency)
        extra["chart"] = charts.donut([(n or "Uncategorized", v, ctx["colors"][n]) for n, v in by_cat.items()], "Per month")
        extra["chart_title"] = "Monthly bills by category"
    elif spec.key == "debts":
        ctx["colors"] = charts.color_map([o.id for o in items])
        for d in items:
            r = budget.payoff_single(d.balance, d.apr, d.min_payment + (d.extra_payment or 0), today)
            ctx["payoff"][d.id] = f"paid off {r.payoff_date:%b %Y}" if r.months else "never paid off at this rate"
        extra["chart"] = charts.donut([(d.name, d.balance, ctx["colors"][d.id]) for d in active], "Owed")
        extra["chart_title"] = "What you owe"
        extra["strategies"] = [
            ("Avalanche", "Highest interest first", budget.payoff_plan(items, "avalanche", today)),
            ("Snowball", "Smallest balance first", budget.payoff_plan(items, "snowball", today)),
        ]
        extra["whatif"] = _what_if(items, today)
    elif spec.key == "categories":
        ctx["colors"] = cat_colors
        ctx["goal_names"] = {g.id: g.name for g in db.scalars(select(Goal).where(Goal.owner_id == ledger.owner_id))
                             if g.active}
        data = budget.load_ledger(db, ledger.owner_id)
        period = budget.current_period(data, today)
        ctx["period_days"] = (period.end - period.start).days + 1
        extra["chart"] = charts.donut([(c.name, c.available, cat_colors.get(c.id, "other")) for c in period.categories],
                                      "This period")
        extra["chart_title"] = "How this pay period is budgeted"
    elif spec.key == "transactions":
        ctx["colors"] = cat_colors
        with_receipts = set(db.scalars(select(Receipt.transaction_id).where(Receipt.owner_id == ledger.owner_id)))
        groups_with = {o.split_group for o in items if o.split_group and o.id in with_receipts}
        ctx["with_receipts"] = with_receipts | {o.id for o in items if o.split_group in groups_with}
        qp = request.query_params
        q, tag, biz = (qp.get("q") or "").strip()[:100], (qp.get("tag") or "").strip().lower()[:24], qp.get("business") == "1"
        extra.update(q=q, tag=tag, business=biz,
                     all_tags=sorted({t for o in items for t in o.tag_list}))
        searching = bool(q or tag or biz)
        if searching:
            items = search_transactions(items, q, tag, biz, ctx["cat_names"])
            ctx["show_dates"] = True
        month = "all" if searching else (qp.get("month") or f"{today:%Y-%m}")
        if month != "all":
            try:
                y, m = (int(x) for x in month.split("-"))
                items = [t for t in items if t.date.year == y and t.date.month == m]
                first = dt.date(y, m, 1)
                extra["month_label"] = first.strftime("%B %Y")
                prev = first - dt.timedelta(days=1)
                nxt = (first + dt.timedelta(days=32)).replace(day=1)
                extra["prev_month"] = f"{prev:%Y-%m}"
                extra["next_month"] = f"{nxt:%Y-%m}" if nxt <= today else None
            except ValueError:
                month = "all"
        extra["month"] = month
        extra["total"] = sum((t.amount for t in items), Decimal(0))
        by_cat: dict[int | None, Decimal] = {}
        for t in items:
            by_cat[t.category_id] = by_cat.get(t.category_id, Decimal(0)) + t.amount
        extra["chart"] = charts.donut(
            [(ctx["cat_names"].get(cid, "Uncategorized"), v, cat_colors.get(cid, "other")) for cid, v in by_cat.items()],
            "Spent")
        extra["chart_title"] = "Search results" if searching else f"Spending · {extra.get('month_label', 'all time')}"
        extra["searching"] = searching
        extra["result_count"] = len(items)
        items = items[:500]
        groups: list[tuple[str, list]] = []
        for t in items:
            label = nice_date(t.date, today)
            if not groups or groups[-1][0] != label:
                groups.append((label, []))
            groups[-1][1].append((t, spec.row(t, ctx)))
        extra["groups"] = groups

    elif spec.key == "accounts":
        nw = trends.record_snapshot(db, ledger.owner_id, today)
        db.commit()
        ctx["colors"] = charts.color_map([o.id for o in items])
        extra["nw"] = nw
        snaps = list(db.scalars(select(NetWorthSnapshot).where(NetWorthSnapshot.owner_id == ledger.owner_id)))
        extra["line"] = trends.history_line(snaps, today)
        extra["chart"] = charts.donut([(o.name, o.balance, ctx["colors"][o.id]) for o in active
                                       if o.kind == "asset" and o.balance > 0], "Assets")
        extra["chart_title"] = "What you own"
        extra["debts_total"] = nw.debts if nw else Decimal(0)
    elif spec.key == "income":
        year = [o for o in items if o.date.year == today.year]
        by: dict[str, Decimal] = {}
        for o in year:
            by[o.description] = by.get(o.description, Decimal(0)) + o.amount
        ordered = sorted(by.items(), key=lambda kv: -kv[1])
        extra["chart"] = charts.donut([(k, v, charts.SLOTS[i] if i < len(charts.SLOTS) else "other")
                                       for i, (k, v) in enumerate(ordered)], f"In {today.year}")
        extra["chart_title"] = f"Other income in {today.year}"
    elif spec.key == "goals":
        data = budget.load_ledger(db, ledger.owner_id)
        statuses = budget.goal_statuses(data, today)
        colors = charts.color_map([g.id for g in items])
        extra["goals"] = [(st, colors.get(st.id, "other")) for st in statuses]
        extra["inactive"] = [o for o in items if not o.active]
        extra["chart"] = charts.donut([(st.name, st.saved, colors.get(st.id, "other")) for st in statuses if st.saved > 0],
                                      "Saved")
        extra["chart_title"] = "Saved toward your goals"
        extra["goal_total"] = sum((st.target for st in statuses), Decimal(0))

    extra["rows"] = [(o, spec.row(o, ctx)) for o in items]
    return {"spec": spec, **extra}


def search_transactions(items, q: str, tag: str, business: bool, cat_names: dict) -> list:
    """Match in Python: every column is encrypted, so the database can't search them.
    Each word must appear in the description, notes, tags, category or tax line;
    a number also matches the amount exactly."""
    words = q.lower().split()
    out = []
    for t in items:
        if tag and tag not in t.tag_list:
            continue
        if business and not t.tax_line:
            continue
        line = tax.line(t.tax_line)
        hay = " ".join([t.description, t.notes or "", " ".join(t.tag_list), cat_names.get(t.category_id, "uncategorized"),
                        f"business {line.name}" if line else ""]).lower()
        ok = True
        for w in words:
            if w in hay:
                continue
            try:
                if Decimal(w.lstrip("$").replace(",", "")) == abs(t.amount):
                    continue
            except ArithmeticError:
                pass
            ok = False
            break
        if ok:
            out.append(t)
    return out


def _register(spec: Spec) -> None:
    base = f"/{spec.key}"

    @router.get(base, name=f"{spec.key}_list")
    def list_view(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
        request.state.ledger = ledger
        return render(request, "finance/list.html", _list_page(spec, request, ledger, db))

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
                          _form_ctx(spec, db, ledger, values=form_values(form), errors=[str(exc)]), 400)
        obj = spec.model(owner_id=ledger.owner_id, **values)
        if spec.on_save:
            spec.on_save(obj, values, db, ledger)
        if spec.key == "transactions":
            obj.created_by = ledger.auth.user.id
        db.add(obj)
        db.flush()
        if spec.on_form:
            try:
                spec.on_form(obj, form, db, ledger)
            except FormError as exc:
                db.rollback()
                return render(request, "finance/form.html",
                              _form_ctx(spec, db, ledger, values=form_values(form), errors=[str(exc)]), 400)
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
                          _form_ctx(spec, db, ledger, obj=obj, values=form_values(form), errors=[str(exc)]), 400)
        for k, v in values.items():
            setattr(obj, k, v)
        if spec.on_save:
            spec.on_save(obj, values, db, ledger)
        if spec.on_form:
            db.flush()
            try:
                spec.on_form(obj, form, db, ledger)
            except FormError as exc:
                db.rollback()
                obj = _get_owned(db, spec, obj_id, ledger)
                return render(request, "finance/form.html",
                              _form_ctx(spec, db, ledger, obj=obj, values=form_values(form), errors=[str(exc)]), 400)
        audit(db, f"{spec.key}.updated", request, actor=ledger.auth.user,
              target_user_id=None if ledger.is_own else ledger.owner_id, detail=f"id={obj.id}")
        db.commit()
        return redirect(base, f"{spec.singular} saved.")

    @router.post(base + "/{obj_id}/delete", dependencies=[Depends(csrf_protect)])
    def delete(obj_id: int, request: Request, ledger: Ledger = Depends(ledger_write), db: Session = Depends(get_db)):
        obj = _get_owned(db, spec, obj_id, ledger)
        kind = {"paychecks": "income", "bills": "bill", "debts": "debt"}.get(spec.key)
        if kind:
            from .occurrences import delete_for

            delete_for(db, ledger.owner_id, kind, obj.id)
        if spec.key == "transactions":
            for r in db.scalars(select(Receipt).where(Receipt.transaction_id == obj.id)):
                db.delete(r)
        if spec.key == "goals":
            for c in db.scalars(select(Category).where(Category.owner_id == ledger.owner_id)):
                if c.rollover_goal_id == obj.id:
                    c.rollover_goal_id = None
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
WHAT_IF_STEPS = [0, 25, 50, 100, 150, 200, 300, 400, 500, 750, 1000]


def _what_if(debts, today: dt.date) -> list[dict]:
    """Avalanche payoff for a range of extra monthly payments, compared with paying nothing extra."""
    if not any(d.active and d.balance > 0 for d in debts):
        return []
    base = budget.payoff_plan(debts, "avalanche", today)
    out = []
    for step in WHAT_IF_STEPS:
        r = base if step == 0 else budget.payoff_plan(debts, "avalanche", today, Decimal(step))
        out.append({
            "extra": step, "result": r,
            "months_saved": (base.months - r.months) if (base.months and r.months) else None,
            "interest_saved": (base.total_interest - r.total_interest) if base.months and r.months else None,
        })
    return out


def _greeting(ledger: Ledger) -> str:
    try:
        hour = dt.datetime.now(ZoneInfo(ledger.auth.user.timezone or "UTC")).hour
    except Exception:  # noqa: BLE001
        hour = 12
    part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
    return f"Good {part}, {ledger.auth.user.display_name.split()[0]}"


def _checklist(period: budget.Period, today: dt.date) -> list[tuple[budget.LineItem, str, bool]]:
    """Paychecks and payments this period: open items by date (overdue first), done ones last."""
    items = period.income + period.bills + period.debts
    items.sort(key=lambda i: (i.done, i.date, i.kind not in ("income", "other")))
    return [(i, nice_date(i.date, today), (not i.done and i.date < today and i.kind not in ("income", "other"))) for i in items]


@router.get("/")
def dashboard(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today = user_today(ledger)
    data = budget.load_ledger(db, ledger.owner_id)
    period = budget.current_period(data, today)
    cats = sorted(data.categories, key=lambda c: c.name.lower())
    colors = charts.color_map([c.id for c in cats])
    names = {c.id: c.name for c in cats}
    recent = sorted([t for t in data.transactions if period.start <= t.date <= period.end],
                    key=lambda t: (t.date, t.id), reverse=True)[:8]
    length = (period.end - period.start).days + 1
    elapsed = min(max((today - period.start).days + 1, 0), length)
    return render(request, "finance/dashboard.html", {
        "period": period, "today": today, "greeting": _greeting(ledger),
        "recent": [(t, nice_date(t.date, today)) for t in recent],
        "upcoming": [(i, nice_date(i.date, today)) for i in period.bills_due_soon],
        "checklist": _checklist(period, today),
        "categories": [c for c in cats if c.active],
        "cat_names": names, "colors": colors,
        "has_paychecks": bool(data.paychecks),
        "total_debt": sum((d.balance for d in data.debts if d.active), Decimal(0)),
        "period_pct": round(elapsed / length * 100) if length else 0,
        "alloc_chart": charts.allocation_donut(period),
        "spend_chart": charts.spending_donut(period, names, colors),
        "rings_chart": charts.rings(period, colors),
        "goals": _dashboard_goals(data, today),
    })


def _dashboard_goals(data: budget.LedgerData, today: dt.date) -> list[tuple[budget.GoalStatus, str]]:
    statuses = budget.goal_statuses(data, today)
    colors = charts.color_map(sorted(g.id for g in data.goals))
    statuses.sort(key=lambda st: (st.done, st.target_date or dt.date.max))
    return [(st, colors.get(st.id, "other")) for st in statuses]


# --------------------------------------------------------------------------
# Breakdowns: what's inside a slice of the Summary page's circle charts
# --------------------------------------------------------------------------
BREAKDOWN_TITLES = {"bills": "Bills", "debts": "Debt payments", "spending": "Spending",
                    "savings": "Savings", "unallocated": "Unallocated"}


@dataclass
class BreakdownRow:
    title: str
    sub: str
    amount: Decimal
    color: str = "other"
    pill: tuple[str, str] | None = None   # (text, ok|warn|bad)
    href: str | None = None
    amount_sub: str = ""


def _period_label(period: budget.Period) -> str:
    return f"{period.start:%b} {period.start.day} – {period.end:%b} {period.end.day}"


def _breakdown_ctx(ledger: Ledger, db: Session):
    today = user_today(ledger)
    data = budget.load_ledger(db, ledger.owner_id)
    period = budget.current_period(data, today)
    cats = sorted(data.categories, key=lambda c: c.name.lower())
    return today, data, period, charts.color_map([c.id for c in cats])


def _item_rows(items: list[budget.LineItem], today: dt.date, colors: dict[int, str]) -> list[BreakdownRow]:
    rows = []
    for i in sorted(items, key=lambda i: (i.date, i.name.lower())):
        if i.done:
            pill = ("Paid", "ok")
        elif i.date < today:
            pill = ("Overdue", "bad")
        else:
            pill = ("Not paid", "warn")
        rows.append(BreakdownRow(i.name, f"Due {nice_date(i.date, today)}", i.amount, colors.get(i.ref_id, "other"), pill))
    return rows


@router.get("/breakdown/{part}")
def breakdown(part: str, request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    if part not in BREAKDOWN_TITLES:
        raise HTTPException(404)
    request.state.ledger = ledger
    today, data, period, cat_colors = _breakdown_ctx(ledger, db)
    rows: list[BreakdownRow] = []
    note, link = "", None
    if part == "bills":
        colors = charts.color_map([b.id for b in data.bills])
        rows = _item_rows(period.bills, today, colors)
        total = period.bills_total
        paid = sum((i.amount for i in period.bills if i.done), Decimal(0))
        sub = f"${paid:,.2f} paid · ${total - paid:,.2f} left to pay" if rows else ""
        link = ("/bills", "All bills")
    elif part == "debts":
        colors = charts.color_map([d.id for d in data.debts])
        balances = {d.id: d.balance for d in data.debts}
        rows = _item_rows(period.debts, today, colors)
        for r, i in zip(rows, sorted(period.debts, key=lambda i: (i.date, i.name.lower())), strict=True):
            r.amount_sub = f"${budget.money(balances.get(i.ref_id, 0)):,.2f} owed"
        total = period.debts_total
        sub = ""
        link = ("/debts", "All debts")
    elif part in ("spending", "savings"):
        kind = "spending" if part == "spending" else "savings"
        goals = {}
        for g in data.goals:
            if g.active and g.category_id:
                goals.setdefault(g.category_id, []).append(g.name)
        lines = sorted((c for c in period.categories if c.kind == kind), key=lambda c: -c.available)
        for c in lines:
            if kind == "spending":
                left = c.remaining
                pill = (f"${abs(left):,.2f} over", "bad") if left < 0 else None
                rows.append(BreakdownRow(c.name, f"Spent ${c.spent:,.2f} · ${left:,.2f} left" if left >= 0
                                         else f"Spent ${c.spent:,.2f}", c.available, cat_colors.get(c.id, "other"),
                                         pill, f"/breakdown/category/{c.id}", "budgeted"))
            else:
                feeds = goals.get(c.id)
                rows.append(BreakdownRow(c.name, f"Goes to {', '.join(feeds)}" if feeds else "Set aside each paycheck",
                                         c.allocated, cat_colors.get(c.id, "other")))
        total = sum((r.amount for r in rows), Decimal(0))
        spent = sum((c.spent for c in lines), Decimal(0))
        sub = f"${spent:,.2f} spent so far" if kind == "spending" and rows else ""
        link = ("/categories", "Edit budget")
    else:
        total = period.unallocated
        rows = [
            BreakdownRow("Income", "Paychecks and other income", period.income_total, "rest"),
            BreakdownRow("Bills", "", -period.bills_total, "bills"),
            BreakdownRow("Debt payments", "", -period.debts_total, "debts"),
            BreakdownRow("Spending budget", "", -period.spending_alloc_total, "spend"),
            BreakdownRow("Savings", "", -period.savings_total, "save"),
        ]
        sub = ""
        note = ("Money from this pay period that isn't budgeted to anything yet. Give it a job by adding a "
                "category or raising one." if total > 0 else
                "You've budgeted more than this pay period brings in. Lower a category to balance it."
                if total < 0 else "Every dollar of this pay period has a job.")
        link = ("/categories", "Edit budget")
    chart = None
    if part != "unallocated" and len(rows) > 1:
        chart = charts.donut([(r.title, r.amount, r.color) for r in rows], BREAKDOWN_TITLES[part], total)
    return render(request, "finance/breakdown.html", {
        "title": BREAKDOWN_TITLES[part], "total": total, "sub": sub, "rows": rows, "chart": chart,
        "note": note, "link": link, "period_label": _period_label(period), "meter": None,
        "empty": f"No {BREAKDOWN_TITLES[part].lower()} this pay period.",
    })


@router.get("/breakdown/category/{key}")
def breakdown_category(key: str, request: Request, ledger: Ledger = Depends(ledger_read),
                       db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today, data, period, cat_colors = _breakdown_ctx(ledger, db)
    lines = {c.id: c for c in period.categories}
    if key == "none":
        line, title = None, "Uncategorized"
        match = lambda t: t.category_id not in lines  # noqa: E731
    elif key.isdigit() and int(key) in lines:
        line = lines[int(key)]
        title = line.name
        match = lambda t: t.category_id == line.id  # noqa: E731
    else:
        raise HTTPException(404)
    txs = sorted((t for t in data.transactions if period.start <= t.date <= period.end and match(t)),
                 key=lambda t: (t.date, t.id), reverse=True)
    spent = sum((t.amount for t in txs), Decimal(0))
    rows = [BreakdownRow(t.description, nice_date(t.date, today), t.amount, cat_colors.get(t.category_id, "other"),
                         href=f"/transactions/{t.id}/edit" if ledger.can_write else None) for t in txs]
    meter, sub = None, f"{len(txs)} expense{'s' if len(txs) != 1 else ''}"
    if line is not None and line.available > 0:
        left = line.available - spent
        sub = (f"${spent:,.2f} of ${line.available:,.2f} used · " +
               (f"${left:,.2f} left" if left >= 0 else f"${-left:,.2f} over"))
        meter = (min(100, round(spent / line.available * 100)), left < 0)
    return render(request, "finance/breakdown.html", {
        "title": title, "total": spent, "sub": sub, "rows": rows, "chart": None, "note": "",
        "link": ("/transactions", "All expenses"), "period_label": _period_label(period), "meter": meter,
        "empty": "No expenses in this category this pay period.", "money_sub": True,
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
    periods = budget.forecast(data, today, count)
    sums: dict[str, list] = {}
    for p in periods:
        for label, value, color in charts.allocation_items(p):
            entry = sums.setdefault(label, [Decimal(0), color])
            entry[0] += value
    n = len(periods) or 1
    avg = charts.donut([(lbl, v / n, col) for lbl, (v, col) in sums.items()], "Avg. paycheck",
                       sum((p.income_total for p in periods), Decimal(0)) / n)
    return render(request, "finance/plan.html", {
        "periods": periods, "count": count, "bars": charts.plan_bars(periods), "avg_chart": avg, "today": today,
        "shortfalls": sum(1 for p in periods if p.is_shortfall or p.unallocated < 0),
    })


@router.get("/subscriptions")
def subscriptions(request: Request, ledger: Ledger = Depends(ledger_read), db: Session = Depends(get_db)):
    request.state.ledger = ledger
    today = user_today(ledger)
    subs = sorted((b for b in db.scalars(select(Bill).where(Bill.owner_id == ledger.owner_id)) if b.subscription),
                  key=lambda b: (not b.active, -budget.monthly_equivalent(b.amount, b.frequency), b.name.lower()))
    colors = charts.color_map([b.id for b in subs])
    nxt = _next_dates(subs, "next_due", lambda o: o.frequency, today)
    rows = []
    for b in subs:
        monthly = budget.money(budget.monthly_equivalent(b.amount, b.frequency))
        rows.append({"bill": b, "monthly": monthly, "yearly": budget.money(monthly * 12),
                     "next": nice_date(nxt.get(b.id, b.next_due), today), "color": colors.get(b.id, "other"),
                     "freq": budget.BILL_FREQUENCIES.get(b.frequency, b.frequency)})
    active = [r for r in rows if r["bill"].active]
    monthly_total = sum((r["monthly"] for r in active), Decimal(0))
    soon = [r for r in active if 0 <= (nxt.get(r["bill"].id, r["bill"].next_due) - today).days <= 7]
    return render(request, "finance/subscriptions.html", {
        "rows": rows, "monthly_total": monthly_total, "yearly_total": monthly_total * 12, "soon": soon,
        "chart": charts.donut([(r["bill"].name, r["monthly"], r["color"]) for r in active], "Per month"),
    })
