"""Budget engine: schedules, pay periods, safe-to-spend and debt payoff.

Pay periods run from one paycheck date up to the day before the next paycheck
(across all of a user's active paychecks). For every period the engine works out:

    income
  - bills due in the period
  - debt payments due in the period
  - savings allocations
  = money available for spending (spending envelopes + unallocated)
  - what has already been spent this period
  = AVAILABLE TO SPEND
"""
from __future__ import annotations

import calendar
import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Bill, Category, Debt, Goal, Occurrence, OtherIncome, Paycheck, Transaction

ZERO = Decimal("0")
CENT = Decimal("0.01")

PAYCHECK_FREQUENCIES = {
    "weekly": "Weekly",
    "biweekly": "Every 2 weeks",
    "semimonthly": "Twice a month",
    "monthly": "Monthly",
    "once": "One time",
}
BILL_FREQUENCIES = {
    "weekly": "Weekly",
    "biweekly": "Every 2 weeks",
    "monthly": "Monthly",
    "quarterly": "Every 3 months",
    "semiannual": "Every 6 months",
    "yearly": "Yearly",
    "once": "One time",
}
_INTERVAL_DAYS = {"weekly": 7, "biweekly": 14}

# How many times a month each schedule occurs on average (one-time items count as 0).
MONTHLY_FACTOR = {
    "weekly": Decimal(52) / 12, "biweekly": Decimal(26) / 12, "semimonthly": Decimal(2),
    "monthly": Decimal(1), "quarterly": Decimal(1) / 3, "semiannual": Decimal(1) / 6,
    "yearly": Decimal(1) / 12, "once": Decimal(0),
}


def monthly_equivalent(amount, frequency: str) -> Decimal:
    return money(Decimal(amount) * MONTHLY_FACTOR.get(frequency, Decimal(0)))


_INTERVAL_MONTHS = {"monthly": 1, "quarterly": 3, "semiannual": 6, "yearly": 12}


def money(v) -> Decimal:
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


def _add_months(anchor: dt.date, months: int) -> dt.date:
    idx = anchor.year * 12 + (anchor.month - 1) + months
    year, month = divmod(idx, 12)
    month += 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return dt.date(year, month, day)


def _clamp_day(year: int, month: int, day: int) -> dt.date:
    return dt.date(year, month, min(day, calendar.monthrange(year, month)[1]))


