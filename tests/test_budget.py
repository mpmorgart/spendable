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


def _occ(kind, ref_id, due, amount):
    return NS(kind=kind, ref_id=ref_id, due_date=due, amount=Decimal(amount), done_on=due, principal=None)


def test_paid_bill_uses_actual_amount_and_tracks_whats_left():
    pay = NS(id=1, name="Job", amount=Decimal("2000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True)
    rent = NS(id=1, name="Rent", amount=Decimal("900"), frequency="monthly", next_due=D(2026, 1, 10),
              autopay=False, active=True)
    power = NS(id=2, name="Power", amount=Decimal("80"), frequency="monthly", next_due=D(2026, 1, 15),
               autopay=True, active=True)
    data = _data(paychecks=[pay], bills=[rent, power], occurrences=[_occ("bill", 2, D(2026, 3, 15), "96.40")])
    p = budget.current_period(data, D(2026, 3, 16))
    assert p.bills_total == Decimal("996.40")      # power actually cost 96.40
    assert [i.name for i in p.bills_open] == ["Rent"]
    assert p.left_to_pay == Decimal("900.00")
    assert [i.name for i in p.overdue] == ["Rent"]  # due the 10th, not marked paid
    power_line = next(i for i in p.bills if i.name == "Power")
    assert power_line.done and power_line.scheduled == Decimal("80.00")


def test_variable_pay_uses_actuals_then_recent_average():
    pay = NS(id=1, name="Shifts", amount=Decimal("1000"), frequency="weekly", start_date=D(2026, 3, 6),
             second_day=None, active=True, variable=True)
    logged = [_occ("income", 1, D(2026, 2, 20), "900"), _occ("income", 1, D(2026, 2, 27), "1200"),
              _occ("income", 1, D(2026, 3, 6), "1050")]
    data = _data(paychecks=[pay], occurrences=logged)
    now = budget.current_period(data, D(2026, 3, 7))
    assert now.income_total == Decimal("1050.00") and not now.income[0].estimated
    nxt = budget.forecast(data, D(2026, 3, 7), 2)[1]
    assert nxt.income_total == Decimal("1050.00")  # average of 900, 1200, 1050
    assert nxt.income[0].estimated


def test_rollover_carries_leftovers_and_overspending():
    pay = NS(id=1, name="Job", amount=Decimal("1000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True)
    food = NS(id=7, name="Food", kind="spending", alloc_type="fixed", alloc_value=Decimal("200"), active=True,
              rollover=True, rollover_since=D(2026, 2, 6))
    fun = NS(id=8, name="Fun", kind="spending", alloc_type="fixed", alloc_value=Decimal("100"), active=True,
             rollover=False, rollover_since=None)
    txns = [NS(id=1, date=D(2026, 2, 10), amount=Decimal("150"), category_id=7),   # 50 left
            NS(id=2, date=D(2026, 2, 21), amount=Decimal("230"), category_id=7),   # 30 over
            NS(id=3, date=D(2026, 2, 21), amount=Decimal("10"), category_id=8)]    # no rollover
    data = _data(paychecks=[pay], categories=[food, fun], transactions=txns)
    p = budget.current_period(data, D(2026, 3, 9))
    food_line = next(c for c in p.categories if c.id == 7)
    fun_line = next(c for c in p.categories if c.id == 8)
    assert food_line.carry == Decimal("20.00")          # +50 then -30
    assert food_line.available == Decimal("220.00")
    assert fun_line.carry == 0
    assert p.available_to_spend == Decimal("1020.00")    # 1000 income + 20 carried, nothing spent yet


def _goal(**kw):
    base = dict(id=1, name="Trip", target=Decimal("1000"), target_date=None, saved=Decimal("100"),
                category_id=None, funded_since=None, active=True)
    base.update(kw)
    return NS(**base)


def test_goal_progress_from_envelope_and_eta():
    pay = NS(id=1, name="Job", amount=Decimal("1000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True)
    fund = NS(id=9, name="Trip fund", kind="savings", alloc_type="fixed", alloc_value=Decimal("100"), active=True)
    goal = _goal(category_id=9, funded_since=D(2026, 2, 6), target_date=D(2026, 6, 30))
    data = _data(paychecks=[pay], categories=[fund], goals=[goal])
    st, = budget.goal_statuses(data, D(2026, 3, 9))
    # 100 by hand + 100 for each of the pay periods starting Feb 6, Feb 20 and Mar 6 (current)
    assert st.manual == Decimal("100.00")
    assert st.from_envelope == Decimal("300.00")
    assert st.saved == Decimal("400.00") and st.pct == 40
    assert st.per_pay == Decimal("100.00")
    # Paydays after this period through Jun 30: Mar 20 ... Jun 26 = 8
    assert st.paydays_left == 8
    assert st.needed_per_pay == Decimal("75.00")
    assert st.eta == D(2026, 5, 29)                    # 6 more paydays of 100
    assert st.on_track is True


def test_goal_without_funding_and_reached():
    data = _data(goals=[_goal(), _goal(id=2, name="Done", saved=Decimal("1500"))])
    a, b = budget.goal_statuses(data, D(2026, 3, 9))
    assert a.eta is None and a.on_track is None and a.remaining == Decimal("900.00")
    assert b.done and b.pct == 100 and b.remaining == 0


def test_rollover_sweeps_leftovers_to_goal():
    pay = NS(id=1, name="Job", amount=Decimal("1000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True)
    food = NS(id=7, name="Food", kind="spending", alloc_type="fixed", alloc_value=Decimal("200"), active=True,
              rollover=True, rollover_since=D(2026, 2, 6), rollover_goal_id=1)
    txns = [NS(id=1, date=D(2026, 2, 10), amount=Decimal("150"), category_id=7),   # 50 left -> goal
            NS(id=2, date=D(2026, 2, 21), amount=Decimal("230"), category_id=7)]   # 30 over -> next period
    data = _data(paychecks=[pay], categories=[food], transactions=txns, goals=[_goal(saved=Decimal("0"))])
    p = budget.current_period(data, D(2026, 3, 9))
    assert p.categories[0].carry == Decimal("-30")
    st, = budget.goal_statuses(data, D(2026, 3, 9))
    assert st.from_rollover == Decimal("50.00")
    # A paused goal stops the sweep: leftovers roll over normally again.
    data = _data(paychecks=[pay], categories=[food], transactions=txns,
                 goals=[_goal(saved=Decimal("0"), active=False)])
    assert budget.current_period(data, D(2026, 3, 9)).categories[0].carry == Decimal("20")


def test_monthly_amount_is_shared_out_by_days():
    pay = NS(id=1, name="Job", amount=Decimal("2000"), frequency="biweekly", start_date=D(2026, 3, 6),
             second_day=None, active=True)
    gas = NS(id=7, name="Gas", kind="spending", alloc_type="monthly", alloc_value=Decimal("600"), active=True)
    data = _data(paychecks=[pay], categories=[gas])
    p = budget.current_period(data, D(2026, 3, 9))                    # 14-day pay period
    assert p.categories[0].allocated == Decimal("275.98")            # 600 × 14 ÷ 30.4375
    assert budget.monthly_share(Decimal("600"), 14) == Decimal("275.98")
    # A year of pay periods adds up to twelve months.
    periods = budget.forecast(data, D(2026, 1, 9), 26)
    assert abs(sum(x.categories[0].allocated for x in periods) - Decimal("7200")) < Decimal("25")
    # No paychecks: the calendar month gets the whole monthly amount.
    assert budget.current_period(_data(categories=[gas]), D(2026, 4, 10)).categories[0].allocated == Decimal("600.00")
