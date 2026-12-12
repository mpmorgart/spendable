"""Things worth telling someone about today: spending ahead of pace, an envelope
over budget, bills overdue or due tomorrow. Used by the daily email, the
alert-only email and push notifications."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import budget


@dataclass
class Alert:
    key: str     # stable id, so the same alert is only pushed once
    level: str   # "warn" | "info"
    title: str
    body: str
    url: str = "/"


def period_progress(period: budget.Period, today: dt.date) -> float:
    days = (period.end - period.start).days + 1
    return min(max(((today - period.start).days + 1) / days, 0), 1) if days > 0 else 1


def for_ledger(data: budget.LedgerData, today: dt.date, period: budget.Period | None = None) -> list[Alert]:
    """Alerts for the current pay period, plus bills from the month before it that
    were never marked paid."""
    period = period or budget.current_period(data, today)
    earlier = budget.build_period(data, period.start - dt.timedelta(days=31), period.start - dt.timedelta(days=1), today)
    # Only for bills you mark paid: otherwise anyone who doesn't use "mark paid" would be nagged forever.
    tracked = {(o.kind, o.ref_id) for o in data.occurrences}
    return compute(period, today, extra_open=[i for i in earlier.bills_open if (i.kind, i.ref_id) in tracked])


def compute(period: budget.Period, today: dt.date, extra_open: list | None = None) -> list[Alert]:
    out: list[Alert] = []
    pstart = period.start.isoformat()

    if period.is_shortfall:
        out.append(Alert(f"shortfall:{pstart}", "warn", "Paycheck doesn't cover everything",
                         f"Bills, debt payments and savings this pay period are ${-period.spendable:,.2f} more "
                         "than your income.", "/plan"))

    budget_money = period.spendable + period.carry_total
    progress = period_progress(period, today)
    if budget_money > 0 and period.spent > 0:
        used = float(period.spent / budget_money)
        if used >= 1:
            out.append(Alert(f"overspent:{pstart}", "warn", "You've spent all your spending money",
                             f"You're ${-period.available_to_spend:,.2f} over for this pay period, with "
                             f"{period.days_left} day{'s' if period.days_left != 1 else ''} to go.", "/"))
        elif used - progress >= 0.15 and period.days_left > 1:
            out.append(Alert(f"pace:{pstart}:{int(used * 10)}", "warn", "Spending is ahead of pace",
                             f"You've used {used:.0%} of this pay period's spending money and {progress:.0%} of "
                             f"the period has passed. About ${period.daily_allowance:,.2f} a day keeps you on "
                             "track.", "/"))

    for c in period.categories:
        if c.kind == "spending" and c.available > 0 and c.remaining < 0:
            out.append(Alert(f"envelope:{c.id}:{pstart}", "warn", f"{c.name} is over budget",
                             f"You've spent ${c.spent:,.2f} of ${c.available:,.2f}, "
                             f"${-c.remaining:,.2f} over.", "/categories"))

    for i in (extra_open or []) + period.bills_open:
        if i.date < today and "autopay" not in i.note:
            out.append(Alert(f"overdue:{i.kind}:{i.ref_id}:{i.date.isoformat()}", "warn", f"{i.name} is past due",
                             f"${i.amount:,.2f} was due {i.date:%b %-d}. Mark it paid once it's done.", "/"))
        elif i.date == today + dt.timedelta(days=1) and "autopay" not in i.note:
            out.append(Alert(f"due:{i.kind}:{i.ref_id}:{i.date.isoformat()}", "info", f"{i.name} is due tomorrow",
                             f"${i.amount:,.2f} due {i.date:%a, %b %-d}.", "/"))
    return out