def occurrences(
    frequency: str,
    anchor: dt.date,
    start: dt.date,
    end: dt.date,
    second_day: int | None = None,
) -> list[dt.date]:
    """All dates in [start, end] on the schedule that passes through `anchor`.

    The anchor is any date known to be on the schedule; dates before and after it
    are both generated, so entering last month's due date works as well as next
    month's.
    """
    if start > end:
        return []
    if frequency == "once":
        return [anchor] if start <= anchor <= end else []

    if frequency in _INTERVAL_DAYS:
        step = _INTERVAL_DAYS[frequency]
        k = (start - anchor).days // step
        d = anchor + dt.timedelta(days=k * step)
        out = []
        while d <= end:
            if d >= start:
                out.append(d)
            d += dt.timedelta(days=step)
        return out

    if frequency in _INTERVAL_MONTHS:
        step = _INTERVAL_MONTHS[frequency]
        month_diff = (start.year - anchor.year) * 12 + (start.month - anchor.month)
        k = (month_diff // step) - 1
        out = []
        while True:
            d = _add_months(anchor, k * step)
            if d > end:
                break
            if d >= start:
                out.append(d)
            k += 1
        return out

    if frequency == "semimonthly":
        d1 = anchor.day
        if second_day:
            d2 = second_day
        else:
            d2 = d1 + 15 if d1 <= 16 else d1 - 15
        days = sorted({d1, d2})
        out = []
        y, m = start.year, start.month
        while dt.date(y, m, 1) <= end:
            for day in days:
                d = _clamp_day(y, m, day)
                if start <= d <= end and d not in out:
                    out.append(d)
            m += 1
            if m > 12:
                y, m = y + 1, 1
        return sorted(out)

    raise ValueError(f"Unknown frequency {frequency!r}")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
@dataclass
class LedgerData:
    paychecks: list[Paycheck]
    bills: list[Bill]
    debts: list[Debt]
    categories: list[Category]
    transactions: list[Transaction]
    occurrences: list[Occurrence] = field(default_factory=list)
    goals: list[Goal] = field(default_factory=list)
    other_income: list[OtherIncome] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._periods: dict[tuple[dt.date, dt.date], Period] = {}
        self.done: dict[tuple[str, int, dt.date], Occurrence] = {
            (o.kind, o.ref_id, o.due_date): o for o in self.occurrences
        }
        self._estimates: dict[int, Decimal] = {}

    def paycheck_estimate(self, p: Paycheck) -> Decimal:
        """Expected amount of a variable paycheck: the average of its last three logged paydays."""
        if p.id not in self._estimates:
            logged = sorted((o for o in self.occurrences if o.kind == "income" and o.ref_id == p.id),
                            key=lambda o: o.due_date)[-3:]
            self._estimates[p.id] = (money(sum((o.amount for o in logged), ZERO) / len(logged))
                                     if logged else money(p.amount))
        return self._estimates[p.id]


def load_ledger(db: Session, owner_id: int) -> LedgerData:
    def all_(model):
        return list(db.scalars(select(model).where(model.owner_id == owner_id)))

    return LedgerData(
        paychecks=all_(Paycheck),
        bills=all_(Bill),
        debts=all_(Debt),
        categories=all_(Category),
        transactions=all_(Transaction),
        occurrences=all_(Occurrence),
        goals=all_(Goal),
        other_income=all_(OtherIncome),
    )


# ---------------------------------------------------------------------------
# Pay periods
# ---------------------------------------------------------------------------
@dataclass
class LineItem:
    name: str
    date: dt.date
    amount: Decimal
    ref_id: int | None = None
    note: str = ""
    kind: str = ""          # income | other (one-off income) | bill | debt
    done: bool = False      # paid (bills, debts) or received (income)
    scheduled: Decimal = ZERO
    estimated: bool = False  # variable pay not logged yet

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.ref_id}:{self.date.isoformat()}"


@dataclass
class CategoryLine:
    id: int
    name: str
    kind: str
    allocated: Decimal
    spent: Decimal = ZERO
    carry: Decimal = ZERO  # leftover (or overspending) rolled over from earlier periods
    rollover: bool = False

    @property
    def available(self) -> Decimal:
        return self.allocated + self.carry

    @property
    def remaining(self) -> Decimal:
        return self.available - self.spent


