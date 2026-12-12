"""Spending trends over months, and net worth over time."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .budget import ZERO, money
from .models import Account, Debt, NetWorthSnapshot, Transaction

ACCOUNT_TYPES = {
    "cash": "Checking & cash",
    "savings": "Savings",
    "investment": "Investments",
    "retirement": "Retirement",
    "property": "Home & property",
    "vehicle": "Vehicle",
    "loan": "Loan or mortgage",
    "other": "Other",
}


def month_start(d: dt.date, back: int = 0) -> dt.date:
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return dt.date(y, m, 1)


def pct_class(v: Decimal | float, top: Decimal | float) -> int:
    """0-100, for the h-NN / b-NN height classes (charts are sized by class: the CSP allows no inline styles)."""
    if not top or top <= 0 or v <= 0:
        return 0
    return max(1, min(100, round(float(v) / float(top) * 100)))


# ---------------------------------------------------------------------------
# Spending trends
# ---------------------------------------------------------------------------
@dataclass
class MonthBar:
    start: dt.date
    total: Decimal
    current: bool = False
    h: int = 0

    @property
    def label(self) -> str:
        return self.start.strftime("%b")


@dataclass
class CategoryTrend:
    name: str
    color: str
    this_month: Decimal
    average: Decimal                 # of the previous 3 months
    history: list[Decimal] = field(default_factory=list)  # last 6 months, oldest first
    spark: str = ""                  # SVG polyline points

    @property
    def change(self) -> Decimal:
        return self.this_month - self.average


@dataclass
class Trends:
    months: list[MonthBar]
    average: Decimal                 # average of complete months shown
    avg_b: int
    categories: list[CategoryTrend]
    pace: Decimal                    # this month's spending projected to month end
    insights: list[str]


def spending_trends(transactions: list[Transaction], names: dict[int, str], colors: dict[int, str],
                    today: dt.date, months: int = 12) -> Trends:
    starts = [month_start(today, i) for i in range(months - 1, -1, -1)]
    totals = {s: ZERO for s in starts}
    by_cat: dict[int | None, dict[dt.date, Decimal]] = {}
    first = starts[0]
    for t in transactions:
        if t.date < first or t.date > today:
            continue
        m = t.date.replace(day=1)
        totals[m] += t.amount
        by_cat.setdefault(t.category_id, {}).setdefault(m, ZERO)
        by_cat[t.category_id][m] += t.amount

    # Only months with any spending count toward the average (new users have empty history).
    complete = [totals[s] for s in starts[:-1] if totals[s] != 0]
    average = money(sum(complete, ZERO) / len(complete)) if complete else ZERO
    top = max([v for v in totals.values()] + [average, Decimal(1)])
    bars = [MonthBar(s, money(totals[s]), s == starts[-1], pct_class(totals[s], top)) for s in starts]

    this = starts[-1]
    prev3 = starts[-4:-1]
    six = starts[-6:]
    cats = []
    for cid, hist in by_cat.items():
        cur = hist.get(this, ZERO)
        past = [hist.get(s, ZERO) for s in prev3]
        avg = money(sum(past, ZERO) / 3)
        if cur == 0 and avg == 0:
            continue
        series = [hist.get(s, ZERO) for s in six]
        cats.append(CategoryTrend(names.get(cid, "Uncategorized"), colors.get(cid, "other"), money(cur), avg,
                                  series, _spark(series)))
    cats.sort(key=lambda c: -max(c.this_month, c.average))

    days = (dt.date(this.year + (this.month == 12), this.month % 12 + 1, 1) - this).days
    spent_now = totals[this]
    pace = money(spent_now / today.day * days) if today.day else ZERO
    return Trends(bars, average, pct_class(average, top), cats, pace, _insights(bars, average, pace, cats, today))


def _spark(series: list[Decimal]) -> str:
    top = max(series + [Decimal(1)])
    n = max(len(series) - 1, 1)
    return " ".join(f"{i * 100 / n:.1f},{30 - float(v / top) * 26 - 2:.1f}" for i, v in enumerate(series))


def _insights(bars: list[MonthBar], average: Decimal, pace: Decimal, cats: list[CategoryTrend],
              today: dt.date) -> list[str]:
    out = []
    if average > 0 and bars[-1].total > 0 and today.day >= 5:
        diff = pace - average
        pct = abs(diff) / average * 100
        if pct >= 10:
            word = "more" if diff > 0 else "less"
            out.append(f"At this pace you'll spend about ${pace:,.0f} in {today:%B}, "
                       f"{pct:.0f}% {word} than your usual ${average:,.0f}.")
        else:
            out.append(f"You're on pace for about ${pace:,.0f} in {today:%B}, close to your usual ${average:,.0f}.")
    ups = sorted((c for c in cats if c.average > 0 and c.change > 0), key=lambda c: -c.change)
    if ups and ups[0].change >= 25:
        c = ups[0]
        out.append(f"{c.name} is up ${c.change:,.0f} on your 3-month average.")
    downs = sorted((c for c in cats if c.average > 0 and c.change < 0 and bars[-1].current and today.day > 20),
                   key=lambda c: c.change)
    if downs and downs[0].change <= -25:
        c = downs[0]
        out.append(f"Nice: {c.name} is down ${-c.change:,.0f} on your 3-month average.")
    return out


# ---------------------------------------------------------------------------
# Net worth
# ---------------------------------------------------------------------------
@dataclass
class NetWorth:
    assets: Decimal
    liabilities: Decimal               # accounts owed + active debts
    debts: Decimal

    @property
    def net(self) -> Decimal:
        return self.assets - self.liabilities


def net_worth(accounts: list[Account], debts: list[Debt]) -> NetWorth:
    assets = sum((a.balance for a in accounts if a.active and a.kind == "asset"), ZERO)
    owed = sum((a.balance for a in accounts if a.active and a.kind == "liability"), ZERO)
    debt = sum((d.balance for d in debts if d.active), ZERO)
    return NetWorth(money(assets), money(owed + debt), money(debt))


def record_snapshot(db: Session, owner_id: int, today: dt.date) -> NetWorth | None:
    """Store today's totals (one row per day, updated in place). Returns None when
    there is nothing to track yet."""
    accounts = list(db.scalars(select(Account).where(Account.owner_id == owner_id)))
    debts = list(db.scalars(select(Debt).where(Debt.owner_id == owner_id)))
    if not accounts and not debts:
        return None
    nw = net_worth(accounts, debts)
    snaps = list(db.scalars(select(NetWorthSnapshot).where(NetWorthSnapshot.owner_id == owner_id)))
    row = next((s for s in snaps if s.day == today), None)  # dates are encrypted: match in Python
    if row is None:
        db.add(NetWorthSnapshot(owner_id=owner_id, day=today, assets=nw.assets, liabilities=nw.liabilities))
    elif row.assets != nw.assets or row.liabilities != nw.liabilities:
        row.assets, row.liabilities = nw.assets, nw.liabilities
    return nw


@dataclass
class LinePoint:
    day: dt.date
    value: Decimal
    x: float
    y: float


def history_line(snaps: list[NetWorthSnapshot], today: dt.date, days: int = 365) -> dict:
    """Points for the net worth line, in a 0-100 x 0-100 box (the SVG stretches to fit;
    strokes don't scale)."""
    since = today - dt.timedelta(days=days)
    rows = sorted((s for s in snaps if since <= s.day <= today), key=lambda s: s.day)
    if len(rows) < 2:
        return {"points": [], "path": "", "area": ""}
    vals = [s.assets - s.liabilities for s in rows]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * Decimal("0.1") or abs(hi) * Decimal("0.1") or Decimal(1)
    lo, hi = lo - pad, hi + pad
    span_days = max((rows[-1].day - rows[0].day).days, 1)
    pts = []
    for s, v in zip(rows, vals, strict=True):
        x = (s.day - rows[0].day).days / span_days * 100
        y = 100 - float((v - lo) / (hi - lo)) * 100
        pts.append(LinePoint(s.day, money(v), round(x, 2), round(y, 2)))
    path = " ".join(f"{p.x},{p.y}" for p in pts)
    zero = None
    if lo < 0 < hi:
        zero = round(100 - float((0 - lo) / (hi - lo)) * 100, 2)
    return {"points": pts, "path": path, "area": f"0,100 {path} 100,100", "zero": zero,
            "first": rows[0].day, "last": rows[-1].day,
            "change": money(vals[-1] - vals[0])}
