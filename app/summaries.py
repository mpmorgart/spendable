"""Weekly and monthly summary emails, and the alerts-only email."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import alerts, budget, tax
from .budget import ZERO, money
from .models import Category, NetWorthSnapshot, User
from .trends import month_start

# Category colors for email (no CSS variables in mail clients); matches the app's c1..c7 slots.
EMAIL_SLOTS = ["#007aff", "#ff9500", "#af52de", "#34c759", "#ff2d55", "#30b0c7", "#ffcc00"]


def _cat_rows(transactions, cats: list[Category], limit: int = 6) -> list[dict]:
    ids = sorted(c.id for c in cats)
    color = {cid: EMAIL_SLOTS[i] if i < len(EMAIL_SLOTS) else "#8e8e93" for i, cid in enumerate(ids)}
    names = {c.id: c.name for c in cats}
    by: dict[int | None, Decimal] = {}
    for t in transactions:
        by[t.category_id] = by.get(t.category_id, ZERO) + t.amount
    rows = sorted(((names.get(k, "Uncategorized"), v, color.get(k, "#8e8e93")) for k, v in by.items() if v > 0),
                  key=lambda r: -r[1])
    if len(rows) > limit:
        rest = sum((r[1] for r in rows[limit - 1:]), ZERO)
        rows = rows[:limit - 1] + [("Everything else", rest, "#8e8e93")]
    top = max([r[1] for r in rows] + [Decimal(1)])
    return [{"name": n, "value": money(v), "color": c, "pct": max(round(float(v / top * 100)), 2)} for n, v, c in rows]


def _goals(data: budget.LedgerData, today: dt.date) -> list[dict]:
    return [{"name": g.name, "pct": g.pct, "saved": g.saved, "target": g.target, "done": g.done}
            for g in budget.goal_statuses(data, today)][:4]


def _scheduled(data: budget.LedgerData, start: dt.date, end: dt.date):
    """Income, bills and debt payments dated in [start, end]: actual amounts where logged."""
    income = bills = ZERO
    for p in data.paychecks:
        if p.active:
            for d in budget.occurrences(p.frequency, p.start_date, start, end, p.second_day):
                rec = data.done.get(("income", p.id, d))
                income += rec.amount if rec else (data.paycheck_estimate(p) if p.variable else p.amount)
    for b in data.bills:
        if b.active:
            for d in budget.occurrences(b.frequency, b.next_due, start, end):
                rec = data.done.get(("bill", b.id, d))
                bills += rec.amount if rec else b.amount
    for debt in data.debts:
        if debt.active:
            for d in budget.occurrences("monthly", debt.next_due, start, end):
                rec = data.done.get(("debt", debt.id, d))
                bills += rec.amount if rec else money(debt.min_payment + (debt.extra_payment or 0))
    return money(income), money(bills)


def _base(user: User, today: dt.date, kind: str) -> dict:
    return {"kind": kind, "user": user, "today": today, "alerts": [], "categories": [], "biggest": [],
            "upcoming": [], "goals": [], "stats": [], "notes": [], "hero_note": ""}


def weekly(db: Session, user: User, today: dt.date) -> tuple[str, dict]:
    """The 7 days ending yesterday, compared with the 7 days before."""
    data = budget.load_ledger(db, user.id)
    end = today - dt.timedelta(days=1)
    start = end - dt.timedelta(days=6)
    week = [t for t in data.transactions if start <= t.date <= end]
    prev = [t for t in data.transactions if start - dt.timedelta(days=7) <= t.date < start]
    spent = money(sum((t.amount for t in week), ZERO))
    before = money(sum((t.amount for t in prev), ZERO))
    ctx = _base(user, today, "weekly")
    period = budget.current_period(data, today)
    ctx.update(
        title="Your week", subtitle=f"{start:%b %-d} – {end:%b %-d}",
        hero_label="Spent this week", hero_value=spent,
        categories=_cat_rows(week, data.categories),
        biggest=sorted(((t.description, t.date, money(t.amount)) for t in week if t.amount > 0), key=lambda r: -r[2])[:3],
        upcoming=[(i.name, i.date, i.amount) for i in period.bills_due_soon
                  if not i.done and i.date <= today + dt.timedelta(days=7)],
        goals=_goals(data, today),
        stats=[("Week before", before), ("Available now", period.available_to_spend),
               ("Days left in period", period.days_left)],
    )
    if before > 0:
        diff = spent - before
        pct = abs(diff) / before * 100
        ctx["hero_note"] = (f"{pct:.0f}% {'more' if diff > 0 else 'less'} than the week before"
                            if pct >= 1 else "About the same as the week before")
    paid = [o for o in data.occurrences if o.kind in ("bill", "debt") and start <= o.done_on <= end]
    if paid:
        ctx["notes"].append(f"You marked {len(paid)} bill{'s' if len(paid) != 1 else ''} paid "
                            f"(${sum((o.amount for o in paid), ZERO):,.2f}).")
    biz = [t for t in week if t.tax_line]
    if biz:
        ctx["notes"].append(f"Business expenses this week: ${sum((t.amount for t in biz), ZERO):,.2f}.")
    subject = f"Your week: ${spent:,.2f} spent"
    return subject, ctx


def monthly(db: Session, user: User, today: dt.date) -> tuple[str, dict]:
    """Last calendar month."""
    data = budget.load_ledger(db, user.id)
    start = month_start(today, 1)
    end = month_start(today) - dt.timedelta(days=1)
    month = [t for t in data.transactions if start <= t.date <= end]
    spent = money(sum((t.amount for t in month), ZERO))
    prior = []
    for back in (2, 3, 4):
        s = month_start(today, back)
        e = month_start(today, back - 1) - dt.timedelta(days=1)
        v = sum((t.amount for t in data.transactions if s <= t.date <= e), ZERO)
        if v:
            prior.append(v)
    avg = money(sum(prior, ZERO) / len(prior)) if prior else None
    income, bills = _scheduled(data, start, end)
    left = income - bills - spent
    ctx = _base(user, today, "monthly")
    ctx.update(
        title=f"{start:%B} in review", subtitle=f"{start:%B %Y}",
        hero_label="Left over after bills and spending", hero_value=money(left),
        categories=_cat_rows(month, data.categories, 7),
        biggest=sorted(((t.description, t.date, money(t.amount)) for t in month if t.amount > 0), key=lambda r: -r[2])[:3],
        goals=_goals(data, today),
        stats=[("Income", income), ("Bills & debts", bills), ("Spending", spent)],
    )
    if avg:
        diff = spent - avg
        ctx["hero_note"] = (f"Spending was ${abs(diff):,.0f} {'above' if diff > 0 else 'below'} your "
                            f"3-month average of ${avg:,.0f}.")
    snaps = sorted(db.scalars(select(NetWorthSnapshot).where(NetWorthSnapshot.owner_id == user.id)),
                   key=lambda s: s.day)
    first = next((s for s in snaps if s.day >= start), None)
    last = next((s for s in reversed(snaps) if s.day <= end), None)
    if first and last and first is not last:
        change = (last.assets - last.liabilities) - (first.assets - first.liabilities)
        ctx["notes"].append(f"Net worth {'rose' if change >= 0 else 'fell'} ${abs(change):,.2f} to "
                            f"${last.assets - last.liabilities:,.2f}.")
    biz = [t for t in month if t.tax_line]
    if biz:
        by_line: dict[str, Decimal] = {}
        for t in biz:
            by_line[t.tax_line] = by_line.get(t.tax_line, ZERO) + t.amount
        top = max(by_line.items(), key=lambda kv: kv[1])
        line = tax.line(top[0])
        ctx["notes"].append(f"Business expenses: ${sum(by_line.values(), ZERO):,.2f}, most of it "
                            f"{line.name.lower() if line else 'other'} (${top[1]:,.2f}). "
                            "The tax export has the full breakdown.")
    word = "left over" if left >= 0 else "short"
    subject = f"{start:%B} in review: ${abs(left):,.2f} {word}"
    return subject, ctx


def alert_email(db: Session, user: User, today: dt.date) -> tuple[str, dict] | None:
    data = budget.load_ledger(db, user.id)
    period = budget.current_period(data, today)
    found = alerts.for_ledger(data, today, period)
    if not found:
        return None
    ctx = _base(user, today, "alerts")
    ctx.update(title="Heads up", subtitle=today.strftime("%A, %B %-d"), alerts=found,
               hero_label="Available to spend", hero_value=period.available_to_spend,
               hero_note=(f"About ${period.daily_allowance:,.2f} a day for {period.days_left} days"
                          if period.available_to_spend > 0 else
                          f"Over for this pay period, with {period.days_left} days to go"))
    subject = found[0].title if len(found) == 1 else f"{found[0].title} (+{len(found) - 1} more)"
    return subject, ctx