@dataclass
class Period:
    start: dt.date
    end: dt.date
    income: list[LineItem] = field(default_factory=list)
    bills: list[LineItem] = field(default_factory=list)
    debts: list[LineItem] = field(default_factory=list)
    categories: list[CategoryLine] = field(default_factory=list)
    spent: Decimal = ZERO
    uncategorized_spent: Decimal = ZERO
    today: dt.date | None = None

    @property
    def income_total(self) -> Decimal:
        return sum((i.amount for i in self.income), ZERO)

    @property
    def bills_total(self) -> Decimal:
        return sum((i.amount for i in self.bills), ZERO)

    @property
    def debts_total(self) -> Decimal:
        return sum((i.amount for i in self.debts), ZERO)

    @property
    def savings_total(self) -> Decimal:
        return sum((c.allocated for c in self.categories if c.kind == "savings"), ZERO)

    @property
    def spending_alloc_total(self) -> Decimal:
        return sum((c.allocated for c in self.categories if c.kind == "spending"), ZERO)

    @property
    def carry_total(self) -> Decimal:
        """Money rolled over into spending envelopes from earlier periods."""
        return sum((c.carry for c in self.categories if c.kind == "spending"), ZERO)

    @property
    def bills_open(self) -> list[LineItem]:
        return [i for i in self.bills + self.debts if not i.done]

    @property
    def left_to_pay(self) -> Decimal:
        return sum((i.amount for i in self.bills_open), ZERO)

    @property
    def overdue(self) -> list[LineItem]:
        today = self.today or dt.date.today()
        return [i for i in self.bills_open if i.date < today]

    @property
    def obligations_total(self) -> Decimal:
        return self.bills_total + self.debts_total + self.savings_total

    @property
    def unallocated(self) -> Decimal:
        """Income left after bills, debts and every envelope is funded."""
        return self.income_total - self.obligations_total - self.spending_alloc_total

    @property
    def spendable(self) -> Decimal:
        return self.income_total - self.obligations_total

    @property
    def available_to_spend(self) -> Decimal:
        return self.spendable + self.carry_total - self.spent

    @property
    def days_left(self) -> int:
        today = self.today or dt.date.today()
        if today < self.start:
            return (self.end - self.start).days + 1
        return max((self.end - today).days + 1, 0)

    @property
    def daily_allowance(self) -> Decimal:
        if self.days_left <= 0 or self.available_to_spend <= 0:
            return ZERO
        return money(self.available_to_spend / self.days_left)

    @property
    def is_shortfall(self) -> bool:
        return self.spendable < 0

    @property
    def bills_due_soon(self) -> list[LineItem]:
        today = self.today or dt.date.today()
        return sorted(
            [i for i in self.bills + self.debts if i.date >= today], key=lambda i: i.date
        )


def pay_dates(data: LedgerData, start: dt.date, end: dt.date) -> list[dt.date]:
    dates: set[dt.date] = set()
    for p in data.paychecks:
        if p.active:
            dates.update(occurrences(p.frequency, p.start_date, start, end, p.second_day))
    return sorted(dates)


def period_bounds(data: LedgerData, today: dt.date, count: int = 1) -> list[tuple[dt.date, dt.date]]:
    """The pay period containing `today` and the `count - 1` periods after it."""
    lookback = today - dt.timedelta(days=400)
    horizon = today + dt.timedelta(days=62 * (count + 1))
    dates = pay_dates(data, lookback, horizon)

    past = [d for d in dates if d <= today]
    future = [d for d in dates if d > today]
    if not dates:
        # No paychecks: fall back to calendar months.
        bounds = []
        first = today.replace(day=1)
        for i in range(count):
            s = _add_months(first, i)
            bounds.append((s, _add_months(s, 1) - dt.timedelta(days=1)))
        return bounds

    starts = ([past[-1]] if past else [today]) + future
    bounds = []
    for i in range(count):
        if i >= len(starts):
            break
        s = starts[i]
        e = starts[i + 1] - dt.timedelta(days=1) if i + 1 < len(starts) else _add_months(s, 1) - dt.timedelta(days=1)
        bounds.append((s, e))
    return bounds


DAYS_PER_MONTH = Decimal("30.4375")     # 365.25 / 12


def monthly_share(monthly: Decimal, days: int) -> Decimal:
    """A pay period's share of a monthly amount, by days: a 14-day period gets 14 / 30.44 of it,
    so a year of pay periods adds up to twelve months however paydays fall."""
    return money(Decimal(monthly) * days / DAYS_PER_MONTH)


def _whole_month(start: dt.date, end: dt.date) -> bool:
    return start.day == 1 and (end + dt.timedelta(days=1)).day == 1 and start.month == end.month


