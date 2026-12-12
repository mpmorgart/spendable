import datetime as dt
from decimal import Decimal
from types import SimpleNamespace as NS

from app import budget
from app.budget import LedgerData, occurrences

D = dt.date


def test_monthly_clamps_to_month_end():
    got = occurrences("monthly", D(2026, 1, 31), D(2026, 1, 1), D(2026, 4, 30))
    assert got == [D(2026, 1, 31), D(2026, 2, 28), D(2026, 3, 31), D(2026, 4, 30)]


def test_biweekly_runs_backwards_and_forwards():
    got = occurrences("biweekly", D(2026, 3, 6), D(2026, 2, 1), D(2026, 3, 31))
    assert got == [D(2026, 2, 6), D(2026, 2, 20), D(2026, 3, 6), D(2026, 3, 20)]


def test_semimonthly_and_yearly_and_once():
    assert occurrences("semimonthly", D(2026, 1, 15), D(2026, 2, 1), D(2026, 2, 28), second_day=31) == [
        D(2026, 2, 15), D(2026, 2, 28)]
    assert occurrences("yearly", D(2024, 6, 1), D(2026, 1, 1), D(2026, 12, 31)) == [D(2026, 6, 1)]
    assert occurrences("once", D(2026, 5, 5), D(2026, 1, 1), D(2026, 4, 30)) == []


def _data(**kw):
    base = dict(paychecks=[], bills=[], debts=[], categories=[], transactions=[])
    base.update(kw)
    return LedgerData(**base)


def test_period_math_and_available_to_spend():
    pay = NS(id=1, name="Job", amount=Decimal("2000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True)
    rent = NS(id=1, name="Rent", amount=Decimal("900"), frequency="monthly", next_due=D(2026, 1, 10),
              autopay=False, active=True)
    phone = NS(id=2, name="Phone", amount=Decimal("50"), frequency="monthly", next_due=D(2026, 1, 25),
               autopay=True, active=True)
    card = NS(id=1, name="Card", balance=Decimal("1000"), apr=Decimal("20"), min_payment=Decimal("40"),
              extra_payment=Decimal("10"), next_due=D(2026, 1, 12), active=True)
    groceries = NS(id=7, name="Groceries", kind="spending", alloc_type="fixed", alloc_value=Decimal("300"), active=True)
    savings = NS(id=8, name="Emergency", kind="savings", alloc_type="percent", alloc_value=Decimal("10"), active=True)
    spent = NS(id=1, date=D(2026, 3, 8), amount=Decimal("45.50"), category_id=7)
    data = _data(paychecks=[pay], bills=[rent, phone], debts=[card], categories=[groceries, savings],
                 transactions=[spent])

    p = budget.current_period(data, D(2026, 3, 9))
    assert (p.start, p.end) == (D(2026, 3, 6), D(2026, 3, 19))
    assert p.income_total == Decimal("2000.00")
    assert p.bills_total == Decimal("900.00")       # rent on the 10th; phone (25th) is next period
    assert p.debts_total == Decimal("50.00")
    assert p.savings_total == Decimal("200.00")
    assert p.spending_alloc_total == Decimal("300.00")
    assert p.unallocated == Decimal("550.00")
    assert p.available_to_spend == Decimal("804.50")  # 2000-900-50-200-45.50
    assert p.categories[0].remaining == Decimal("254.50")
    assert p.days_left == 11

    periods = budget.forecast(data, D(2026, 3, 9), 3)
    assert [x.start for x in periods] == [D(2026, 3, 6), D(2026, 3, 20), D(2026, 4, 3)]
    assert periods[1].bills_total == Decimal("50.00")


def test_no_paychecks_uses_calendar_month():
    p = budget.current_period(_data(), D(2026, 2, 10))
    assert (p.start, p.end) == (D(2026, 2, 1), D(2026, 2, 28))


def test_payoff():
    r = budget.payoff_single(Decimal("1000"), Decimal("0"), Decimal("100"), D(2026, 1, 1))
    assert r.months == 10 and r.total_interest == 0
    never = budget.payoff_single(Decimal("10000"), Decimal("24"), Decimal("100"), D(2026, 1, 1))
    assert never.months is None
    a = NS(name="A", balance=Decimal("500"), apr=Decimal("25"), min_payment=Decimal("25"), extra_payment=Decimal("0"), active=True)
    b = NS(name="B", balance=Decimal("3000"), apr=Decimal("5"), min_payment=Decimal("60"), extra_payment=Decimal("100"), active=True)
    av = budget.payoff_plan([a, b], "avalanche", D(2026, 1, 1))
    sn = budget.payoff_plan([a, b], "snowball", D(2026, 1, 1))
    assert av.months and sn.months
    assert av.total_interest <= sn.total_interest
    assert av.order[0] == "A"