def build_period(data: LedgerData, start: dt.date, end: dt.date, today: dt.date) -> Period:
    period = Period(start=start, end=end, today=today)

    paycheck_count = 0
    for p in data.paychecks:
        if not p.active:
            continue
        for d in occurrences(p.frequency, p.start_date, start, end, p.second_day):
            rec = data.done.get(("income", p.id, d))
            expected = data.paycheck_estimate(p) if getattr(p, "variable", False) else money(p.amount)
            amount = money(rec.amount) if rec else expected
            period.income.append(LineItem(p.name, d, amount, p.id, kind="income", done=rec is not None,
                                          scheduled=expected, estimated=bool(getattr(p, "variable", False)) and rec is None))
            paycheck_count += 1

    for x in data.other_income:
        if start <= x.date <= end:
            period.income.append(LineItem(x.description, x.date, money(x.amount), x.id, kind="other", done=True,
                                          scheduled=money(x.amount)))

    for b in data.bills:
        if not b.active:
            continue
        for d in occurrences(b.frequency, b.next_due, start, end):
            note = "autopay" if b.autopay else ""
            rec = data.done.get(("bill", b.id, d))
            period.bills.append(LineItem(b.name, d, money(rec.amount) if rec else money(b.amount), b.id, note,
                                         kind="bill", done=rec is not None, scheduled=money(b.amount)))

    for debt in data.debts:
        if not debt.active:
            continue
        payment = min(money(debt.min_payment + (debt.extra_payment or ZERO)), money(debt.balance))
        for d in occurrences("monthly", debt.next_due, start, end):
            rec = data.done.get(("debt", debt.id, d))
            if rec is None and debt.balance <= 0:
                continue
            period.debts.append(LineItem(debt.name, d, money(rec.amount) if rec else payment, debt.id,
                                         kind="debt", done=rec is not None, scheduled=payment))

    for c in data.categories:
        if not c.active:
            continue
        if c.alloc_type == "percent":
            allocated = money(period.income_total * c.alloc_value / 100)
        elif c.alloc_type == "monthly":
            allocated = money(c.alloc_value) if _whole_month(start, end) \
                else monthly_share(c.alloc_value, (end - start).days + 1)
        else:
            allocated = money(c.alloc_value * paycheck_count)
        period.categories.append(CategoryLine(c.id, c.name, c.kind, allocated, rollover=bool(getattr(c, "rollover", False))))

    by_cat = {c.id: c for c in period.categories}
    for t in data.transactions:
        if start <= t.date <= end:
            period.spent += t.amount
            line = by_cat.get(t.category_id)
            if line is not None:
                line.spent += t.amount
            else:
                period.uncategorized_spent += t.amount

    for lst in (period.income, period.bills, period.debts):
        lst.sort(key=lambda i: i.date)
    return period


def bounds_between(data: LedgerData, since: dt.date, before: dt.date) -> list[tuple[dt.date, dt.date]]:
    """Pay periods that start on or after `since` and end before `before`."""
    if since >= before:
        return []
    dates = [d for d in pay_dates(data, since, before) if d < before]
    if not dates:
        out, s = [], since.replace(day=1)
        if s < since:
            s = _add_months(s, 1)
        while _add_months(s, 1) <= before:
            out.append((s, _add_months(s, 1) - dt.timedelta(days=1)))
            s = _add_months(s, 1)
        return out
    edges = dates + [before]
    return [(edges[i], edges[i + 1] - dt.timedelta(days=1)) for i in range(len(dates))]


def past_period(data: LedgerData, start: dt.date, end: dt.date) -> Period:
    """A finished pay period, built once per request and reused (rollover and
    goal progress both walk the same history)."""
    key = (start, end)
    if key not in data._periods:
        data._periods[key] = build_period(data, start, end, end)
    return data._periods[key]


def sweep_goal(data: LedgerData, c: Category) -> Goal | None:
    """The active goal a rollover envelope sends its leftovers to, if any."""
    gid = getattr(c, "rollover_goal_id", None)
    if not gid or not getattr(c, "rollover", False):
        return None
    return next((g for g in data.goals if g.id == gid and g.active), None)


def leftovers(data: LedgerData, c: Category, before: dt.date) -> list[Decimal]:
    """What envelope `c` had left (negative = overspent) in each finished pay
    period since rollover was turned on, up to `before`."""
    since = c.rollover_since or before
    out = []
    for s, e in bounds_between(data, since, before):
        old = next((x for x in past_period(data, s, e).categories if x.id == c.id), None)
        if old is not None:
            out.append(old.allocated - old.spent)
    return out


def apply_rollover(data: LedgerData, period: Period) -> None:
    """Fill in each rollover envelope's carry: the sum of what was left (or
    overspent) in every pay period since rollover was turned on. Envelopes that
    sweep into a savings goal send the leftovers there and carry only overspending."""
    cats = {c.id: c for c in data.categories}
    for line in period.categories:
        if not line.rollover:
            continue
        c = cats[line.id]
        swept = sweep_goal(data, c) is not None
        line.carry += sum((min(x, ZERO) if swept else x for x in leftovers(data, c, period.start)), ZERO)


def current_period(data: LedgerData, today: dt.date) -> Period:
    (start, end), = period_bounds(data, today, 1)
    period = build_period(data, start, end, today)
    apply_rollover(data, period)
    return period


def forecast(data: LedgerData, today: dt.date, count: int = 6) -> list[Period]:
    """Upcoming periods. Rollover is shown for the current period only: future
    leftovers depend on spending that hasn't happened yet."""
    periods = [build_period(data, s, e, today) for s, e in period_bounds(data, today, count)]
    if periods:
        apply_rollover(data, periods[0])
    return periods


# ---------------------------------------------------------------------------
# Savings goals
# ---------------------------------------------------------------------------
@dataclass
class GoalStatus:
    id: int
    name: str
    target: Decimal
    target_date: dt.date | None
    manual: Decimal           # starting amount + money added by hand
    from_envelope: Decimal    # linked savings envelope, since the goal was linked
    from_rollover: Decimal    # leftovers swept in from rollover envelopes
    per_pay: Decimal = ZERO   # what the linked envelope adds each payday now
    needed_per_pay: Decimal | None = None  # to hit target_date
    paydays_left: int = 0
    eta: dt.date | None = None             # at the current rate
    envelope: str = ""

    @property
    def saved(self) -> Decimal:
        return self.manual + self.from_envelope + self.from_rollover

    @property
    def remaining(self) -> Decimal:
        return max(self.target - self.saved, ZERO)

    @property
    def done(self) -> bool:
        return self.target > 0 and self.saved >= self.target

    @property
    def pct(self) -> int:
        if self.target <= 0:
            return 0
        return int(min(self.saved / self.target, 1) * 100)

    @property
    def on_track(self) -> bool | None:
        if self.done:
            return True
        if self.target_date is None or self.needed_per_pay is None:
            return None
        return self.eta is not None and self.eta <= self.target_date


def goal_statuses(data: LedgerData, today: dt.date) -> list[GoalStatus]:
    goals = [g for g in data.goals if g.active]
    if not goals:
        return []
    current = current_period(data, today)
    cats = {c.id: c for c in data.categories}
    out = []
    for g in goals:
        st = GoalStatus(g.id, g.name, money(g.target or ZERO), g.target_date, money(g.saved or ZERO), ZERO, ZERO)
        cat = cats.get(g.category_id) if g.category_id else None
        if cat is not None:
            st.envelope = cat.name
            since = g.funded_since or current.start
            for s, e in bounds_between(data, since, current.start):
                line = next((x for x in past_period(data, s, e).categories if x.id == cat.id), None)
                if line is not None:
                    st.from_envelope += line.allocated - line.spent
            line = next((x for x in current.categories if x.id == cat.id), None)
            if line is not None and since <= current.start:
                st.from_envelope += line.allocated - line.spent
                paydays = max(sum(1 for i in current.income if i.kind == "income"), 1)
                st.per_pay = money(line.allocated / paydays)
        for c in data.categories:
            if sweep_goal(data, c) is g:
                st.from_rollover += sum((x for x in leftovers(data, c, current.start) if x > 0), ZERO)
        st.manual, st.from_envelope, st.from_rollover = money(st.manual), money(st.from_envelope), money(st.from_rollover)
        _goal_forecast(data, today, current, st)
        out.append(st)
    return out


def _goal_forecast(data: LedgerData, today: dt.date, current: Period, st: GoalStatus) -> None:
    if st.done:
        return
    future = pay_dates(data, current.end + dt.timedelta(days=1), today + dt.timedelta(days=366 * 10))
    if st.target_date is not None:
        left = [d for d in future if d <= st.target_date]
        st.paydays_left = len(left)
        if left:
            st.needed_per_pay = money(st.remaining / len(left))
    if st.per_pay > 0 and future:
        n = int((st.remaining / st.per_pay).to_integral_value(rounding="ROUND_CEILING"))
        if n <= len(future):
            st.eta = future[n - 1]


# ---------------------------------------------------------------------------
# Debt payoff
# ---------------------------------------------------------------------------
@dataclass
class PayoffResult:
    months: int | None  # None = never pays off at this rate
    total_interest: Decimal
    payoff_date: dt.date | None
    order: list[str] = field(default_factory=list)


MAX_MONTHS = 600


def payoff_single(balance: Decimal, apr: Decimal, payment: Decimal, today: dt.date) -> PayoffResult:
    bal = Decimal(balance)
    rate = Decimal(apr) / 100 / 12
    interest_total = ZERO
    for month in range(1, MAX_MONTHS + 1):
        interest = money(bal * rate)
        if payment <= interest and bal > 0:
            return PayoffResult(None, money(interest_total), None)
        interest_total += interest
        bal = bal + interest - payment
        if bal <= 0:
            return PayoffResult(month, money(interest_total), _add_months(today, month))
    return PayoffResult(None, money(interest_total), None)


def payoff_plan(debts: list[Debt], strategy: str, today: dt.date, extra: Decimal = ZERO) -> PayoffResult:
    """Simulate paying all debts, rolling freed-up payments into the target debt.

    strategy: "avalanche" (highest APR first) or "snowball" (smallest balance first).
    """
    active = [d for d in debts if d.active and d.balance > 0]
    if not active:
        return PayoffResult(0, ZERO, today)
    state = [
        {"name": d.name, "bal": Decimal(d.balance), "rate": Decimal(d.apr) / 100 / 12,
         "min": Decimal(d.min_payment), "apr": Decimal(d.apr)}
        for d in active
    ]
    budget = sum(Decimal(d.min_payment) + Decimal(d.extra_payment or 0) for d in active) + extra
    key = (lambda s: (-s["apr"], s["bal"])) if strategy == "avalanche" else (lambda s: (s["bal"], -s["apr"]))
    order: list[str] = []
    interest_total = ZERO
    for month in range(1, MAX_MONTHS + 1):
        open_debts = [s for s in state if s["bal"] > 0]
        for s in open_debts:
            i = money(s["bal"] * s["rate"])
            interest_total += i
            s["bal"] += i
        pool = budget
        for s in open_debts:
            pay = min(s["min"], s["bal"], pool)
            s["bal"] -= pay
            pool -= pay
        for s in sorted([s for s in open_debts if s["bal"] > 0], key=key):
            if pool <= 0:
                break
            pay = min(s["bal"], pool)
            s["bal"] -= pay
            pool -= pay
        for s in open_debts:
            if s["bal"] <= 0 and s["name"] not in order:
                order.append(s["name"])
        if all(s["bal"] <= 0 for s in state):
            return PayoffResult(month, money(interest_total), _add_months(today, month), order)
    return PayoffResult(None, money(interest_total), None, order)
